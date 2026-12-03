"""``meshkit edit``, inside Blender: a GLB into a .blend, and a .blend back to a GLB.

    blender --background --factory-startup --python edit.py -- --glb in.glb --save x.blend
    blender --background --factory-startup --python edit.py -- \\
        --blend x.blend [--run recolour.py] --export out.glb

The export uses the conversion's own glTF options (``job.EXPORT_OPTIONS``), so
an edited GLB has the axes, normals and names the converted one had. Every
mesh object in the scene is exported: one added there is in the GLB too, and
``meshkit verify`` then says so.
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
        every_option(job, bpy.ops.export_scene.gltf, job.EXPORT_OPTIONS, "export")
        operator = bpy.ops.import_scene.gltf
        operator(filepath=str(args.glb), **every_option(job, operator, IMPORT_OPTIONS, "import"))
        args.save.parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.wm.save_as_mainfile(filepath=str(args.save))
        return
    bpy.ops.wm.open_mainfile(filepath=str(args.blend))
    every_option(job, bpy.ops.export_scene.gltf, job.EXPORT_OPTIONS, "export")
    if args.run:
        runpy.run_path(str(args.run), run_name="__main__")
        bpy.ops.wm.save_mainfile()
    objects = job.mesh_objects()
    if not objects:
        raise RuntimeError(f"{args.blend.name} holds no mesh object")
    for obj in objects:
        obj.hide_set(False)     # use_selection exports what can be selected
    job.export_glb(objects, args.export)     # every option there: checked above


if __name__ == "__main__":
    main()
