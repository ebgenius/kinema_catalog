"""``meshkit edit`` through a real Blender, and step 7's test: a GLB you coloured
survives ``convert --force`` and passes ``verify``. Skipped where no Blender is."""

from pathlib import Path

import pytest
import trimesh

from meshkit import lock as locks
from meshkit.convert import convert, plan, sha256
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


def converted(tmp_path: Path, blender) -> tuple[Path, Path, Path]:
    """A 32-sided cylinder STL in a fork, converted in place: its sides smoothed."""
    root = tmp_path / "catalog"
    stl = root / "src" / "fork" / "meshes" / "visual" / "can.stl"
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
