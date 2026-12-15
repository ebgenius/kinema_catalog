"""scan against a small synthetic catalog, laid out the way the real one is."""

from pathlib import Path

import pytest

import meshkit.catalog
from meshkit.scan import MESH_SUFFIXES, scan

DAE = """<?xml version="1.0"?>
<COLLADA><asset><unit meter="1"/><up_axis>{axis}</up_axis></asset></COLLADA>
"""


def write(root: Path, relative: str, text: str = "") -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def catalog(tmp_path: Path) -> Path:
    arm = "src/arm_fork/arm_description"
    write(tmp_path, f"{arm}/package.xml", "<package><name>arm_description</name></package>")
    for name in ("link0", "link1"):
        write(tmp_path, f"{arm}/meshes/visual/{name}.dae", DAE.format(axis="Z_UP"))
        write(tmp_path, f"{arm}/meshes/collision/{name}.dae", DAE.format(axis="Y_UP"))
    write(tmp_path, f"{arm}/meshes/unused/spare.dae", DAE.format(axis="Z_UP"))
    write(tmp_path, f"{arm}/urdf/arm.urdf.xacro", """<?xml version="1.0"?>
<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="arm">
  <xacro:macro name="link" params="name">
    <link name="${name}">
      <visual><geometry>
        <mesh filename="package://arm_description/meshes/visual/${name}.dae"/>
      </geometry></visual>
      <collision><geometry>
        <mesh filename="package://arm_description/meshes/collision/${name}.dae"/>
      </geometry></collision>
      <collision><geometry><mesh filename="${name}.stl"/></geometry></collision>
      <!-- <visual><mesh filename="package://arm_description/meshes/unused/spare.dae"/></visual> -->
    </link>
  </xacro:macro>
  <xacro:link name="link0"/>
  <xacro:link name="link1"/>
</robot>
""")

    # Universal Robots style: meshes named in YAML, with custom tags.
    ur = "src/ur_fork/ur_description"
    write(tmp_path, f"{ur}/package.xml", "<package><name>ur_description</name></package>")
    write(tmp_path, f"{ur}/meshes/ur5/visual/base.dae", DAE.format(axis="Z_UP"))
    write(tmp_path, f"{ur}/config/ur5/visual_parameters.yaml", """
offsets:
  shoulder_offset: !degrees 90.0
mesh_files:
  base:
    visual:
      mesh:
        package: ur_description
        path: meshes/ur5/visual/base.dae
""")

    # Only a rendered robot can say which of these it uses.
    param = "src/param_fork/param_description"
    write(tmp_path, f"{param}/package.xml", "<package><name>param_description</name></package>")
    write(tmp_path, f"{param}/meshes/a.dae", DAE.format(axis="Z_UP"))
    write(tmp_path, f"{param}/meshes/b.dae", DAE.format(axis="Z_UP"))
    write(tmp_path, f"{param}/urdf/common.xacro", """<?xml version="1.0"?>
<robot xmlns:xacro="http://www.ros.org/wiki/xacro">
  <xacro:macro name="mlink" params="mesh_path mesh_filename">
    <link name="${mesh_filename}"><visual><geometry>
      <mesh filename="${mesh_path}/${mesh_filename}"/>
    </geometry></visual></link>
  </xacro:macro>
</robot>
""")
    write(tmp_path, f"{param}/urdf/robot.urdf.xacro", """<?xml version="1.0"?>
<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="p">
  <xacro:arg name="which" default="a"/>
  <xacro:include filename="$(find param_description)/urdf/common.xacro"/>
  <xacro:mlink mesh_path="package://param_description/meshes" mesh_filename="$(arg which).dae"/>
</robot>
""")

    write(tmp_path, "catalog/test.yaml", f"""family: test
maker: Test
entries:
  - id: p
    name: P
    category: arm
    submodule: param_fork
    entry: {param}/urdf/robot.urdf.xacro
    args:
      which: b
    licence: MIT
""")
    meshkit.catalog.write(tmp_path)
    return tmp_path


def roles(inventory, fork):
    return {m.path.relative_to(inventory.root / "src").as_posix(): m.roles
            for m in inventory.in_fork(fork)}


def test_visual_and_collision_come_from_the_reference(catalog):
    found = roles(scan(catalog, render=False), "arm_fork")
    base = "arm_fork/arm_description/meshes"
    assert found[f"{base}/visual/link0.dae"] == {"visual"}
    assert found[f"{base}/visual/link1.dae"] == {"visual"}
    assert found[f"{base}/collision/link0.dae"] == {"collision"}


def test_commented_references_do_not_count(catalog):
    found = roles(scan(catalog, render=False), "arm_fork")
    assert found["arm_fork/arm_description/meshes/unused/spare.dae"] == set()


def test_a_literal_stl_is_not_an_unresolved_dae(catalog):
    assert scan(catalog, render=False).unresolved("arm_fork") == []


def test_yaml_with_custom_tags_is_read(catalog):
    found = roles(scan(catalog, render=False), "ur_fork")
    assert found["ur_fork/ur_description/meshes/ur5/visual/base.dae"] == {"visual"}


def test_up_axis_is_read(catalog):
    inventory = scan(catalog, render=False)
    axes = {m.path.parent.name: m.up_axis for m in inventory.in_fork("arm_fork")}
    assert axes["visual"] == "Z_UP" and axes["collision"] == "Y_UP"


def test_all_variable_reference_is_unresolved_not_greedy(catalog):
    inventory = scan(catalog, render=False)
    assert all(not m.roles for m in inventory.in_fork("param_fork"))
    assert any("all variables" in (r.problem or "") for r in inventory.unresolved("param_fork"))


def test_rendered_manifest_robot_resolves_exactly(catalog):
    found = roles(scan(catalog), "param_fork")
    assert found["param_fork/param_description/meshes/b.dae"] == {"visual"}
    assert found["param_fork/param_description/meshes/a.dae"] == set()


def test_a_wrapper_outside_src_renders_into_its_entrys_fork(catalog):
    # descriptions/clearpath/ is the real case: the entry point lives in this
    # repository, and every mesh it renders belongs to the entry's submodule.
    write(catalog, "descriptions/test/wrapped.urdf.xacro", """<?xml version="1.0"?>
<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="w">
  <xacro:include filename="$(find param_description)/urdf/common.xacro"/>
  <xacro:mlink mesh_path="package://param_description/meshes" mesh_filename="a.dae"/>
</robot>
""")
    source = catalog / "catalog" / "test.yaml"
    source.write_text(source.read_text(encoding="utf-8") + """\
  - id: wrapped
    name: Wrapped
    category: mobile
    submodule: param_fork
    entry: descriptions/test/wrapped.urdf.xacro
    licence: MIT
""", encoding="utf-8")
    meshkit.catalog.write(catalog)

    inventory = scan(catalog)
    assert roles(inventory, "param_fork")["param_fork/param_description/meshes/a.dae"] == {
        "visual"}
    wrapped = [r for r in inventory.refs if r.via == "rendered:wrapped"]
    assert wrapped and {r.fork for r in wrapped} == {"param_fork"}


def test_a_missing_index_is_an_error_not_a_scan_without_robots(catalog):
    # Before `meshkit index` has run, a scan that quietly skipped the rendered
    # pass would report every mesh only a rendered robot uses as unreferenced.
    (catalog / "catalog.json").unlink()
    with pytest.raises(meshkit.catalog.CatalogError, match="meshkit index"):
        scan(catalog)
    assert scan(catalog, render=False).forks()     # the static pass needs no index


def test_unparsable_yaml_is_unresolved_in_its_own_fork(catalog):
    write(catalog, "src/ur_fork/ur_description/config/broken.yaml",
          "mesh: meshes/base.dae\n  bad: [indent\n")
    problems = [r.problem for r in scan(catalog, render=False).unresolved("ur_fork")]
    assert "YAML mentions .dae but could not be parsed" in problems


def test_fork_with_only_unresolved_references_is_listed(catalog):
    # No .dae of its own, and its one reference names a package the catalog
    # does not carry: exactly the fork `scan --unresolved` has to show.
    ghost = "src/ghost_fork/ghost_description"
    write(catalog, f"{ghost}/package.xml", "<package><name>ghost_description</name></package>")
    write(catalog, f"{ghost}/urdf/ghost.urdf", """<?xml version="1.0"?>
<robot name="ghost"><link name="base"><visual><geometry>
  <mesh filename="package://missing_description/meshes/base.dae"/>
</geometry></visual></link></robot>
""")
    inventory = scan(catalog, render=False)
    assert "ghost_fork" in inventory.forks()
    assert [r.problem for r in inventory.unresolved("ghost_fork")] == [
        "package 'missing_description' is not in the catalog"]


def test_by_default_only_dae_is_inventoried(catalog):
    write(catalog, "src/arm_fork/arm_description/meshes/visual/link2.stl")
    meshes = scan(catalog, render=False).in_fork("arm_fork")
    assert all(m.path.suffix == ".dae" for m in meshes)


def test_convert_finds_stl_and_obj_visuals_by_their_reference(catalog):
    arm = "src/arm_fork/arm_description"
    write(catalog, f"{arm}/meshes/visual/hand.STL")
    write(catalog, f"{arm}/meshes/visual/finger.obj")
    write(catalog, f"{arm}/urdf/hand.urdf", """<robot name="hand"><link name="hand">
  <visual><geometry><mesh filename="package://arm_description/meshes/visual/hand.STL"/></geometry></visual>
  <visual><geometry><mesh filename="package://arm_description/meshes/visual/finger.obj"/></geometry></visual>
</link></robot>""")

    inventory = scan(catalog, render=False, suffixes=MESH_SUFFIXES)

    visual = {m.path.name for m in inventory.visual("arm_fork")}
    assert {"hand.STL", "finger.obj", "link0.dae", "link1.dae"} <= visual
    stl = next(m for m in inventory.in_fork("arm_fork") if m.path.name == "hand.STL")
    assert stl.up_axis is None                     # only a .dae declares one
    # The collision ${name}.stl, a bare variable with no folder, is now this
    # scan's concern, and too broad to resolve; a .dae-only scan ignored it.
    problems = {r.raw: r.problem for r in inventory.unresolved("arm_fork")}
    assert problems == {"${name}.stl": "reference is all variables; it would match every mesh"}


def test_a_path_relative_to_the_urdf_climbs_from_its_folder(catalog):
    """../meshes/x from urdf/ is <package>/meshes/x, as the launcher rewrites it
    (#76): unitree's a2 and as2 name every mesh so."""
    from meshkit.scan import Scanner
    arm = catalog / "src/arm_fork/arm_description"
    urdf = arm / "urdf/arm.urdf.xacro"
    write(arm, "deep/meshes/visual/link0.dae", DAE.format(axis="Z_UP"))
    scanner = Scanner(catalog, MESH_SUFFIXES)
    scanner.index()
    climbed, _ = scanner.resolve("../meshes/visual/link0.dae", urdf, fork="arm_fork")
    assert climbed == [(arm / "meshes/visual/link0.dae").resolve()]
    here, _ = scanner.resolve("./../meshes/visual/link1.dae", urdf, fork="arm_fork")
    assert here == [(arm / "meshes/visual/link1.dae").resolve()]
    nested = arm / "deep/urdf/robot.urdf"
    two_up, _ = scanner.resolve("../../meshes/visual/link0.dae", nested, fork="arm_fork")
    assert two_up == [(arm / "meshes/visual/link0.dae").resolve()]
    # A climb is not tried from the package root as well: from urdf/sub/ this
    # names urdf/meshes/..., which is not there, not the package's meshes/.
    wrong, problem = scanner.resolve("../meshes/visual/link0.dae", arm / "urdf/sub/x.urdf",
                                     fork="arm_fork")
    assert wrong == [] and "no" in problem
    missing, problem = scanner.resolve("../nowhere/link0.dae", urdf, fork="arm_fork")
    assert missing == [] and "no" in problem


def test_a_rendered_relative_path_is_read_from_the_mesh_base(catalog):
    """The launcher rewrites a rendered robot's relative mesh paths against its
    catalog mesh_base, whichever file declared them (#76)."""
    from meshkit.scan import Scanner, mesh_base
    arm = catalog / "src/arm_fork/arm_description"
    row = {"path": "src/arm_fork/arm_description/urdf/arm.urdf.xacro",
           "mesh_base": "src/arm_fork/arm_description/meshes"}
    assert mesh_base(catalog, row) == (arm / "meshes").resolve()
    assert mesh_base(catalog, dict(row, mesh_base=None)) == (arm / "urdf").resolve()
    scanner = Scanner(catalog, MESH_SUFFIXES)
    scanner.index()
    # Declared in an include two folders down, read from the mesh base all the same.
    include = arm / "urdf/parts/legs/leg.xacro"
    found, _ = scanner.resolve("visual/link0.dae", include, fork="arm_fork",
                               base=mesh_base(catalog, row))
    assert found == [(arm / "meshes/visual/link0.dae").resolve()]
    climbed, _ = scanner.resolve("../meshes/visual/link1.dae", include, fork="arm_fork",
                                 base=mesh_base(catalog, dict(row, mesh_base=None)))
    assert climbed == [(arm / "meshes/visual/link1.dae").resolve()]
