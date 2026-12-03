"""``meshkit edit``, inside Blender: a GLB into a .blend, and a .blend back to a GLB.

    blender --background --factory-startup --python edit.py -- --glb in.glb --save x.blend
    blender --background --factory-startup --python edit.py -- \\
        --blend x.blend [--run recolour.py] --export out.glb

The export uses the conversion's own glTF options (``job.EXPORT_OPTIONS``), so
an edited GLB has the normals and names the converted one had, and its axes:
Z-up, its triangles exactly where they were. Every mesh object in the scene is
exported: one added there is in the GLB too, and ``meshkit verify`` then says
so.

**Axes, exactly.** Blender's glTF importer turns a file from Y-up, swapping
axes. Turning it back by a rotation would leave it in Blender's float32
transforms, and the export would write corners moved by rounding -- which
``verify``'s digest, rightly, does not pass. So the import is left as Blender
makes it, under an empty (:data:`UPRIGHT`) that turns it upright to colour.
On export the empty goes, every object is as the import left it, and the
export swaps the axes back with **+Y Up** on: the exact inverse of the
import's swap, so every corner is where the file had it.
"""

from __future__ import annotations

import argparse
import importlib.util
import runpy
import sys
from pathlib import Path

import bpy


def load_job():
    """job.py beside this file, for its export options; its main() does not run."""
    path = Path(__file__).resolve().with_name("job.py")
    spec = importlib.util.spec_from_file_location("meshkit_job", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# Positions and normals as the file has them: no vertices merged, no shading
# guessed. A GLB comes back from Blender with the triangles it went in with.
IMPORT_OPTIONS = {"merge_vertices": False, "import_shading": "NORMALS"}

# The empty that holds a GLB's objects upright while it is coloured: named so,
# but found by the scene's pointer to it (KEY), since a mesh in the GLB may
# have the same name, and Blender would then name the empty "meshkit Z-up.001".
UPRIGHT = "meshkit Z-up"
KEY = "meshkit_upright"


def export_options(job) -> dict:
    """The conversion's, with +Y Up on: the inverse of the import's swap, see above."""
    return dict(job.EXPORT_OPTIONS, export_yup=True)


def hold_upright(job, objects) -> None:
    """Parent the import's top objects to :data:`UPRIGHT`, which turns them back."""
    upright = bpy.data.objects.new(UPRIGHT, None)
    bpy.context.scene.collection.objects.link(upright)
    bpy.context.scene[KEY] = upright
    upright.matrix_world = job.UNTURN
    objects = list(objects)
    for obj in objects:
        if obj.parent not in objects:
            obj.parent = upright
            obj.matrix_parent_inverse.identity()      # the object's own transform, as read


def let_go(job, blend: Path) -> None:
    """Remove :data:`UPRIGHT`, leaving its objects as the import made them.

    An object added since, outside it, was placed upright, as you saw it: it
    is turned into the import's frame with them, so the export puts it where
    you put it. (The triangles it adds still fail verify: it is not colour.)"""
    scene = bpy.context.scene
    upright = scene.get(KEY)
    if not isinstance(upright, bpy.types.Object) or upright.type != "EMPTY":
        raise RuntimeError(f"meshkit: {blend.name} has no {UPRIGHT!r} empty, so which way up "
                           f"its meshes are cannot be told; run meshkit edit on the GLB again")
    turn = job.UNTURN.transposed()      # the import's own turn: exact, as UNTURN is
    for obj in scene.objects:
        if obj.parent is None and obj is not upright:
            obj.matrix_world = turn @ obj.matrix_world
    for obj in list(upright.children):
        obj.parent = None           # matrix_basis kept: the import's own, exactly
    del scene[KEY]
    bpy.data.objects.remove(upright)


def every_option(job, operator, wanted: dict, what: str) -> dict:
    """``wanted``, all of it, or the edit stops here.

    convert can let one go, since its gate reads the GLB it made; verify
    does not read materials, so an export that dropped ``export_materials``
    would pass with your colours gone. The ``meshkit:`` line is what
    ``meshkit edit`` reports."""
    kwargs = job._supported_kwargs(operator, wanted)
    missing = sorted(set(wanted) - set(kwargs))
    if missing:
        raise RuntimeError(f"meshkit: this Blender's glTF {what} has no option(s) "
                           f"{', '.join(missing)}: an edit made with it could lose what "
                           f"verify does not check")
    return kwargs


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(prog="meshkit-blender-edit")
    parser.add_argument("--glb", type=Path)
    parser.add_argument("--save", type=Path)
    parser.add_argument("--blend", type=Path)
    parser.add_argument("--run", type=Path)
    parser.add_argument("--export", type=Path)
    args = parser.parse_args(argv)
    opening = [args.glb, args.save]
    exporting = [args.blend, args.export, args.run]
    # One mode, whole: half of the other would be quietly ignored.
    if not ((all(opening) and not any(exporting))
            or (args.blend and args.export and not any(opening))):
        parser.error("either --glb and --save, or --blend and --export (and --run)")
    return args


def main() -> None:
    args = parse_args()
    job = load_job()
    if args.glb:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        # Before any colouring: not after an hour of it.
        every_option(job, bpy.ops.export_scene.gltf, export_options(job), "export")
        operator = bpy.ops.import_scene.gltf
        before = set(bpy.data.objects)
        operator(filepath=str(args.glb), **every_option(job, operator, IMPORT_OPTIONS, "import"))
        hold_upright(job, [obj for obj in bpy.data.objects if obj not in before])
        args.save.parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.wm.save_as_mainfile(filepath=str(args.save))
        return
    bpy.ops.wm.open_mainfile(filepath=str(args.blend))
    every_option(job, bpy.ops.export_scene.gltf, export_options(job), "export")
    if args.run:
        # Upright still: a script sees the mesh as the GLB has it, Z up.
        runpy.run_path(str(args.run), run_name="__main__")
        bpy.ops.wm.save_mainfile()
    let_go(job, args.blend)              # not saved: the .blend keeps it, for another try
    objects = job.mesh_objects()
    if not objects:
        raise RuntimeError(f"{args.blend.name} holds no mesh object")
    for obj in objects:
        obj.hide_set(False)     # use_selection exports what can be selected
    job.export_glb(objects, args.export, export_options(job))   # every option: checked above


if __name__ == "__main__":
    main()
