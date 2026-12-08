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


def convert(root: Path, *sources: str) -> None:
    """Stand in for convert: a GLB beside each source, recorded in the fork's lock."""
    lock = locks.Lock.load(root / "src" / "arm_fork")
    for relative in sources:
        source = root / ARM / relative
        glb = write(root, f"{ARM}/{Path(relative).with_suffix('.glb').as_posix()}",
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


def test_a_changed_collision_puts_every_file_back(catalog, monkeypatch):
    convert(catalog, "meshes/visual/link0.dae")
    real = wiring._collisions

    def collisions(scanner, row, tree=None):
        found = real(scanner, row, tree)
        return found if tree is not None else found + ["moved"]

    monkeypatch.setattr(wiring, "_collisions", collisions)
    with pytest.raises(wiring.WireError, match="put back"):
        run(catalog)
    assert macro(catalog) == MACRO_TEXT.encode()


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
