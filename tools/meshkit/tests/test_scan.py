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


# ------------------------------------------------------------------------- MJCF

MJCF_ARM = """<mujoco model="arm">
  <compiler meshdir="assets"/>
  <default>
    <default class="visual"><geom type="mesh" contype="0" conaffinity="0" group="2"/></default>
    <default class="collision"><geom type="mesh" group="3"/></default>
  </default>
  <asset>
    <mesh file="base.obj"/>
    <mesh name="base_hull" file="hulls/base.stl"/>
    <mesh name="shell" file="shell.stl"/>
    <mesh name="fit" file="fit.stl"/>
    <mesh name="spare" file="spare.stl"/>
    <mesh name="gone" file="gone.stl"/>
    <model name="tool" file="tool/tool.xml"/>
  </asset>
  <worldbody>
    <body name="base" childclass="visual">
      <geom mesh="base"/>
      <geom class="collision" mesh="base_hull"/>
      <body name="link">
        <!-- no class of its own: group 0, colliding, so drawn and collided -->
        <geom class="main" type="mesh" mesh="shell"/>
        <geom class="main" type="box" mesh="fit"/>
        <geom mesh="gone"/>
        <attach model="tool" body="tool" prefix="tool_"/>
      </body>
    </body>
  </worldbody>
</mujoco>
"""

MJCF_TOOL = """<mujoco model="tool">
  <compiler meshdir="tool_assets"/>
  <asset><mesh file="tip.obj"/></asset>
  <worldbody><body name="tool">
    <geom type="mesh" mesh="tip" contype="0" conaffinity="0"/>
  </body></worldbody>
</mujoco>
"""


@pytest.fixture
def mjcf(catalog: Path) -> Path:
    model = "src/mj_fork/arm"
    write(catalog, f"{model}/arm.xml", MJCF_ARM)
    write(catalog, f"{model}/scene.xml", """<mujoco model="scene">
  <include file="arm.xml"/>
  <worldbody><geom name="floor" type="plane" size="1 1 0.1"/></worldbody>
</mujoco>
""")
    write(catalog, f"{model}/tool/tool.xml", MJCF_TOOL)
    for name in ("base.obj", "hulls/base.stl", "shell.stl", "fit.stl", "spare.stl", "unused.obj"):
        write(catalog, f"{model}/assets/{name}", "solid x\nendsolid x\n")
    write(catalog, f"{model}/tool/tool_assets/tip.obj", "v 0 0 0\n")
    # Read alone, a model whose class is defined elsewhere: MuJoCo refuses it.
    write(catalog, "src/mj_fork/broken/broken.xml",
          '<mujoco><worldbody><body><geom class="nowhere" size="1"/></body></worldbody></mujoco>')
    # Simulation material in a fork the catalog reads as URDF: every geom in
    # group 0, so it would call the collision meshes visual if it were read.
    write(catalog, "src/arm_fork/arm_description/mjcf/arm.xml", """<mujoco>
  <compiler meshdir="../meshes/collision"/>
  <asset><mesh file="link0.dae"/></asset>
  <worldbody><body><geom type="mesh" mesh="link0"/></body></worldbody>
</mujoco>
""")
    with (catalog / "catalog" / "test.yaml").open("a", encoding="utf-8") as handle:
        handle.write(f"""  - id: mj
    name: MJ
    category: arm
    submodule: mj_fork
    entry: {model}/arm.xml
    licence: MIT
""")
    meshkit.catalog.write(catalog)
    return catalog


def test_an_mjcf_geom_takes_its_role_from_its_group_and_collisions(mjcf):
    found = roles(scan(mjcf, render=False, suffixes=MESH_SUFFIXES), "mj_fork")
    assert found == {
        "mj_fork/arm/assets/base.obj": {"visual"},            # class visual, by childclass
        "mj_fork/arm/assets/hulls/base.stl": {"collision"},   # class collision: group 3
        "mj_fork/arm/assets/shell.stl": {"visual", "collision"},
        "mj_fork/arm/assets/fit.stl": {"other"},              # a box fitted to it, not drawn
        "mj_fork/arm/assets/spare.stl": {"other"},            # declared, so loaded; no geom
        "mj_fork/arm/assets/unused.obj": set(),               # named by no model
        "mj_fork/arm/tool/tool_assets/tip.obj": {"visual"},   # attached, under its own meshdir
    }


def test_an_mjcf_file_names_what_it_cannot_resolve(mjcf):
    problems = {(r.source.name, Path(r.raw).name, r.problem)
                for r in scan(mjcf, render=False, suffixes=MESH_SUFFIXES).unresolved("mj_fork")}
    # Read through scene.xml, which includes it; MuJoCo names an included
    # file's missing mesh by its absolute path.
    assert ("scene.xml", "gone.stl", "no such mesh file") in problems
    assert any(name == "broken.xml" and problem.startswith("MuJoCo cannot read it: ")
               for name, _, problem in problems)
    assert len(problems) == 2


def test_a_file_another_model_includes_is_read_through_it_not_alone(mjcf):
    # arm.xml is read through scene.xml: once, not again on its own.
    gone = [r for r in scan(mjcf, render=False, suffixes=MESH_SUFFIXES).refs
            if Path(r.raw).name == "gone.stl"]
    assert [r.source.name for r in gone] == ["scene.xml"]


def test_mjcf_in_a_fork_the_catalog_reads_as_urdf_decides_nothing(mjcf):
    found = roles(scan(mjcf, render=False), "arm_fork")
    assert found["arm_fork/arm_description/meshes/collision/link0.dae"] == {"collision"}
    assert scan(mjcf, render=False).unresolved("arm_fork") == []


def test_an_mjcf_entry_no_static_read_covered_is_read_as_rendered(mjcf, monkeypatch):
    import meshkit.scan

    # The safety net: were the static pass to miss the entry, it is read anyway.
    monkeypatch.setattr(meshkit.scan.Scanner, "scan_mjcf_models", lambda self, paths: None)
    refs = scan(mjcf, suffixes=MESH_SUFFIXES).refs
    rendered = {(r.raw, r.role) for r in refs if r.via == "rendered:mj" and not r.problem}
    assert ("base.obj", "visual") in rendered
    assert ("tip.obj", "visual") in rendered


def test_by_default_mjcf_meshes_that_are_not_dae_are_not_inventoried(mjcf):
    assert scan(mjcf, render=False).in_fork("mj_fork") == []


def test_scan_all_formats_lists_an_mjcf_forks_visuals(mjcf, capsys):
    from meshkit.cli import main

    main(["--root", str(mjcf), "scan", "--all-formats", "--fork", "mj_fork", "--list", "visual"])
    assert capsys.readouterr().out.split() == [
        "src/mj_fork/arm/assets/base.obj",
        "src/mj_fork/arm/assets/shell.stl",
        "src/mj_fork/arm/tool/tool_assets/tip.obj",
    ]
    main(["--root", str(mjcf), "scan", "--fork", "mj_fork", "--list", "visual"])
    assert capsys.readouterr().out == ""            # .dae alone, as scan has always listed


def test_an_mjcf_model_behind_a_long_header_is_still_read(mjcf):
    licence = "<!--\n" + "Licensed under the Apache License, Version 2.0.\n" * 200 + "-->\n"
    write(mjcf, "src/mj_fork/long/long.xml", licence + """<mujoco>
  <asset><mesh file="long.stl"/></asset>
  <worldbody><body><geom type="mesh" mesh="long"/></body></worldbody>
</mujoco>
""")
    write(mjcf, "src/mj_fork/long/long.stl")
    assert len(licence) > 4096
    found = roles(scan(mjcf, render=False, suffixes=MESH_SUFFIXES), "mj_fork")
    assert found["mj_fork/long/long.stl"] == {"visual", "collision"}   # group 0, colliding


def test_attached_models_alike_in_meshdir_and_file_each_keep_their_folder(mjcf):
    model = "src/mj_fork/pair"
    for side in ("left", "right"):
        write(mjcf, f"{model}/{side}/hand.xml", MJCF_TOOL.replace('model="tool"', f'model="{side}"'))
    write(mjcf, f"{model}/left/tool_assets/tip.obj")      # the right hand's is missing
    write(mjcf, f"{model}/pair.xml", """<mujoco>
  <asset>
    <model name="left" file="left/hand.xml"/>
    <model name="right" file="right/hand.xml"/>
  </asset>
  <worldbody><body name="base">
    <attach model="left" body="tool" prefix="l_"/>
    <attach model="right" body="tool" prefix="r_"/>
  </body></worldbody>
</mujoco>
""")
    inventory = scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
    assert roles(inventory, "mj_fork")["mj_fork/pair/left/tool_assets/tip.obj"] == {"visual"}
    # The right hand's missing tip is named by that hand's own read, once.
    assert [(r.source.relative_to(mjcf / model).as_posix(), r.raw, r.problem)
            for r in inventory.unresolved("mj_fork") if "pair" in r.source.parts] == \
        [("right/hand.xml", "tip.obj", "no such mesh file")]


def test_an_include_found_beside_the_main_model_is_not_read_alone(mjcf):
    # sub/a.xml includes "parts.xml", which MuJoCo finds beside scene.xml.
    # parts.xml uses scene.xml's class, so read alone it would be refused.
    write(mjcf, "src/mj_fork/nest/scene.xml", """<mujoco>
  <default><default class="v"><geom type="mesh" group="2" contype="0" conaffinity="0"/></default></default>
  <include file="sub/a.xml"/>
</mujoco>
""")
    write(mjcf, "src/mj_fork/nest/sub/a.xml", '<mujoco><include file="parts.xml"/></mujoco>')
    write(mjcf, "src/mj_fork/nest/parts.xml", """<mujoco>
  <asset><mesh file="part.stl"/></asset>
  <worldbody><body><geom class="v" mesh="part"/></body></worldbody>
</mujoco>
""")
    write(mjcf, "src/mj_fork/nest/part.stl")
    inventory = scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
    assert roles(inventory, "mj_fork")["mj_fork/nest/part.stl"] == {"visual"}
    assert not [r for r in inventory.unresolved("mj_fork") if r.source.name == "parts.xml"]


def test_an_attached_mesh_whose_folder_is_unknown_is_reported_not_rehomed(mjcf, monkeypatch):
    import meshkit.scan

    # A file of the same name in the attaching model's folder must not be claimed.
    write(mjcf, "src/mj_fork/arm/tool_assets/tip.obj")
    monkeypatch.setattr(meshkit.scan, "_attached_meshes", lambda path, chain=frozenset(): [])
    inventory = scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
    assert roles(inventory, "mj_fork")["mj_fork/arm/tool_assets/tip.obj"] == set()
    assert ("tip.obj", "attached, but from no model file found") in {
        (r.raw, r.problem) for r in inventory.unresolved("mj_fork")}


def test_mjcf_file_names_are_read_with_their_entities_decoded(mjcf):
    model = "src/mj_fork/amp"
    write(mjcf, f"{model}/hand&tool.xml", MJCF_TOOL)
    write(mjcf, f"{model}/tool_assets/tip.obj")
    write(mjcf, f"{model}/parts & more.xml", '<mujoco><worldbody><body name="base">'
          '<attach model="t" body="tool" prefix="t_"/></body></worldbody></mujoco>')
    write(mjcf, f"{model}/amp.xml", """<mujoco>
  <asset><model name="t" file="hand&amp;tool.xml"/></asset>
  <include file="parts &amp; more.xml"/>
</mujoco>
""")
    inventory = scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
    assert roles(inventory, "mj_fork")["mj_fork/amp/tool_assets/tip.obj"] == {"visual"}
    assert not [r for r in inventory.unresolved("mj_fork") if "amp" in r.source.parts]


def test_static_mjcf_without_an_index_is_named_unread_not_a_failed_scan(mjcf):
    (mjcf / "catalog.json").unlink()
    with pytest.raises(meshkit.catalog.CatalogError, match="meshkit index"):
        scan(mjcf)                                  # the rendered pass needs it
    inventory = scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
    unread = {r.source.name for r in inventory.unresolved("mj_fork")
              if r.problem.startswith("MJCF not read: ")}
    assert {"arm.xml", "scene.xml", "tool.xml"} <= unread
    assert roles(inventory, "arm_fork")              # the URDF forks are scanned as before


@pytest.mark.parametrize(("text", "expected"), [
    ("<mujoco/>", True),
    ('﻿<?xml version="1.0"?>\n<!-- a -->\n<!DOCTYPE m>\n<mujoco model="x">', True),
    ("<mujocox/>", False),
    ("<robot/>", False),
    ("<!-- never closed <mujoco/>", False),
    # Many header comments before another root: a pattern backtracking over
    # them took seconds at 24 and grows exponentially; the walk is linear.
    ("<!-- x -->\n" * 200 + "<robot/>", False),
    ("<!-- x -->\n" * 200 + "<mujoco>", True),
])
def test_an_mjcf_file_is_told_by_its_first_element(tmp_path, text, expected):
    from meshkit.scan import _is_mjcf

    path = tmp_path / "m.xml"
    path.write_text(text, encoding="utf-8")
    assert _is_mjcf(path) is expected


@pytest.mark.parametrize("text", [
    '<mujoco><worldbody><body><geom size="1"/></body>',              # truncated
    "<mujoco>\n<<<<<<< HEAD\n<worldbody/>\n=======\n>>>>>>> x\n</mujoco>",
])
def test_an_mjcf_file_that_is_not_xml_is_reported_not_dropped(mjcf, text):
    write(mjcf, "src/mj_fork/torn/torn.xml", text)
    problems = [r.problem for r in scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
                .unresolved("mj_fork") if r.source.name == "torn.xml"]
    assert len(problems) == 1 and problems[0].startswith("MuJoCo cannot read it: ")


def test_an_mjcf_file_only_mujoco_parses_is_read_by_it(mjcf):
    # An unescaped & is not XML, but MuJoCo's parser takes it: MuJoCo decides.
    write(mjcf, "src/mj_fork/amp2/amp.xml", """<mujoco model="a & b">
  <asset><mesh file="m.stl"/></asset>
  <worldbody><body><geom type="mesh" mesh="m"/></body></worldbody>
</mujoco>
""")
    write(mjcf, "src/mj_fork/amp2/m.stl")
    found = roles(scan(mjcf, render=False, suffixes=MESH_SUFFIXES), "mj_fork")
    assert found["mj_fork/amp2/m.stl"] == {"visual", "collision"}


@pytest.mark.parametrize(("scene", "source"), [
    (True, "scene.xml"),        # arm.xml read through the scene that includes it
    (False, "arm.xml"),         # arm.xml a model of its own
])
def test_an_mjcf_entry_a_static_read_covered_is_not_read_twice(mjcf, scene, source):
    if not scene:
        (mjcf / "src/mj_fork/arm/scene.xml").unlink()
    inventory = scan(mjcf, suffixes=MESH_SUFFIXES)
    gone = [r for r in inventory.unresolved("mj_fork") if Path(r.raw).name == "gone.stl"]
    assert [(r.source.name, r.via) for r in gone] == [(source, "static")]
    assert not [r for r in inventory.refs if r.via == "rendered:mj"]


def test_an_attached_mesh_is_stripped_by_the_attaching_models_strippath(mjcf):
    # MuJoCo 4.2 strips an attached model's mesh paths by the attaching
    # model's strippath, not its own (MjsCompiler has none).
    model = "src/mj_fork/strip"
    write(mjcf, f"{model}/tool/tool.xml", """<mujoco model="t">
  <compiler meshdir="assets" strippath="false"/>
  <asset><mesh file="sub/tip.obj"/></asset>
  <worldbody><body name="tool"><geom type="mesh" mesh="tip" contype="0" conaffinity="0"/></body></worldbody>
</mujoco>
""")
    write(mjcf, f"{model}/tool/assets/tip.obj")
    write(mjcf, f"{model}/tool/assets/sub/tip.obj")
    write(mjcf, f"{model}/strip.xml", """<mujoco>
  <compiler strippath="true"/>
  <asset><model name="t" file="tool/tool.xml"/></asset>
  <worldbody><body name="b"><attach model="t" body="tool" prefix="x_"/></body></worldbody>
</mujoco>
""")
    inventory = scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
    claimed = {(r.source.name, r.matches[0].relative_to(mjcf / model).as_posix(), r.role)
               for r in inventory.refs if r.matches and "strip" in r.source.parts}
    # Through the attachment, what MuJoCo loads; the tool read on its own,
    # under its own strippath, claims its own file.
    assert claimed == {("strip.xml", "tool/assets/tip.obj", "visual"),
                       ("tool.xml", "tool/assets/sub/tip.obj", "visual")}


def test_convert_says_what_the_scan_of_its_fork_could_not_read(mjcf, monkeypatch, capsys):
    import meshkit.cli
    from meshkit.blender import BlenderNotFound
    from meshkit.cli import main

    def no_blender():
        raise BlenderNotFound("none here")

    monkeypatch.setattr(meshkit.cli, "find_blender", no_blender)
    # A collision-only mesh that is missing: convert would not take it anyway.
    write(mjcf, "src/mj_fork/hull/hull.xml", """<mujoco>
  <asset><mesh file="missing_hull.stl"/></asset>
  <worldbody><body><geom type="mesh" mesh="missing_hull" group="3"/></body></worldbody>
</mujoco>
""")
    # A missing mesh no geom uses ("other"), and a model MuJoCo cannot read.
    write(mjcf, "src/mj_fork/spare/spare.xml", """<mujoco>
  <asset><mesh file="missing_spare.stl"/></asset>
  <worldbody><body><geom size="1"/></body></worldbody>
</mujoco>
""")
    write(mjcf, "src/mj_fork/odd/odd.xml", "<mujoco><worldbody><odd_element/></worldbody></mujoco>")
    with pytest.raises(SystemExit):
        main(["--root", str(mjcf), "convert", "--fork", "mj_fork", "--dry-run"])
    out = capsys.readouterr().out
    # Only those that could hide a visual mesh: a collision reference is no loss.
    unresolved = scan(mjcf, suffixes=MESH_SUFFIXES).unresolved("mj_fork")
    counted = [r for r in unresolved if r.role == "visual" or not r.raw]
    assert any(r.source.name == "odd.xml" for r in counted)                 # unread: counted
    assert not any(r.source.name in ("hull.xml", "spare.xml") for r in counted)
    assert {r.source.name for r in unresolved} >= {"hull.xml", "spare.xml", "odd.xml"}
    assert f"note: mj_fork: {len(counted)} reference(s) the scan could not resolve" in out
    assert "meshkit scan --all-formats --fork mj_fork --unresolved" in out


def test_a_file_that_is_never_read_takes_no_model_from_the_scan(mjcf):
    # parts.xml has no world, so MuJoCo never reads it as a model: the tool it
    # declares is still read, as a model of its own.
    write(mjcf, "src/mj_fork/lone/parts.xml", """<mujoco>
  <asset><model name="t" file="tool/tool.xml"/></asset>
</mujoco>
""")
    write(mjcf, "src/mj_fork/lone/tool/tool.xml", """<mujoco model="t">
  <asset><mesh file="lone_tip.obj"/></asset>
  <worldbody><body name="tool"><geom type="mesh" mesh="lone_tip"/></body></worldbody>
</mujoco>
""")
    write(mjcf, "src/mj_fork/lone/tool/lone_tip.obj")
    found = roles(scan(mjcf, render=False, suffixes=MESH_SUFFIXES), "mj_fork")
    assert found["mj_fork/lone/tool/lone_tip.obj"] == {"visual", "collision"}


def test_what_a_model_mujoco_refuses_covers_is_read_on_its_own(mjcf):
    # MuJoCo cannot read the scene (an element it does not know), so the arm
    # it includes is read as a model of its own, rather than going unread.
    write(mjcf, "src/mj_fork/arm/scene.xml", """<mujoco>
  <include file="arm.xml"/>
  <worldbody><floor_of_the_future/></worldbody>
</mujoco>
""")
    inventory = scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
    sources = {(r.source.name, r.problem.split(":")[0] if r.problem else None)
               for r in inventory.refs if r.fork == "mj_fork" and r.source.parent.name == "arm"}
    assert ("scene.xml", "MuJoCo cannot read it") in sources
    assert ("arm.xml", None) in sources
    assert "visual" in roles(inventory, "mj_fork")["mj_fork/arm/assets/base.obj"]


@pytest.mark.parametrize("declaration", [
    '<?xml version="1.0" encoding="not-an-encoding"?>\n',         # Python knows no such codec
    "",
])
def test_an_mjcf_file_xml_refuses_still_has_its_attachments_found(mjcf, declaration):
    # A bare & is not XML, but MuJoCo reads it: the tool attached is still found.
    write(mjcf, "src/mj_fork/amp3/amp.xml", declaration + """<mujoco model="R&D arm">
  <asset><model name="t" file="tool/tool.xml"/></asset>
  <worldbody><body name="b"><attach model="t" body="tool" prefix="x_"/></body></worldbody>
</mujoco>
""")
    write(mjcf, "src/mj_fork/amp3/tool/tool.xml", """<mujoco model="t">
  <asset><mesh file="amp_tip.obj"/></asset>
  <worldbody><body name="tool"><geom type="mesh" mesh="amp_tip"/></body></worldbody>
</mujoco>
""")
    write(mjcf, "src/mj_fork/amp3/tool/amp_tip.obj")
    inventory = scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
    assert roles(inventory, "mj_fork")["mj_fork/amp3/tool/amp_tip.obj"] == {"visual", "collision"}
    assert not [r for r in inventory.unresolved("mj_fork") if r.source.parent.name == "amp3"]


@pytest.mark.parametrize("spoil", [
    lambda path: path.write_bytes(b'{"schema_version": "\xff\xfe"}'),      # not UTF-8
    lambda path: (path.unlink(), path.mkdir()),                           # not a file
])
def test_a_static_scan_with_an_unreadable_index_says_the_mjcf_went_unread(mjcf, spoil):
    spoil(mjcf / "catalog.json")
    inventory = scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
    unread = [r for r in inventory.unresolved("mj_fork") if r.problem.startswith("MJCF not read: ")]
    assert unread
    assert inventory.forks()            # the rest of the scan stands


def test_a_model_attached_within_an_attached_model_has_its_meshes_found(mjcf):
    # MuJoCo names the grandchild's mesh with both prefixes, outer first
    # (out_in_grand_tip, checked with 4.2), and reads it from its own folder.
    model = "src/mj_fork/nest"
    write(mjcf, f"{model}/a/b/grand.xml", """<mujoco model="g">
  <asset><mesh file="grand_tip.obj"/></asset>
  <worldbody><body name="gb"><geom type="mesh" mesh="grand_tip" group="2" contype="0" conaffinity="0"/></body></worldbody>
</mujoco>
""")
    write(mjcf, f"{model}/a/child.xml", """<mujoco model="c">
  <asset><mesh file="child_link.obj"/><model name="g" file="b/grand.xml"/></asset>
  <worldbody><body name="cb"><geom type="mesh" mesh="child_link"/>
    <attach model="g" body="gb" prefix="in_"/></body></worldbody>
</mujoco>
""")
    write(mjcf, f"{model}/nest.xml", """<mujoco>
  <asset><model name="c" file="a/child.xml"/></asset>
  <worldbody><body name="m"><attach model="c" body="cb" prefix="out_"/></body></worldbody>
</mujoco>
""")
    write(mjcf, f"{model}/a/b/grand_tip.obj")
    write(mjcf, f"{model}/a/child_link.obj")
    inventory = scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
    found = roles(inventory, "mj_fork")
    assert found["mj_fork/nest/a/b/grand_tip.obj"] == {"visual"}
    assert found["mj_fork/nest/a/child_link.obj"] == {"visual", "collision"}
    assert not [r for r in inventory.unresolved("mj_fork") if "nest" in r.source.parts]


@pytest.mark.parametrize("attach", [
    "",                                                        # declared, attached nowhere
    '<attach model="t" body="hand" prefix="x_"/>',             # a part of it
])
def test_a_model_another_declares_or_attaches_in_part_is_read_on_its_own(mjcf, attach):
    write(mjcf, "src/mj_fork/part/part.xml", f"""<mujoco>
  <asset><model name="t" file="tool/tool.xml"/></asset>
  <worldbody><body name="b">{attach}</body></worldbody>
</mujoco>
""")
    write(mjcf, "src/mj_fork/part/tool/tool.xml", """<mujoco model="t">
  <asset><mesh file="part_arm.obj"/><mesh file="part_hand.obj"/></asset>
  <worldbody><body name="arm"><geom type="mesh" mesh="part_arm"/>
    <body name="hand"><geom type="mesh" mesh="part_hand"/></body></body></worldbody>
</mujoco>
""")
    write(mjcf, "src/mj_fork/part/tool/part_arm.obj")
    write(mjcf, "src/mj_fork/part/tool/part_hand.obj")
    inventory = scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
    found = roles(inventory, "mj_fork")
    assert "visual" in found["mj_fork/part/tool/part_arm.obj"]       # only its own read draws it
    assert "visual" in found["mj_fork/part/tool/part_hand.obj"]
    # Found by both reads, the hand is listed once.
    hand = [r for r in inventory.refs if r.matches and r.matches[0].name == "part_hand.obj"
            and r.role == "visual"]
    assert len(hand) == 1


def test_an_entity_mujoco_does_not_define_is_taken_as_text(mjcf):
    # MuJoCo reads model="R&D;" as R&D; (checked with 4.2): the attachment is found.
    write(mjcf, "src/mj_fork/ent/ent.xml", """<mujoco model="R&D; arm &amp; &#38;">
  <asset><model name="t" file="tool/tool.xml"/></asset>
  <worldbody><body name="b"><attach model="t" body="tool" prefix="x_"/></body></worldbody>
</mujoco>
""")
    write(mjcf, "src/mj_fork/ent/tool/tool.xml", """<mujoco model="t">
  <asset><mesh file="ent_tip.obj"/></asset>
  <worldbody><body name="tool"><geom type="mesh" mesh="ent_tip"/></body></worldbody>
</mujoco>
""")
    write(mjcf, "src/mj_fork/ent/tool/ent_tip.obj")
    inventory = scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
    assert not [r for r in inventory.unresolved("mj_fork") if "ent" in r.source.parts]
    assert any(r.source.name == "ent.xml" and r.matches for r in inventory.refs)


def test_two_models_missing_the_same_file_are_both_named(mjcf):
    for name in ("one", "two"):
        write(mjcf, f"src/mj_fork/same/{name}.xml", """<mujoco>
  <asset><mesh file="shared_gone.stl"/></asset>
  <worldbody><body><geom type="mesh" mesh="shared_gone"/></body></worldbody>
</mujoco>
""")
    missing = [r.source.name for r in scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
               .unresolved("mj_fork") if r.raw == "shared_gone.stl" and r.role == "visual"]
    assert sorted(missing) == ["one.xml", "two.xml"]


def test_a_mesh_an_attached_model_misses_is_named_once_by_its_own_read(mjcf):
    write(mjcf, "src/mj_fork/miss/miss.xml", """<mujoco>
  <asset><model name="t" file="tool/tool.xml"/></asset>
  <worldbody><body name="b"><attach model="t" body="tool" prefix="x_"/></body></worldbody>
</mujoco>
""")
    write(mjcf, "src/mj_fork/miss/tool/tool.xml", """<mujoco model="t">
  <asset><mesh file="tool_gone.obj"/></asset>
  <worldbody><body name="tool"><geom type="mesh" mesh="tool_gone"/></body></worldbody>
</mujoco>
""")
    missing = [(r.source.name, r.role) for r in scan(mjcf, render=False, suffixes=MESH_SUFFIXES)
               .unresolved("mj_fork") if Path(r.raw).name == "tool_gone.obj"]
    assert sorted(missing) == [("tool.xml", "collision"), ("tool.xml", "visual")]
