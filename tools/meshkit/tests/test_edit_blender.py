"""``meshkit edit`` through a real Blender, and step 7's test: a GLB you coloured
survives ``convert --force`` and passes ``verify``. Skipped where no Blender is."""

from pathlib import Path

import pytest
import trimesh

from meshkit import lock as locks
from meshkit.convert import convert, plan, sha256
from meshkit.external import smoothing_error
from meshkit.gate import Tolerance
from meshkit.verify import edit, verify

pytestmark = pytest.mark.blender

PAINT = """
import bpy
paint = bpy.data.materials.new("KUKA orange")
for obj in [o for o in bpy.context.scene.objects if o.type == "MESH"]:
    obj.data.materials.append(paint)
    for polygon in obj.data.polygons:
        if polygon.index % 3 == 0:
            polygon.material_index = len(obj.data.materials) - 1
"""
NUDGE = """
import bpy
obj = [o for o in bpy.context.scene.objects if o.type == "MESH"][0]
obj.data.vertices[0].co.z += 1e-4
"""
FLATTEN = """
import bpy
for obj in [o for o in bpy.context.scene.objects if o.type == "MESH"]:
    obj.data.shade_flat()
"""
# Blender's Weighted Normal modifier as the rule in external.smoothing_error has it.
WEIGHTED = """
import bpy, math
for obj in [o for o in bpy.context.scene.objects if o.type == "MESH"]:
    me = obj.data
    if me.has_custom_normals:
        bpy.context.view_layer.objects.active = obj
        bpy.ops.mesh.customdata_custom_splitnormals_clear()
    me.shade_smooth()
    me.set_sharp_from_angle(angle=math.radians(30))
    modifier = obj.modifiers.new("WeightedNormal", "WEIGHTED_NORMAL")
    modifier.mode, modifier.weight, modifier.keep_sharp = "FACE_AREA", 50, True
"""
# A box placed as you see the mesh, upright: 1 m above it.
ADD = """
import bpy
bpy.ops.mesh.primitive_cube_add(size=0.1, location=(0.0, 0.0, 1.0))
"""


def converted(tmp_path: Path, blender, name: str = "can") -> tuple[Path, Path, Path]:
    """A 32-sided cylinder STL in a fork, converted in place: its sides smoothed."""
    root = tmp_path / "catalog"
    stl = root / "src" / "fork" / "meshes" / "visual" / f"{name}.stl"
    stl.parent.mkdir(parents=True)
    trimesh.creation.cylinder(radius=0.05, height=0.2, sections=32).export(stl)
    report = convert(plan([stl], root, None), blender, report_path=tmp_path / "r.json",
                     progress=lambda _: None)
    (item,) = report["items"]
    assert item["status"] == "converted", item["problems"]
    assert item["lock"] == str(root / "src" / "fork" / locks.LOCK_NAME)
    return root, stl, stl.with_suffix(".glb")


def script(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / f"{name}.py"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_glb_you_coloured_survives_convert_force_and_passes_verify(tmp_path, blender):
    root, stl, glb = converted(tmp_path, blender)
    written = sha256(glb)

    result = edit(glb, blender, workdir=tmp_path / "work",
                  script=script(tmp_path, "paint", PAINT), progress=lambda _: None)
    assert result.status == "verified", result.problems
    coloured = sha256(glb)
    assert coloured != written
    assert locks.find(glb)[1]["materials"] == locks.USER
    names = {g.visual.material.name for g in trimesh.load(glb, force="scene").geometry.values()}
    assert "KUKA orange" in names

    report = convert(plan([stl], root, None), blender, report_path=tmp_path / "r2.json",
                     force=True, progress=lambda _: None)
    assert report["items"][0]["status"] == "kept"
    assert sha256(glb) == coloured

    (checked,) = verify([glb])
    assert checked.status == "unchanged" and checked.materials == locks.USER


@pytest.mark.parametrize("name, text, expect", [
    ("nudge", NUDGE, "geometry: not the triangles"),
    ("flatten", FLATTEN, "shading:"),
])
def test_an_edit_beyond_colour_is_not_put_back(tmp_path, blender, name, text, expect):
    _, _, glb = converted(tmp_path, blender)
    before, lock_before = glb.read_bytes(), (glb.parents[2] / locks.LOCK_NAME).read_bytes()
    work = tmp_path / "work"

    result = edit(glb, blender, workdir=work, script=script(tmp_path, name, text),
                  progress=lambda _: None)
    assert result.status == "failed"
    assert any(expect in p for p in result.problems), result.problems
    assert glb.read_bytes() == before
    assert (glb.parents[2] / locks.LOCK_NAME).read_bytes() == lock_before
    assert (work / "can.blend").is_file(), "the work is kept"


@pytest.mark.parametrize("size, weighted", [(1.0, True), (0.01, False)])
def test_blenders_weighted_normals_are_the_rule_verify_holds_them_to(tmp_path, blender,
                                                                     monkeypatch, size, weighted):
    """At a hundredth of the size every fan is under 1 mm2, and Blender weighs by angle."""
    root = tmp_path / "catalog"
    stl = root / "src" / "fork" / "meshes" / "knob.stl"
    stl.parent.mkdir(parents=True)
    # A 32-sided disc 10 cm across, its rim bevelled at under 30 degrees: wide
    # flats and thin bevels meet smooth. Scaled after: trimesh drops tiny faces.
    turned = trimesh.creation.revolve([[0, 0], [0.04, 0], [0.05, 0.004], [0.05, 0.02], [0, 0.02]],
                                      sections=32)
    turned.apply_scale(size)
    turned.export(stl)
    (item,) = convert(plan([stl], root, None), blender, report_path=tmp_path / "r.json",
                      progress=lambda _: None)["items"]
    assert item["status"] == "converted", item["problems"]
    glb, work = stl.with_suffix(".glb"), tmp_path / "work"
    result = edit(glb, blender, workdir=work, script=script(tmp_path, "weighted", WEIGHTED),
                  progress=lambda _: None)
    # Large, it is not the conversion's shading, and nothing named it; small, it still is.
    assert result.status == ("failed" if weighted else "verified"), result.problems
    if weighted:
        glb.write_bytes((work / "knob.edited.glb").read_bytes())
    (checked,) = verify([glb], weighted_normals=30.0)
    assert checked.status == "verified", checked.problems
    # Only the small one needs the rule's own fallback to angles.
    monkeypatch.setattr("meshkit.external.SMALL_FAN", 0.0)
    limit = Tolerance().normals
    assert (smoothing_error(glb, 30.0, "area")["p99_9"] > limit) == (not weighted)


def test_a_mesh_named_as_the_upright_empty_is_coloured_not_removed(tmp_path, blender):
    # The STL's name is its mesh's, through the GLB: the empty is found by
    # the scene's pointer to it, not by name.
    _, _, glb = converted(tmp_path, blender, name="meshkit Z-up")
    result = edit(glb, blender, workdir=tmp_path / "work",
                  script=script(tmp_path, "paint", PAINT), progress=lambda _: None)
    assert result.status == "verified", result.problems


def test_a_mesh_a_script_adds_is_exported_where_it_was_put(tmp_path, blender):
    _, _, glb = converted(tmp_path, blender)
    work = tmp_path / "work"
    result = edit(glb, blender, workdir=work, script=script(tmp_path, "add", ADD),
                  progress=lambda _: None)
    assert result.status == "failed"            # not colour: verify says so
    scene = trimesh.load(work / "can.edited.glb", force="scene")
    top = scene.dump(concatenate=True).bounds[1]
    assert top[2] == pytest.approx(1.05, abs=1e-6), "upright as placed: Z-up, 1 m above"
