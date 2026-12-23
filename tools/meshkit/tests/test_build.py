"""build against a small synthetic catalog: one fork, every kind of file a URDF names."""

import json
import re
import shutil
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

import meshkit.catalog
from meshkit.build import BuildError, _readme, build_glb
from meshkit.cli import main

ARM = "src/arm_fork/arm_description"
PACKAGE = "kinema_catalog_test"
# The launcher's own, which the build loads from the catalog it builds.
RVIZ_DESCRIPTION = Path(__file__).resolve().parents[3] / "docker" / "rviz_description.py"

ENTRY_TEXT = """<?xml version="1.0"?>
<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="arm">
  <link name="base">
    <visual><geometry>
      <mesh filename="package://arm_description/meshes/visual/base.glb"/>
    </geometry></visual>
    <collision><geometry>
      <mesh filename="package://arm_description/meshes/collision/base.stl"/>
    </geometry></collision>
  </link>
  <link name="tool">
    <visual><geometry>
      <mesh filename="package://arm_description/meshes/visual/tool.dae" scale="1 2 3"/>
    </geometry></visual>
  </link>
  <joint name="j" type="fixed"><parent link="base"/><child link="tool"/></joint>
  <gazebo>
    <plugin filename="gz_ros2_control-system" name="gz_ros2_control::GazeboSimROS2ControlPlugin">
      <parameters>$(find arm_description)/config/controllers.yaml</parameters>
      <topic>/camera/depth/points</topic>
    </plugin>
  </gazebo>
</robot>
"""

DAE_TEXT = """<?xml version="1.0"?>
<COLLADA><library_images><image id="i"><init_from>textures/skin.png</init_from></image>
</library_images><library_effects><effect id="e"><profile_COMMON><newparam sid="s">
<surface type="2D"><init_from>i</init_from></surface></newparam></profile_COMMON></effect>
</library_effects></COLLADA>
"""


def glb(document: dict) -> bytes:
    chunk = json.dumps(document).encode()
    chunk += b" " * (-len(chunk) % 4)
    body = len(chunk).to_bytes(4, "little") + b"JSON" + chunk
    return b"glTF" + (2).to_bytes(4, "little") + (12 + len(body)).to_bytes(4, "little") + body


def write(root: Path, relative: str, data: str | bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return path


@pytest.fixture
def catalog(tmp_path: Path) -> Path:
    root = tmp_path / "catalog_root"
    write(root, f"{ARM}/package.xml", "<package><name>arm_description</name></package>")
    write(root, f"{ARM}/meshes/visual/base.glb", glb({"asset": {"version": "2.0"}}))
    write(root, f"{ARM}/meshes/collision/base.stl", "solid base\nendsolid base\n")
    write(root, f"{ARM}/meshes/visual/tool.dae", DAE_TEXT)
    write(root, f"{ARM}/meshes/visual/textures/skin.png", b"\x89PNG skin")
    write(root, f"{ARM}/config/controllers.yaml", "controller_manager: {}\n")
    write(root, f"{ARM}/urdf/arm.urdf.xacro", ENTRY_TEXT)
    write(root, "src/arm_fork/LICENSE", "MIT, the fork's")
    write(root, f"{ARM}/LICENSE.txt", "MIT, the package's")
    write(root, "src/arm_fork/README.md", "not carried")
    write(root, "catalog/test.yaml", f"""family: test
maker: Test
entries:
  - id: arm
    name: Arm
    category: arm
    submodule: arm_fork
    entry: {ARM}/urdf/arm.urdf.xacro
    licence: MIT
""")
    write(root, ".gitmodules", '[submodule "arm_fork"]\n\tpath = src/arm_fork\n')
    (root / "docker").mkdir()
    shutil.copy(RVIZ_DESCRIPTION, root / "docker" / "rviz_description.py")
    meshkit.catalog.write(root)
    return root


def build(root: Path) -> Path:
    return build_glb(root, "test", root / "dist", progress=lambda _: None)


def test_the_zip_is_a_package_holding_every_file_its_urdfs_name(catalog):
    with zipfile.ZipFile(build(catalog)) as archive:
        names = set(archive.namelist())
        assert names == {f"{PACKAGE}/{n}" for n in (
            "package.xml", "CMakeLists.txt", "README.md", "catalog.json",
            "urdf/arm.urdf", "urdf/rviz_lyrical/arm.urdf",
            "arm_fork/arm_description/meshes/visual/base.glb",
            "arm_fork/arm_description/meshes/collision/base.stl",
            "arm_fork/arm_description/meshes/visual/tool.dae",
            "arm_fork/arm_description/meshes/visual/textures/skin.png",
            "arm_fork/arm_description/config/controllers.yaml",
            "arm_fork/arm_description/LICENSE.txt",
            "arm_fork/LICENSE")}
        urdf = archive.read(f"{PACKAGE}/urdf/arm.urdf").decode()
        package_xml = archive.read(f"{PACKAGE}/package.xml").decode()
        cmake = archive.read(f"{PACKAGE}/CMakeLists.txt").decode()
        catalog_json = json.loads(archive.read(f"{PACKAGE}/catalog.json"))
    # The catalog's own shape, which its loader and schema read.
    assert catalog_json["schema_version"] == meshkit.catalog.SCHEMA_VERSION
    assert [e["id"] for e in catalog_json["entries"]] == ["arm"]
    # A topic is not a file, and is left as it is.
    assert "<topic>/camera/depth/points</topic>" in urdf
    # Nothing of this machine's, and every reference is a file of the package.
    assert str(catalog) not in urdf and str(catalog).replace("\\", "/") not in urdf
    references = re.findall(r"package://([^/<\"]+)/([^<\"\s]+)", urdf)
    assert len(references) == 4
    assert all(p == PACKAGE and f"{PACKAGE}/{rest}" in names for p, rest in references)
    assert (f"<parameters>package://{PACKAGE}/arm_fork/arm_description/config/"
            "controllers.yaml</parameters>") in urdf
    assert f"<name>{PACKAGE}</name>" in package_xml and "<license>MIT</license>" in package_xml
    assert ('install(DIRECTORY "./arm_fork" "./urdf" DESTINATION share/${PROJECT_NAME})'
            in cmake)


def test_the_rviz_lyrical_copy_turns_back_each_gltf_mesh_only(catalog):
    with zipfile.ZipFile(build(catalog)) as archive:
        plain = archive.read(f"{PACKAGE}/urdf/arm.urdf").decode()
        turned = archive.read(f"{PACKAGE}/urdf/rviz_lyrical/arm.urdf").decode()
    assert "-1.5707963268" not in plain
    # The GLB visual is turned back; the STL collision and the DAE are not.
    blocks = {mesh.get("filename").rsplit("/", 1)[-1]: block
              for tag in ("visual", "collision")
              for block in ET.fromstring(turned).iter(tag)
              for mesh in block.iter("mesh")}
    assert set(blocks) == {"base.glb", "base.stl", "tool.dae"}
    assert blocks["base.glb"].find("origin").get("rpy") == "-1.5707963268 0 0"
    assert all(blocks[name].find("origin") is None for name in ("base.stl", "tool.dae"))
    assert blocks["tool.dae"].find("geometry/mesh").get("scale") == "1 2 3"


def test_a_mesh_that_is_not_there_refuses_the_build_and_keeps_the_last_zip(catalog):
    target = build(catalog)
    before = target.read_bytes()
    (catalog / ARM / "meshes" / "collision" / "base.stl").unlink()
    with pytest.raises(BuildError, match=r"arm: mesh .*base\.stl.* not found"):
        build(catalog)
    assert target.read_bytes() == before
    assert [p.name for p in target.parent.iterdir()] == [target.name]


def test_a_path_outside_the_catalog_refuses_the_build(catalog, tmp_path):
    elsewhere = write(tmp_path, "elsewhere/controllers.yaml", "{}")
    entry = catalog / ARM / "urdf" / "arm.urdf.xacro"
    entry.write_text(entry.read_text().replace(
        "$(find arm_description)/config/controllers.yaml", elsewhere.as_posix()))
    with pytest.raises(BuildError, match="a path on this machine that the package cannot "
                                         "carry"):
        build(catalog)
    assert not (catalog / "dist" / "test-glb.zip").exists()


def test_a_robot_of_primitives_still_carries_its_licence(catalog):
    entry = catalog / ARM / "urdf" / "arm.urdf.xacro"
    entry.write_text('<robot name="box"><link name="b"><visual><geometry>'
                     '<box size="1 1 1"/></geometry></visual></link></robot>')
    with zipfile.ZipFile(build(catalog)) as archive:
        names = set(archive.namelist())
    assert {f"{PACKAGE}/arm_fork/LICENSE", f"{PACKAGE}/arm_fork/arm_description/LICENSE.txt"} \
        <= names


def test_building_twice_gives_the_same_bytes(catalog):
    first = build(catalog).read_bytes()
    assert build(catalog).read_bytes() == first


def test_the_command_refuses_a_family_the_catalog_does_not_have(catalog, monkeypatch):
    monkeypatch.chdir(catalog)
    with pytest.raises(SystemExit, match="no such family: nope"):
        main(["build", "nope"])
    assert main(["build", "--all", "--out", str(catalog / "out")]) == 0
    assert (catalog / "out" / "test-glb.zip").is_file()


def replace_in_entry(root: Path, old: str, new: str) -> None:
    entry = root / ARM / "urdf" / "arm.urdf.xacro"
    text = entry.read_text()
    assert old in text
    entry.write_text(text.replace(old, new))


def test_a_file_path_that_is_not_there_refuses_the_build(catalog):
    # Not on this machine, and not under the catalog: a stale workspace's path.
    replace_in_entry(catalog, "$(find arm_description)/config/controllers.yaml",
                     "/home/ci/ws/src/arm/config/controllers.yaml")
    with pytest.raises(BuildError, match="/home/ci/ws/.* cannot carry"):
        build(catalog)


def test_a_relative_parameters_file_is_read_from_the_entry_folder(catalog):
    replace_in_entry(catalog, "$(find arm_description)/config/controllers.yaml",
                     "../config/controllers.yaml")
    with zipfile.ZipFile(build(catalog)) as archive:
        urdf = archive.read(f"{PACKAGE}/urdf/arm.urdf").decode()
    assert (f"<parameters>package://{PACKAGE}/arm_fork/arm_description/config/"
            "controllers.yaml</parameters>") in urdf


def test_a_package_no_fork_has_refuses_the_build(catalog):
    replace_in_entry(catalog, "$(find arm_description)/config/controllers.yaml",
                     "package://nowhere_description/config/controllers.yaml")
    with pytest.raises(BuildError, match="names nowhere_description, which no fork"):
        build(catalog)


def test_a_package_reference_prefers_the_entry_fork_and_refuses_a_guess(catalog):
    # Another fork with a package of the same name: the entry's own wins.
    write(catalog, "src/other_fork/arm_description/package.xml",
          "<package><name>arm_description</name></package>")
    write(catalog, "src/other_fork/arm_description/config/controllers.yaml", "other: {}\n")
    replace_in_entry(catalog, "$(find arm_description)/config/controllers.yaml",
                     "package://arm_description/config/controllers.yaml")
    with zipfile.ZipFile(build(catalog)) as archive:
        assert "arm_fork/arm_description/config/controllers.yaml" in \
            archive.read(f"{PACKAGE}/urdf/arm.urdf").decode()
    # Two forks, neither the entry's, with a package of one name: no guess.
    for fork in ("one_fork", "two_fork"):
        write(catalog, f"src/{fork}/shared_config/package.xml",
              "<package><name>shared_config</name></package>")
        write(catalog, f"src/{fork}/shared_config/c.yaml", f"{fork}: {{}}\n")
    replace_in_entry(catalog, "package://arm_description/config/controllers.yaml",
                     "package://shared_config/c.yaml")
    with pytest.raises(BuildError, match="could be 2 files, in one_fork, two_fork"):
        build(catalog)


def test_a_file_a_mesh_reads_that_is_not_there_refuses_the_build(catalog):
    (catalog / ARM / "meshes" / "visual" / "textures" / "skin.png").unlink()
    with pytest.raises(BuildError, match="tool.dae reads 'textures/skin.png', which is not "
                                         "there"):
        build(catalog)


def test_a_file_a_mesh_reads_must_be_reached_from_the_mesh_copy(catalog):
    # Kept beside the forks, its copy goes under catalog/: the path the mesh
    # writes no longer leads to it.
    write(catalog, "descriptions/skin.png", b"\x89PNG elsewhere")
    dae = catalog / ARM / "meshes" / "visual" / "tool.dae"
    dae.write_text(DAE_TEXT.replace("textures/skin.png",
                                    "../../../../../descriptions/skin.png"))
    with pytest.raises(BuildError, match="its copy is catalog/descriptions/skin.png, which "
                                         "the mesh's copy, .*, would not reach"):
        build(catalog)


def test_a_gltf_names_its_files_as_uris(catalog):
    write(catalog, f"{ARM}/meshes/visual/tool.gltf", json.dumps(
        {"buffers": [{"uri": "tool%20data.bin"},
                     {"uri": "data:application/octet-stream;base64,AAAA"}],
         "images": [{"uri": "textures/skin.png"}]}))
    write(catalog, f"{ARM}/meshes/visual/tool data.bin", b"\0" * 4)
    replace_in_entry(catalog, "meshes/visual/tool.dae", "meshes/visual/tool.gltf")
    with zipfile.ZipFile(build(catalog)) as archive:
        names = set(archive.namelist())
    assert f"{PACKAGE}/arm_fork/arm_description/meshes/visual/tool data.bin" in names
    assert f"{PACKAGE}/arm_fork/arm_description/meshes/visual/textures/skin.png" in names


def test_a_version_package_xml_cannot_take_is_refused(catalog, monkeypatch):
    with pytest.raises(BuildError, match="not MAJOR.MINOR.PATCH"):
        build_glb(catalog, "test", catalog / "dist", version="1&2", progress=lambda _: None)
    monkeypatch.chdir(catalog)
    with pytest.raises(SystemExit) as stopped:
        main(["build", "test", "--version", "1&2"])
    assert stopped.value.code == 2


def test_the_command_needs_a_family_or_all(catalog, monkeypatch):
    monkeypatch.chdir(catalog)
    with pytest.raises(SystemExit) as stopped:
        main(["build"])
    assert stopped.value.code == 2


def test_the_command_reports_a_missing_catalog_without_a_traceback(catalog, monkeypatch):
    (catalog / "catalog.json").unlink()
    monkeypatch.chdir(catalog)
    with pytest.raises(SystemExit, match="^meshkit: .*catalog.json not found"):
        main(["build", "--all"])


def test_a_launcher_script_that_will_not_load_refuses_the_build(catalog, monkeypatch):
    (catalog / "docker" / "rviz_description.py").unlink()
    with pytest.raises(BuildError, match="cannot load"):
        build(catalog)
    monkeypatch.chdir(catalog)
    assert main(["build", "--all"]) == 1


def test_a_dae_image_name_is_xml_text(catalog):
    write(catalog, f"{ARM}/meshes/visual/textures/a&b.png", b"\x89PNG ab")
    write(catalog, f"{ARM}/meshes/visual/textures/c.png", b"\x89PNG c")
    dae = catalog / ARM / "meshes" / "visual" / "tool.dae"
    dae.write_text(DAE_TEXT.replace(
        "<init_from>textures/skin.png</init_from></image>",
        "<init_from>textures/a&amp;b.png</init_from></image>"
        "<image id=\"j\"><init_from><![CDATA[textures/c.png]]></init_from></image>"))
    with zipfile.ZipFile(build(catalog)) as archive:
        names = set(archive.namelist())
    assert {f"{PACKAGE}/arm_fork/arm_description/meshes/visual/textures/{n}"
            for n in ("a&b.png", "c.png")} <= names


def test_an_obj_may_name_several_material_libraries(catalog):
    write(catalog, f"{ARM}/meshes/visual/tool.obj", "mtllib a.mtl b.mtl\nv 0 0 0\n")
    write(catalog, f"{ARM}/meshes/visual/a.mtl", "newmtl a\n")
    write(catalog, f"{ARM}/meshes/visual/b.mtl", "newmtl b\nmap_Kd textures/skin.png\n")
    replace_in_entry(catalog, "meshes/visual/tool.dae", "meshes/visual/tool.obj")
    with zipfile.ZipFile(build(catalog)) as archive:
        names = set(archive.namelist())
    assert {f"{PACKAGE}/arm_fork/arm_description/meshes/visual/{n}"
            for n in ("a.mtl", "b.mtl", "textures/skin.png")} <= names


def test_a_glb_external_buffer_is_carried_and_must_be_there(catalog):
    write(catalog, f"{ARM}/meshes/visual/base.glb",
          glb({"buffers": [{"byteLength": 4}, {"uri": "extra.bin", "byteLength": 4}]}))
    write(catalog, f"{ARM}/meshes/visual/extra.bin", b"\0" * 4)
    with zipfile.ZipFile(build(catalog)) as archive:
        assert f"{PACKAGE}/arm_fork/arm_description/meshes/visual/extra.bin" in \
            archive.namelist()
    (catalog / ARM / "meshes" / "visual" / "extra.bin").unlink()
    with pytest.raises(BuildError, match="base.glb reads 'extra.bin', which is not there"):
        build(catalog)


def test_a_mesh_that_cannot_be_read_for_its_files_refuses_the_build(catalog):
    write(catalog, f"{ARM}/meshes/visual/tool.gltf", json.dumps({"buffers": ["x.bin"]}))
    replace_in_entry(catalog, "meshes/visual/tool.dae", "meshes/visual/tool.gltf")
    with pytest.raises(BuildError, match="tool.gltf has buffers that are not a list of "
                                         "objects"):
        build(catalog)
    write(catalog, f"{ARM}/meshes/visual/tool.gltf", "[1, 2]")
    with pytest.raises(BuildError, match="tool.gltf is not a glTF document"):
        build(catalog)


def test_a_package_reference_may_be_percent_encoded(catalog):
    write(catalog, f"{ARM}/config/my controllers.yaml", "controller_manager: {}\n")
    replace_in_entry(catalog, "$(find arm_description)/config/controllers.yaml",
                     "package://arm_description/config/my%20controllers.yaml")
    with zipfile.ZipFile(build(catalog)) as archive:
        assert f"{PACKAGE}/arm_fork/arm_description/config/my controllers.yaml" in \
            archive.namelist()


def test_an_origin_that_cannot_be_turned_refuses_the_build(catalog, monkeypatch):
    replace_in_entry(catalog, "<visual><geometry>\n      <mesh filename=\"package://"
                     "arm_description/meshes/visual/base.glb\"/>",
                     "<visual><origin rpy=\"bad 0 0\"/><geometry>\n      <mesh filename="
                     "\"package://arm_description/meshes/visual/base.glb\"/>")
    with pytest.raises(BuildError, match="arm: cannot turn its glTF meshes back"):
        build(catalog)
    monkeypatch.chdir(catalog)
    assert main(["build", "--all"]) == 1


def test_all_with_no_families_is_an_error(catalog, monkeypatch):
    document = json.loads((catalog / "catalog.json").read_text(encoding="utf-8"))
    document["entries"] = []
    (catalog / "catalog.json").write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.chdir(catalog)
    with pytest.raises(SystemExit, match="no families to build"):
        main(["build", "--all"])


def test_a_file_outside_the_catalog_is_not_walked_for_a_licence(catalog, tmp_path):
    from meshkit.build import _licences

    outside = write(tmp_path, "elsewhere/x/LICENSE", "not the catalog's")
    problems: list[str] = []
    assert _licences(catalog.resolve(), [outside.parent.resolve() / "mesh.stl"],
                     problems) == {}
    assert problems and "outside the catalog" in problems[0]


def test_obj_and_mtl_comments_and_spaced_names(catalog):
    write(catalog, f"{ARM}/meshes/visual/tool.obj",
          "mtllib my material.mtl # one library, spaces and all\nv 0 0 0\n")
    write(catalog, f"{ARM}/meshes/visual/my material.mtl",
          "newmtl a\nmap_Kd textures/skin.png # the skin\n"
          "map_Ka -s 1 1 1 -o 0.5 -clamp on textures/skin one.png\n")
    write(catalog, f"{ARM}/meshes/visual/textures/skin one.png", b"\x89PNG one")
    replace_in_entry(catalog, "meshes/visual/tool.dae", "meshes/visual/tool.obj")
    with zipfile.ZipFile(build(catalog)) as archive:
        names = set(archive.namelist())
    assert {f"{PACKAGE}/arm_fork/arm_description/meshes/visual/{n}"
            for n in ("my material.mtl", "textures/skin.png", "textures/skin one.png")} <= names


def test_a_glb_nested_too_deep_refuses_the_build(catalog):
    deep = "[" * 100000 + "]" * 100000
    chunk = deep.encode()
    chunk += b" " * (-len(chunk) % 4)
    body = len(chunk).to_bytes(4, "little") + b"JSON" + chunk
    write(catalog, f"{ARM}/meshes/visual/base.glb",
          b"glTF" + (2).to_bytes(4, "little") + (12 + len(body)).to_bytes(4, "little") + body)
    with pytest.raises(BuildError, match="base.glb has a JSON chunk that is not JSON"):
        build(catalog)


def test_a_package_path_as_written_wins_over_its_decoded_spelling(catalog):
    write(catalog, f"{ARM}/config/my%20controllers.yaml", "raw: {}\n")
    write(catalog, f"{ARM}/config/my controllers.yaml", "decoded: {}\n")
    replace_in_entry(catalog, "$(find arm_description)/config/controllers.yaml",
                     "package://arm_description/config/my%20controllers.yaml")
    with zipfile.ZipFile(build(catalog)) as archive:
        names = set(archive.namelist())
    assert f"{PACKAGE}/arm_fork/arm_description/config/my%20controllers.yaml" in names
    assert f"{PACKAGE}/arm_fork/arm_description/config/my controllers.yaml" not in names


def test_cmake_quotes_each_folder():
    from meshkit.build import _cmakelists

    assert ('install(DIRECTORY "./my fork" "./a;b" "./x\\"y" "./DESTINATION" "./urdf" '
            'DESTINATION') in _cmakelists("p", ["my fork", "a;b", 'x"y', "DESTINATION", "urdf"])


def symlink(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError as exc:      # Windows without the privilege to make one
        pytest.skip(f"cannot make a symlink here: {exc}")


def test_a_licence_that_links_to_another_is_carried_in_both_places(catalog):
    (catalog / ARM / "LICENSE.txt").unlink()
    symlink(catalog / ARM / "LICENSE.txt", catalog / "src" / "arm_fork" / "LICENSE")
    with zipfile.ZipFile(build(catalog)) as archive:
        assert archive.read(f"{PACKAGE}/arm_fork/arm_description/LICENSE.txt") == \
            archive.read(f"{PACKAGE}/arm_fork/LICENSE") == b"MIT, the fork's"


def test_a_licence_that_links_to_nothing_refuses_the_build(catalog):
    (catalog / ARM / "LICENSE.txt").unlink()
    symlink(catalog / ARM / "LICENSE.txt", catalog / "nowhere")
    with pytest.raises(BuildError, match="LICENSE.txt: links to .*nowhere, which is not "
                                         "there"):
        build(catalog)


def test_a_file_directly_under_src_goes_under_catalog(catalog):
    write(catalog, "src/shared.yaml", "controller_manager: {}\n")
    # Above the catalog: a walk that climbed past it would find this.
    write(catalog.parent, "LICENSE", "not the catalog's")
    replace_in_entry(catalog, "$(find arm_description)/config/controllers.yaml",
                     (catalog / "src" / "shared.yaml").as_posix())
    with zipfile.ZipFile(build(catalog)) as archive:
        names = set(archive.namelist())
        cmake = archive.read(f"{PACKAGE}/CMakeLists.txt").decode()
    assert f"{PACKAGE}/catalog/src/shared.yaml" in names
    assert f"{PACKAGE}/shared.yaml" not in names
    assert '"./catalog"' in cmake and "shared.yaml" not in cmake


def test_an_mjcf_entry_is_left_out_of_the_ros_package(catalog):
    write(catalog, "src/arm_fork/mjcf/arm.xml", "<mujoco><worldbody><body/></worldbody></mujoco>")
    source = catalog / "catalog" / "test.yaml"
    source.write_text(source.read_text(encoding="utf-8") + """\
  - id: arm_mjcf
    name: Arm
    category: arm
    submodule: arm_fork
    entry: src/arm_fork/mjcf/arm.xml
    licence: MIT
""", encoding="utf-8")
    meshkit.catalog.write(catalog)
    said = []
    with zipfile.ZipFile(build_glb(catalog, "test", catalog / "dist",
                                   progress=said.append)) as archive:
        names = set(archive.namelist())
        entries = json.loads(archive.read(f"{PACKAGE}/catalog.json"))["entries"]
    assert [e["id"] for e in entries] == ["arm"]
    assert not any("mjcf" in n for n in names)
    assert said and said[0].endswith("left out, not URDF: arm_mjcf")


def test_a_family_of_mjcf_entries_alone_has_no_ros_package(catalog, monkeypatch):
    source = catalog / "catalog" / "test.yaml"
    write(catalog, "src/arm_fork/mjcf/arm.xml", "<mujoco><worldbody><body/></worldbody></mujoco>")
    source.write_text(source.read_text(encoding="utf-8").replace(
        f"entry: {ARM}/urdf/arm.urdf.xacro", "entry: src/arm_fork/mjcf/arm.xml"),
        encoding="utf-8")
    meshkit.catalog.write(catalog)
    with pytest.raises(BuildError, match="no URDF or xacro entry"):
        build(catalog)
    from meshkit.build import families
    assert families(catalog) == []


def set_flange(root: Path, link: str) -> None:
    family = root / "catalog" / "test.yaml"
    family.write_text(family.read_text().replace("    category: arm\n",
                                                 f"    category: arm\n    flange_link: {link}\n"))
    meshkit.catalog.write(root)


def test_a_mount_frame_that_names_no_link_refuses_the_build(catalog):
    set_flange(catalog, "tool0")
    with pytest.raises(BuildError, match="arm: flange_link 'tool0' is no link of its description"):
        build(catalog)


def test_a_mount_frame_that_names_a_link_is_carried_in_the_zip_catalog(catalog):
    set_flange(catalog, "tool")
    with zipfile.ZipFile(build(catalog)) as archive:
        name = next(n for n in archive.namelist() if n.endswith("catalog.json"))
        [entry] = json.loads(archive.read(name))["entries"]
    assert entry["flange_link"] == "tool"


def test_the_readme_says_joint_limits_are_not_in_the_package():
    entry = {"id": "arm", "name": "Arm", "licence": "MIT"}
    limits = {**entry, "joint_limits": "src/arm_fork/config/joint_limits.yaml"}
    assert "`joint_limits`" not in _readme("pkg", "acme", [entry], False)
    line = next(line for line in _readme("pkg", "acme", [entry, limits], False).splitlines()
                if line.startswith("`joint_limits`"))
    assert "does not hold" in line
