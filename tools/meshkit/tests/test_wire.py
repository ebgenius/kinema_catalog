"""wire against a small synthetic catalog: one fork, its GLBs and its lock."""

from pathlib import Path

import pytest

import meshkit.catalog
from meshkit import lock as locks
from meshkit import wire as wiring
from meshkit.cli import main
from meshkit.convert import sha256
from meshkit.scan import render_xacro

ARM = "src/arm_fork/arm_description"
MACRO = "urdf/macro.xacro"
ENTRY = "urdf/arm.urdf.xacro"
VARIANT = "urdf/variant.urdf.xacro"

# CRLF and one LF line: wire must keep both as they are.
MACRO_TEXT = (
    '<?xml version="1.0"?>\r\n'
    '<robot xmlns:xacro="http://www.ros.org/wiki/xacro">\r\n'
    '  <xacro:macro name="arm" params="ext">\r\n'
    '    <link name="link0">\r\n'
    '      <visual><geometry>\r\n'
    '        <mesh filename="package://arm_description/meshes/visual/link0.dae"/>\r\n'
    '      </geometry></visual>\r\n'
    '      <collision><geometry>\n'
    '        <mesh filename="package://arm_description/meshes/visual/link0.dae"/>\r\n'
    '      </geometry></collision>\r\n'
    '      <!-- <visual><mesh filename="package://arm_description/meshes/visual/link1.stl"/></visual> -->\r\n'
    '    </link>\r\n'
    '    <link name="link1">\r\n'
    '      <visual><geometry>\r\n'
    '        <mesh filename="package://arm_description/meshes/visual/link1.stl"/>\r\n'
    '      </geometry></visual>\r\n'
    '    </link>\r\n'
    '    <link name="link2">\r\n'
    '      <visual><geometry>\r\n'
    '        <mesh filename="package://arm_description/meshes/visual/link2.${ext}"/>\r\n'
    '      </geometry></visual>\r\n'
    '    </link>\r\n'
    '    <joint name="j0" type="fixed"><parent link="link0"/><child link="link1"/></joint>\r\n'
    '    <joint name="j1" type="fixed"><parent link="link1"/><child link="link2"/></joint>\r\n'
    '  </xacro:macro>\r\n'
    '</robot>\r\n')

ENTRY_TEXT = """<?xml version="1.0"?>
<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="arm">
  <xacro:include filename="$(find arm_description)/urdf/macro.xacro"/>
  <xacro:arm ext="obj"/>
</robot>
"""

# Not included by the entry: another variant, which wire must not touch.
VARIANT_TEXT = """<?xml version="1.0"?>
<robot name="variant">
  <link name="link0"><visual><geometry>
    <mesh filename="package://arm_description/meshes/visual/link0.dae"/>
  </geometry></visual></link>
</robot>
"""


def write(root: Path, relative: str, data: str | bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return path


def convert(root: Path, *sources: str, package: str = ARM) -> None:
    """Stand in for convert: a GLB beside each source, recorded in the fork's lock."""
    lock = locks.Lock.load(root / Path(package).parent)
    for relative in sources:
        source = root / package / relative
        glb = write(root, f"{package}/{Path(relative).with_suffix('.glb').as_posix()}",
                    b"glTF" + relative.encode())
        lock.put(glb, locks.entry(source=source, lock=lock, source_sha256=sha256(source),
                                  sha256=sha256(glb), normals="smoothed", smooth_angle=30.0,
                                  geometry={"digest": "x"}, normal_deviation=None,
                                  meshkit="test"))
    lock.save()


@pytest.fixture
def catalog(tmp_path: Path) -> Path:
    write(tmp_path, f"{ARM}/package.xml", "<package><name>arm_description</name></package>")
    for name in ("link0.dae", "link1.stl", "link2.obj"):
        write(tmp_path, f"{ARM}/meshes/visual/{name}", f"mesh {name}")
    write(tmp_path, f"{ARM}/{MACRO}", MACRO_TEXT)
    write(tmp_path, f"{ARM}/{ENTRY}", ENTRY_TEXT)
    write(tmp_path, f"{ARM}/{VARIANT}", VARIANT_TEXT)
    write(tmp_path, "catalog/test.yaml", f"""family: test
maker: Test
entries:
  - id: arm
    name: Arm
    category: arm
    submodule: arm_fork
    entry: {ARM}/{ENTRY}
    licence: MIT
""")
    write(tmp_path, ".gitmodules", '[submodule "arm_fork"]\n\tpath = src/arm_fork\n')
    meshkit.catalog.write(tmp_path)
    return tmp_path


def run(root: Path, **options):
    return wiring.wire(root, wiring.rows(root, entries=["arm"]), **options)[0]


def macro(root: Path) -> bytes:
    return (root / ARM / MACRO).read_bytes()


def test_render_lists_what_xacro_read(catalog):
    read: list[Path] = []
    render_xacro(catalog / ARM / ENTRY, {}, {"arm_description": str(catalog / ARM)},
                 includes=read)
    assert read == [(catalog / ARM / MACRO).resolve()]


def test_only_the_entrys_visuals_change_byte_for_byte(catalog):
    convert(catalog, "meshes/visual/link0.dae", "meshes/visual/link1.stl")
    report = run(catalog)
    assert report.error is None
    assert [(r.file.name, r.line) for r in report.changed] == [("macro.xacro", 6),
                                                               ("macro.xacro", 15)]
    expected = MACRO_TEXT.encode().replace(
        b'visual/link0.dae"/>\r\n      </geometry></visual>',
        b'visual/link0.glb"/>\r\n      </geometry></visual>', 1).replace(
        b'<mesh filename="package://arm_description/meshes/visual/link1.stl"/>\r\n'
        b'      </geometry></visual>',
        b'<mesh filename="package://arm_description/meshes/visual/link1.glb"/>\r\n'
        b'      </geometry></visual>')
    assert macro(catalog) == expected
    # The collision, the commented-out visual and the other variant are as they were.
    assert expected.count(b"link0.dae") == 1 and expected.count(b"link1.stl") == 1
    assert (catalog / ARM / VARIANT).read_text(encoding="utf-8") == VARIANT_TEXT


def test_a_variable_extension_is_left_with_its_reason(catalog):
    convert(catalog, "meshes/visual/link0.dae", "meshes/visual/link1.stl",
            "meshes/visual/link2.obj")
    left = run(catalog).left
    assert [(r.line, r.raw.rsplit("/", 1)[-1]) for r in left] == [(20, "link2.${ext}")]
    assert "decided by xacro" in left[0].reason


def test_wire_is_idempotent_and_unwire_puts_every_byte_back(catalog):
    convert(catalog, "meshes/visual/link0.dae", "meshes/visual/link1.stl")
    run(catalog)
    wired = macro(catalog)
    again = run(catalog)
    assert again.changed == [] and len(again.done) == 2
    assert macro(catalog) == wired
    back = run(catalog, undo=True)
    assert [r.new.rsplit("/", 1)[-1] for r in back.changed] == ["link0.dae", "link1.stl"]
    assert macro(catalog) == MACRO_TEXT.encode()
    assert run(catalog, undo=True).changed == []


def test_a_dry_run_writes_nothing(catalog):
    convert(catalog, "meshes/visual/link0.dae")
    report = run(catalog, dry_run=True)
    assert len(report.changed) == 1
    assert macro(catalog) == MACRO_TEXT.encode()


@pytest.mark.parametrize("spoil, reason", [
    (lambda root: None, "no GLB"),
    (lambda root: (root / "src/arm_fork/meshkit.lock.json").unlink(), "not in meshkit.lock.json"),
    (lambda root: (root / ARM / "meshes/visual/link1.glb").write_bytes(b"edited"),
     "meshkit verify it first"),
    (lambda root: (root / ARM / "meshes/visual/link1.stl").write_text("moved", encoding="utf-8"),
     "convert it again"),
])
def test_a_glb_that_is_missing_unrecorded_or_stale_is_not_wired(catalog, spoil, reason):
    convert(catalog, "meshes/visual/link0.dae")
    if reason != "no GLB":
        convert(catalog, "meshes/visual/link1.stl")
    spoil(catalog)
    report = run(catalog)
    stl = [r for r in report.left if r.raw.endswith("link1.stl")]
    assert len(stl) == 1 and reason in stl[0].reason
    assert b"link1.stl" in macro(catalog)


def test_a_source_converted_on_a_crlf_checkout_is_wired_on_an_lf_one(catalog):
    """A lock written on Windows (autocrlf) records the CRLF bytes' hash; on a
    Linux checkout the same source has LF, and is still the one converted (#71)."""
    source = catalog / ARM / "meshes/visual/link0.dae"
    source.write_bytes(b"<COLLADA>\r\n</COLLADA>\r\n")
    convert(catalog, "meshes/visual/link0.dae")
    source.write_bytes(b"<COLLADA>\n</COLLADA>\n")
    report = run(catalog)
    assert [r.new.rsplit("/", 1)[-1] for r in report.changed] == ["link0.glb"]


def test_a_reference_that_can_mean_a_file_without_a_glb_is_left(catalog):
    # The same text renders every visual of the folder for some variant, so
    # all of them must qualify.
    text = MACRO_TEXT.replace("meshes/visual/link0.dae", "meshes/visual/${'link0'}.dae")
    write(catalog, f"{ARM}/{MACRO}", text)
    write(catalog, f"{ARM}/meshes/visual/spare.dae", "mesh spare")
    convert(catalog, "meshes/visual/link0.dae")
    left = [r for r in run(catalog).left if "link0" in r.raw]
    assert len(left) == 1
    assert "spare.dae: no GLB" in left[0].reason and "2 files it can mean" not in left[0].reason


def test_a_mesh_named_through_a_property_is_reported_by_its_file(catalog):
    text = MACRO_TEXT.replace(
        '<mesh filename="package://arm_description/meshes/visual/link1.stl"/>',
        '<mesh filename="${m1}"/>').replace(
        '  <xacro:macro name="arm"',
        '  <xacro:property name="m1" value="package://arm_description/meshes/visual/'
        'link1.stl"/>\r\n  <xacro:macro name="arm"')
    write(catalog, f"{ARM}/{MACRO}", text)
    convert(catalog, "meshes/visual/link1.stl")
    left = [r for r in run(catalog).left if r.line == 0]
    assert [r.raw for r in left] == ["arm_description/meshes/visual/link1.stl"]
    assert "a property" in left[0].reason
    assert b"link1.stl" in macro(catalog)


def with_a_visual_in_the_entry(root: Path) -> Path:
    """The entry file names a visual of its own, so a wire changes two files."""
    return write(root, f"{ARM}/{ENTRY}", ENTRY_TEXT.replace("</robot>", """\
  <link name="extra"><visual><geometry>
    <mesh filename="package://arm_description/meshes/visual/link0.dae"/>
  </geometry></visual></link>
</robot>"""))


def test_a_changed_collision_puts_every_file_back(catalog, monkeypatch):
    entry = with_a_visual_in_the_entry(catalog)
    before = entry.read_bytes()
    convert(catalog, "meshes/visual/link0.dae", "meshes/visual/link1.stl")
    real = wiring._collisions

    def collisions(scanner, row, tree=None):
        found = real(scanner, row, tree)
        return found if tree is not None else found + ["moved"]

    monkeypatch.setattr(wiring, "_collisions", collisions)
    with pytest.raises(wiring.WireError, match="every file written was put back"):
        run(catalog)
    assert macro(catalog) == MACRO_TEXT.encode()
    assert entry.read_bytes() == before


def test_a_file_that_cannot_be_written_puts_back_those_that_were(catalog, monkeypatch):
    entry = with_a_visual_in_the_entry(catalog)
    before = entry.read_bytes()
    convert(catalog, "meshes/visual/link0.dae")
    real, calls = wiring._replace, []

    def replace(path, data):
        calls.append(path)
        if len(calls) == 2:
            raise PermissionError("read-only")
        real(path, data)

    monkeypatch.setattr(wiring, "_replace", replace)
    with pytest.raises(wiring.WireError, match="read-only; every file written was put back"):
        run(catalog)
    assert macro(catalog) == MACRO_TEXT.encode()
    assert entry.read_bytes() == before
    assert len(calls) == 3      # two writes, the second failing; the first put back


def test_an_entry_that_fails_part_way_writes_nothing(catalog, monkeypatch):
    convert(catalog, "meshes/visual/link0.dae", "meshes/visual/link1.stl")
    real, calls = wiring._Checker.problem, []

    def problem(self, source, fork_root):
        calls.append(source)
        if len(calls) == 2:
            raise OSError("vanished")
        return real(self, source, fork_root)

    monkeypatch.setattr(wiring._Checker, "problem", problem)
    report = run(catalog)
    assert report.error == "vanished"
    assert macro(catalog) == MACRO_TEXT.encode()


def test_a_literal_obj_is_wired_and_unwired(catalog):
    write(catalog, f"{ARM}/{MACRO}", MACRO_TEXT.replace("link2.${ext}", "link2.obj"))
    original = macro(catalog)
    convert(catalog, "meshes/visual/link2.obj")
    report = run(catalog)
    assert [r.new.rsplit("/", 1)[-1] for r in report.changed] == ["link2.glb"]
    assert macro(catalog) == original.replace(b"link2.obj", b"link2.glb")
    run(catalog, undo=True)
    assert macro(catalog) == original


def test_a_mesh_in_another_fork_is_not_wired(catalog):
    other = "src/other_fork/other_description"
    write(catalog, f"{other}/package.xml", "<package><name>other_description</name></package>")
    write(catalog, f"{other}/meshes/visual/x.dae", "mesh x")
    convert(catalog, "meshes/visual/x.dae", package=other)
    write(catalog, f"{ARM}/{ENTRY}", ENTRY_TEXT.replace("</robot>", """\
  <link name="x"><visual><geometry>
    <mesh filename="package://other_description/meshes/visual/x.dae"/>
  </geometry></visual></link>
</robot>"""))
    left = [r for r in run(catalog).left if r.raw.endswith("x.dae")]
    assert len(left) == 1 and "outside the fork src/arm_fork" in left[0].reason


def test_the_command_line_reports_and_names_unknown_entries(catalog, capsys):
    convert(catalog, "meshes/visual/link0.dae")
    assert main(["--root", str(catalog), "wire", "--fork", "arm_fork", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would wire" in out and "link0.dae -> " in out and "left" in out
    assert macro(catalog) == MACRO_TEXT.encode()
    with pytest.raises(SystemExit, match="unknown catalog entry: nope"):
        main(["--root", str(catalog), "wire", "--entry", "nope"])
    with pytest.raises(SystemExit, match="no catalog entry in: other"):
        main(["--root", str(catalog), "wire", "--fork", "other"])


YAML_ROBOT = """<?xml version="1.0"?>
<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="y">
  <xacro:property name="m"
    value="${xacro.load_yaml('$(find arm_description)/config/visual.yaml')}"/>
  <link name="base">
    <visual><geometry><mesh filename="package://arm_description/${m['base']['visual']['mesh']['path']}"/></geometry></visual>
    <collision><geometry><mesh filename="package://arm_description/${m['base']['collision']['mesh']['path']}"/></geometry></collision>
  </link>
</robot>
"""

# Universal Robots' layout: the visual's path quoted, the collision naming the
# same file, and one of xacro's own tags.
YAML_TEXT = (
    "base:\r\n"
    "  visual:\r\n"
    "    mesh:\r\n"
    "      package: arm_description\r\n"
    '      path: "meshes/visual/link0.dae"\r\n'
    "  collision:\r\n"
    "    mesh:\r\n"
    "      package: arm_description\r\n"
    "      path: meshes/visual/link0.dae\r\n"
    "  yaw: !degrees 180\r\n")


def test_a_visual_named_in_yaml_is_wired_there_and_its_collision_is_not(catalog):
    write(catalog, f"{ARM}/urdf/yaml.urdf.xacro", YAML_ROBOT)
    yaml_file = write(catalog, f"{ARM}/config/visual.yaml", YAML_TEXT)
    convert(catalog, "meshes/visual/link0.dae")
    row = {"id": "y", "fork": "arm_fork", "type": "xacro",
           "path": f"{ARM}/urdf/yaml.urdf.xacro", "args": {}}
    report = wiring.wire(catalog, [row])[0]
    assert report.error is None and report.left == []
    assert [(r.file.name, r.line) for r in report.changed] == [("visual.yaml", 5)]
    assert yaml_file.read_bytes() == YAML_TEXT.replace(
        '"meshes/visual/link0.dae"', '"meshes/visual/link0.glb"').encode()
    wiring.wire(catalog, [row], undo=True)
    assert yaml_file.read_bytes() == YAML_TEXT.encode()


ANCHORED = """\
base:
  visual:
    mesh:
      package: arm_description
      path: &part meshes/visual/link0.dae
  collision:
    mesh:
      package: arm_description
      path: *part
"""


def yaml_row(catalog: Path, text: str) -> tuple[dict, Path]:
    write(catalog, f"{ARM}/urdf/yaml.urdf.xacro", YAML_ROBOT)
    return ({"id": "y", "fork": "arm_fork", "type": "xacro",
             "path": f"{ARM}/urdf/yaml.urdf.xacro", "args": {}},
            write(catalog, f"{ARM}/config/visual.yaml", text))


def test_a_yaml_value_an_anchor_shares_with_a_collision_is_left(catalog):
    row, yaml_file = yaml_row(catalog, ANCHORED)
    convert(catalog, "meshes/visual/link0.dae")
    report = wiring.wire(catalog, [row])[0]
    assert report.changed == [] and len(report.left) == 1
    assert "anchor" in report.left[0].reason
    assert yaml_file.read_text(encoding="utf-8") == ANCHORED


def test_a_yaml_value_shared_by_two_packages_needs_a_glb_in_both(catalog):
    other = "src/arm_fork/spare_description"
    write(catalog, f"{other}/package.xml", "<package><name>spare_description</name></package>")
    write(catalog, f"{other}/meshes/visual/link0.dae", "mesh spare")
    shared = ANCHORED.replace("      path: *part", "      path: meshes/visual/link1.stl") + (
        "  spare_visual:\n"
        "    mesh:\n"
        "      package: spare_description\n"
        "      path: *part\n")
    row, yaml_file = yaml_row(catalog, shared)
    convert(catalog, "meshes/visual/link0.dae")
    report = wiring.wire(catalog, [row])[0]
    assert report.error is None
    assert len(report.left) == 1 and "link0.dae: no GLB" in report.left[0].reason
    convert(catalog, "meshes/visual/link0.dae", package=other)
    assert len(wiring.wire(catalog, [row])[0].changed) == 1
    assert yaml_file.read_text(encoding="utf-8") == shared.replace("link0.dae", "link0.glb")


@pytest.mark.parametrize("spare", ["no mesh", "no package"])
def test_a_yaml_value_shared_with_a_package_where_it_means_nothing_is_left(catalog, spare):
    other = "src/arm_fork/spare_description"
    if spare == "no mesh":
        write(catalog, f"{other}/package.xml",
              "<package><name>spare_description</name></package>")
    shared = ANCHORED.replace("      path: *part", "      path: meshes/visual/link1.stl") + (
        "  spare_visual:\n"
        "    mesh:\n"
        "      package: spare_description\n"
        "      path: *part\n")
    row, yaml_file = yaml_row(catalog, shared)
    convert(catalog, "meshes/visual/link0.dae")
    report = wiring.wire(catalog, [row])[0]
    assert report.error is None and report.changed == []
    assert len(report.left) == 1
    assert "in package spare_description" in report.left[0].reason
    assert yaml_file.read_text(encoding="utf-8") == shared


MERGED = """\
defaults: &defaults
  package: {package}
base:
  visual:
    mesh:
      <<: *defaults
{own}      path: meshes/visual/link0.dae
  collision:
    mesh:
      package: arm_description
      path: meshes/visual/link1.stl
"""


@pytest.mark.parametrize("own, wired", [
    ("", False),                                    # the merged package is spare's
    ("      package: arm_description\n", True),     # its own key wins over the merge
])
def test_a_package_a_yaml_merge_key_supplies_is_the_one_checked(catalog, own, wired):
    other = "src/arm_fork/spare_description"
    write(catalog, f"{other}/package.xml", "<package><name>spare_description</name></package>")
    write(catalog, f"{other}/meshes/visual/link0.dae", "mesh spare")
    text = MERGED.format(package="spare_description", own=own)
    row, yaml_file = yaml_row(catalog, text)
    convert(catalog, "meshes/visual/link0.dae")     # arm's only: spare's has no GLB
    report = wiring.wire(catalog, [row])[0]
    assert report.error is None
    assert bool(report.changed) == wired
    expected = text.replace("link0.dae", "link0.glb") if wired else text
    assert yaml_file.read_text(encoding="utf-8") == expected


def test_a_value_merged_under_a_key_that_only_looks_like_another_is_still_seen(catalog):
    # `true` and "true" are two keys: the merged alias is kept, and it is not a visual.
    text = ANCHORED.replace("      path: *part", "      path: meshes/visual/link1.stl") + (
        "other:\n"
        "  <<: {true: *part}\n"
        '  "true": kept\n')
    row, yaml_file = yaml_row(catalog, text)
    convert(catalog, "meshes/visual/link0.dae")
    report = wiring.wire(catalog, [row])[0]
    assert report.changed == [] and len(report.left) == 1
    assert "anchor" in report.left[0].reason
    assert yaml_file.read_text(encoding="utf-8") == text


def test_a_shared_yaml_value_without_a_package_names_where_it_was_looked_for(catalog):
    # A YAML file in no package: a visual without `package:` resolves beside it.
    text = ANCHORED.replace("      path: *part", "      path: meshes/visual/link1.stl") + (
        "  spare_visual:\n"
        "    mesh:\n"
        "      path: *part\n")
    yaml_file = write(catalog, "src/arm_fork/config/visual.yaml", text)
    write(catalog, f"{ARM}/urdf/yaml.urdf.xacro", YAML_ROBOT.replace(
        "$(find arm_description)/config/visual.yaml",
        "$(find arm_description)/../config/visual.yaml"))
    row = {"id": "y", "fork": "arm_fork", "type": "xacro",
           "path": f"{ARM}/urdf/yaml.urdf.xacro", "args": {}}
    convert(catalog, "meshes/visual/link0.dae")
    report = wiring.wire(catalog, [row])[0]
    assert report.error is None and report.changed == [] and len(report.left) == 1
    assert "in the YAML file's own package or folder" in report.left[0].reason
    assert "None" not in report.left[0].reason
    assert yaml_file.read_text(encoding="utf-8") == text


def test_a_yaml_key_that_does_not_load_is_its_own_key():
    # Composes, but 2026-13-45 is a timestamp with no such month.
    text = "other:\n  2026-13-45: x\nvisual:\n  mesh: {package: p, path: m.dae}\n"
    found = list(wiring._visual_references(Path("visual.yaml"), text))
    assert [(raw, hints, problem) for _, raw, hints, problem in found] == \
        [("m.dae", ("p",), None)]


def with_an_mjcf_entry(root: Path) -> Path:
    write(root, "src/arm_fork/mjcf/arm.xml", "<mujoco><worldbody><body/></worldbody></mujoco>")
    source = root / "catalog" / "test.yaml"
    source.write_text(source.read_text(encoding="utf-8") + """\
  - id: arm_mjcf
    name: Arm
    category: arm
    submodule: arm_fork
    entry: src/arm_fork/mjcf/arm.xml
    licence: MIT
""", encoding="utf-8")
    meshkit.catalog.write(root)
    return root


def test_an_mjcf_entry_is_named_as_not_wired_and_left_out_of_its_fork(catalog):
    with_an_mjcf_entry(catalog)
    with pytest.raises(wiring.WireError, match="MJCF entries are not wired yet: arm_mjcf"):
        wiring.rows(catalog, entries=["arm_mjcf"])
    assert [r["id"] for r in wiring.rows(catalog, forks=["arm_fork"])] == ["arm"]
