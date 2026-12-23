"""build --blend through a real Blender. The checker, against files made wrong on purpose;
and, where KINEMA_ZIP and MESH_POLISH_ZIP name the add-ons, a whole robot."""

import json
import os
import zipfile

import pytest
import trimesh
from test_build import ARM, catalog, write  # noqa: F401 - catalog is a fixture

from meshkit import blend
from meshkit.blend import build_blend, find_addons
from meshkit.blender import run_script

pytestmark = pytest.mark.blender

# A robot as --build leaves it, with neither add-on: then a line that spoils it.
MAKE = """
import bpy, sys
from pathlib import Path
sys.path.insert(0, {side!r})
import blend
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
robot = bpy.data.collections.new("Arm")
scene.collection.children.link(robot)
rig = bpy.data.objects.new("arm", bpy.data.armatures.new("arm"))
robot.objects.link(rig)
bpy.context.view_layer.objects.active = rig
bpy.ops.object.mode_set(mode="EDIT")
bone = rig.data.edit_bones.new("Root")
bone.tail = (0, 0, 0.1)
bpy.ops.object.mode_set(mode="OBJECT")
rig["kinema_rig"] = True
mesh = bpy.data.meshes.new("base")
mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)], [],
                 [(0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3)])
base = bpy.data.objects.new("base", mesh)
robot.objects.link(base)
base.parent, base.parent_type, base.parent_bone = rig, "BONE", "Root"
base["kinema_link"], base["kinema_geometry"] = "base", "visual"
shading = base.modifiers.new("WeightedNormal", "WEIGHTED_NORMAL")
links = blend.measure(rig, [base])
picture = Path({folder!r}) / "p.png"
blend.thumbnail(robot, links, picture)
blend.mark_asset(robot, dict(description="", author="", licence="", tags=["arm"]), picture)
blend.forget_folders()
{spoil}
import json
(Path({folder!r}) / "links.json").write_text(json.dumps(links))
bpy.ops.wm.save_as_mainfile(filepath={blend!r}, compress=True)
"""
SPOILT = {
    "nothing": ("", None),
    "applied": ("base.modifiers.remove(shading)", "0 live Weighted Normal"),
    "hidden": ("shading.show_render = False", "0 live Weighted Normal"),
    "moved": ("base.location.x += 0.001", "link base: moved by 0.001 m"),
    "cut": ("import bmesh\nbm = bmesh.new()\nbm.from_mesh(mesh)\nbm.faces.ensure_lookup_table()\n"
            "bm.faces.remove(bm.faces[0])\nbm.to_mesh(mesh)", "3 triangles, imported with 4"),
    "loose": ("base.parent = None", "rides on no bone"),
    "unmarked": ("robot.asset_clear()", "assets []"),
    "outside": ("scene.collection.objects.link(base)\nrobot.objects.unlink(base)",
                "does not hold the whole robot"),
    "path": ("rig['x'] = r'{private}/arm.urdf'", "holds a path of this machine"),
    # What is left of a path when a shorter one is written over its start.
    "path's end": ("rig['x'] = r'{private}/arm.urdf'[4:]", "holds a path of this machine"),
}


@pytest.mark.parametrize("name", SPOILT)
def test_the_checker_finds_what_is_wrong_and_nothing_else(tmp_path, blender, name):
    spoil, expect = SPOILT[name]
    private = tmp_path / "someone" / "home"
    file = tmp_path / "arm.blend"
    script = write(tmp_path, "make.py", MAKE.format(
        side=str(blend.SCRIPT.parent), folder=str(tmp_path), blend=str(file),
        spoil=spoil.replace("{private}", str(private))))
    env = blend._environment(tmp_path / "profile")
    log = tmp_path / "make.log"
    assert run_script(blender, script, [], log_path=log, env=env) == 0, log.read_text()
    spec = {"id": "arm", "name": "Arm", "blend": str(file), "private": [str(private)],
            "links": json.loads((tmp_path / "links.json").read_text())}
    problems = blend._run(blender, "check", spec, tmp_path, tmp_path / "check.log",
                          env)["problems"]
    if expect is None:
        assert problems == []
    else:
        assert any(expect in p for p in problems), problems


@pytest.mark.skipif(not all(os.environ.get(v) for v in blend.ADDONS.values()),
                    reason="needs KINEMA_ZIP and MESH_POLISH_ZIP")
@pytest.mark.parametrize("moves", [True, False])
def test_a_robot_is_built_rigged_and_shaded(catalog, tmp_path, blender, moves):  # noqa: F811
    box = trimesh.creation.box((0.2, 0.2, 0.4))
    for where in ("visual/base.glb", "visual/tool.glb"):
        box.export(catalog / ARM / "meshes" / where)
    text = (catalog / f"{ARM}/urdf/arm.urdf.xacro").read_text(encoding="utf-8")
    text = text.replace("tool.dae", "tool.glb")
    if moves:
        text = text.replace(
            'name="j" type="fixed">', 'name="j" type="revolute"><axis xyz="0 0 1"/>'
            '<limit lower="-1" upper="1" effort="1" velocity="1"/><origin xyz="0 0 0.5"/>')
    write(catalog, f"{ARM}/urdf/arm.urdf.xacro", text)
    target = build_blend(catalog, "test", tmp_path / "dist", blender=blender,
                         addons=find_addons({}), logs=tmp_path / "logs", progress=lambda _: None)
    with zipfile.ZipFile(target) as archive:
        made = json.loads(archive.read("kinema_catalog_test_blend/build.json"))
    robot = made["robots"]["arm"]
    assert robot["triangles"] == 24 and (robot["capsules"] >= 1) is moves
