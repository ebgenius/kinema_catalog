"""``meshkit build --blend``, inside Blender: one robot into its asset ``.blend``.

    blender --background --factory-startup --python blend.py -- --build spec.json
    blender --background --factory-startup --python blend.py -- --check spec.json

``--build`` runs in a profile that holds Kinema and Mesh Polish. It imports the flat
URDF with Kinema, shades each visual again with Mesh Polish, fits Kinema's capsules,
marks the robot as an asset and saves it.

``--check`` runs in a Blender with neither add-on, as whoever opens the file may have:
it opens what ``--build`` saved and says what is wrong with it.

Both read what to do from the spec, and write what they found to its ``result``. An
exception leaves no result, and a status that is not zero.
"""

from __future__ import annotations

import argparse
import importlib
import itertools
import json
import math
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

KINEMA = "bl_ext.user_default.kinema"
MESH_POLISH = "bl_ext.user_default.mesh_polish"
# Kinema's own record on a rig and on its meshes (rig/builder.py).
IS_RIG, LINK, KIND = "kinema_rig", "kinema_link", "kinema_geometry"
SOURCE, SOURCE_RELATIVE = "kinema_source", "kinema_source_relative"
# What Mesh Polish writes on a copy it makes: its own bookkeeping, about a source that
# the .blend does not hold.
POLISH_PREFIX = "mp_"
THUMBNAIL = 256


def rig_and_visuals() -> tuple[bpy.types.Object, list[bpy.types.Object]]:
    rigs = [o for o in bpy.data.objects if o.type == "ARMATURE" and o.get(IS_RIG)]
    if len(rigs) != 1:
        raise RuntimeError(f"meshkit: {len(rigs)} Kinema rigs, not one")
    visuals = [o for o in bpy.data.objects if o.type == "MESH" and o.get(KIND) == "visual"]
    return rigs[0], sorted(visuals, key=lambda o: o.name)


def measure(rig, visuals) -> dict[str, dict]:
    """Each link's triangles, and its bounds in the world at the zero pose, as drawn:
    with the modifiers, and with the bones at rest."""
    posed, rig.data.pose_position = rig.data.pose_position, "REST"
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    links: dict[str, dict] = {}
    for obj in visuals:
        shown = obj.evaluated_get(depsgraph)
        mesh = shown.to_mesh()
        mesh.calc_loop_triangles()
        points = [shown.matrix_world @ v.co for v in mesh.vertices]
        link = links.setdefault(str(obj.get(LINK)), {"objects": 0, "triangles": 0,
                                                     "low": [math.inf] * 3,
                                                     "high": [-math.inf] * 3})
        link["objects"] += 1
        link["triangles"] += len(mesh.loop_triangles)
        for axis in range(3):
            link["low"][axis] = min([link["low"][axis], *(p[axis] for p in points)])
            link["high"][axis] = max([link["high"][axis], *(p[axis] for p in points)])
        shown.to_mesh_clear()
    rig.data.pose_position = posed
    bpy.context.view_layer.update()
    return links


# --------------------------------------------------------------------------
# --build
# --------------------------------------------------------------------------
def enable(module: str) -> None:
    import addon_utils

    # default_set: an add-on reads its preferences, which it has only once it is in them.
    if addon_utils.enable(module, default_set=True) is None:
        raise RuntimeError(f"meshkit: Blender could not enable {module}")


def import_robot(urdf: str) -> None:
    wanted = {"gltf_up_axis": "Z", "import_visuals": True, "import_collisions": False,
              "create_tcp": True, "enforce_limits": True}
    known = set(bpy.ops.kinema.import_urdf.get_rna_type().properties.keys())
    missing = sorted(set(wanted) - known)
    if missing or not hasattr(bpy.types.Object, "kinema_capsules"):
        raise RuntimeError("meshkit: this Kinema is too old: it has no "
                           + (", ".join(missing) or "capsules")
                           + ". The catalog's GLBs need one newer than 0.6.0's release")
    if bpy.ops.kinema.import_urdf(filepath=urdf, **wanted) != {"FINISHED"}:
        raise RuntimeError(f"meshkit: Kinema did not import {urdf}")


def polish(visuals, angles: dict[str, float], default: float) -> list[bpy.types.Object]:
    """Each visual with Mesh Polish's live weighted normals, in its own place.

    Kinema leaves a GLB's vertices split where its normals were (kinema#188), and an
    edge two faces do not share is sharp whatever its angle: so each mesh is welded
    first, as ``convert`` welded it, which moves nothing. ``repair`` stays off: the
    triangles are the ones ``verify`` holds.

    Mesh Polish makes a copy and leaves its source. The copy, which has everything the
    source had, its bone included, takes the source's place and name.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import job          # convert's, beside this file

    job.weld(visuals)
    polished = []
    for obj in visuals:
        name, homes = obj.name, list(obj.users_collection)
        angle = angles.get(str(obj.get(LINK)), default)
        bpy.ops.mesh_polish.polish(objects=json.dumps([name]), shading="weighted",
                                   sharp_angle=math.radians(angle), repair=False)
        (report,) = json.loads(bpy.context.window_manager.mesh_polish_report)["reports"]
        if "error" in report:
            raise RuntimeError(f"meshkit: Mesh Polish on {name}: {report['error']}")
        copy, source_mesh = bpy.data.objects[report["object"]], obj.data
        for collection in list(copy.users_collection):
            collection.objects.unlink(copy)
        for collection in homes:
            collection.objects.link(copy)
        bpy.data.objects.remove(obj)
        bpy.data.meshes.remove(source_mesh)
        copy.name = copy.data.name = name
        for block in (copy, copy.data):
            for key in [k for k in block.keys() if k.startswith(POLISH_PREFIX)]:
                del block[key]
        polished.append(copy)
    return polished


def fit_capsules(rig) -> int:
    """Kinema's capsules on what moves. A tool with no joints has none to fit."""
    api = importlib.import_module(f"{KINEMA}.api")
    if not api.joints(rig):
        return 0
    bpy.ops.object.select_all(action="DESELECT")
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    if bpy.ops.kinema.fit_capsules() != {"FINISHED"}:
        raise RuntimeError("meshkit: Kinema could not fit capsules")
    return len(rig.kinema_capsules)


def thumbnail(collection, links: dict[str, dict], path: Path) -> None:
    """The robot at its zero pose, from the front and its left, on nothing. In a scene
    of its own, gone after. With Cycles on the CPU, which needs no graphics card."""
    towards = Vector((1.0, 0.75, 0.45)).normalized()
    turn = towards.to_track_quat("Z", "Y").to_matrix()
    # What the camera sees: the corners of each link's bounds, in its own axes.
    corners = [turn.transposed() @ Vector((x, y, z)) for link in links.values()
               for x, y, z in itertools.product(*zip(link["low"], link["high"], strict=True))]
    low = Vector(min(c[axis] for c in corners) for axis in range(3))
    high = Vector(max(c[axis] for c in corners) for axis in range(3))
    size = high - low
    width, depth = max(size.x, size.y, 1e-3) * 1.05, max(size.z, 1e-3)

    home = bpy.context.window.scene
    scene = bpy.data.scenes.new("meshkit thumbnail")
    scene.collection.children.link(collection)
    camera = bpy.data.objects.new("meshkit camera", bpy.data.cameras.new("meshkit camera"))
    camera.data.type, camera.data.ortho_scale = "ORTHO", width
    camera.data.clip_start, camera.data.clip_end = depth * 0.1, depth * 3
    eye = (low + high) / 2 + Vector((0.0, 0.0, depth))
    camera.matrix_world = turn.to_4x4() @ Matrix.Translation(eye)
    scene.collection.objects.link(camera)
    lights = []
    for direction, strength in (((0.6, 1.0, 1.4), 3.0), ((1.0, -1.0, 0.3), 1.0)):
        light = bpy.data.objects.new("meshkit light", bpy.data.lights.new("meshkit light", "SUN"))
        light.data.energy, light.data.angle = strength, 0.2
        light.matrix_world = Vector(direction).to_track_quat("Z", "Y").to_matrix().to_4x4()
        scene.collection.objects.link(light)
        lights.append(light)
    world = bpy.data.worlds.new("meshkit world")
    world.color = (0.35, 0.35, 0.35)
    scene.world, scene.camera = world, camera

    render = scene.render
    render.engine = "CYCLES"
    scene.cycles.device, scene.cycles.samples, scene.cycles.use_denoising = "CPU", 128, True
    render.resolution_x = render.resolution_y = THUMBNAIL
    render.resolution_percentage, render.film_transparent = 100, True
    scene.view_settings.view_transform = "Standard"
    render.image_settings.file_format, render.image_settings.color_mode = "PNG", "RGBA"
    render.filepath = str(path)
    bpy.context.window.scene = scene
    try:
        bpy.ops.render.render(write_still=True)
    finally:
        bpy.context.window.scene = home
        scene.collection.children.unlink(collection)
        bpy.data.scenes.remove(scene)
        for obj in (camera, *lights):
            data = obj.data
            bpy.data.objects.remove(obj)
            (bpy.data.cameras if data.id_type == "CAMERA" else bpy.data.lights).remove(data)
        bpy.data.worlds.remove(world)


def mark_asset(collection, spec: dict, picture: Path) -> None:
    collection.asset_mark()
    data = collection.asset_data
    data.description, data.author = spec["description"], spec["author"]
    data.license = spec["licence"]
    for tag in spec["tags"]:
        data.tags.new(tag, skip_if_exists=True)
    with bpy.context.temp_override(id=collection):
        bpy.ops.ed.lib_id_load_custom_preview(filepath=str(picture))


def forget_folders() -> None:
    """Take this machine's folders out of the windows' file browsers, which a .blend
    keeps: Blender's own startup has one, and opens it at the user's documents."""
    for screen in bpy.data.screens:
        for area in screen.areas:
            for space in area.spaces:
                if space.type == "FILE_BROWSER" and space.params:
                    # Written over whole first: what a shorter path leaves of a longer
                    # one stays in the file, after its end.
                    space.params.directory = b"/" * 1000
                    space.params.directory = b"//"


def build(spec: dict) -> dict:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    enable(KINEMA)
    enable(MESH_POLISH)
    import_robot(spec["urdf"])
    rig, visuals = rig_and_visuals()
    before = measure(rig, visuals)
    # Kinema says a mesh it could not load in a warning, and builds the rig without it.
    lost = [f"{link}: {before.get(link, {}).get('objects', 0)} of {count} visuals"
            for link, count in spec["visuals"].items()
            if before.get(link, {}).get("objects", 0) < count]
    if lost:
        raise RuntimeError("meshkit: Kinema did not load every visual: " + "; ".join(lost))

    visuals = polish(visuals, spec["angles"], spec["default_angle"])
    capsules = fit_capsules(rig)
    # Not this machine's: the URDF is beside the .blend, and Kinema looks there first.
    # A rig appended elsewhere is asked for by this name, with Locate Description.
    rig[SOURCE] = Path(spec["urdf"]).name
    rig[SOURCE_RELATIVE] = "//" + Path(spec["urdf"]).name
    rig["catalog_id"], rig["catalog_version"] = spec["id"], spec["version"]

    (collection,) = rig.users_collection
    collection.name = spec["name"]
    for other in list(bpy.data.collections):
        if other is not collection and other not in collection.children_recursive:
            bpy.data.collections.remove(other)
    picture = Path(spec["picture"])
    thumbnail(collection, before, picture)
    mark_asset(collection, spec, picture)
    bpy.ops.outliner.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)
    bpy.ops.file.pack_all()
    forget_folders()
    bpy.ops.wm.save_as_mainfile(filepath=spec["blend"], compress=True, check_existing=False)
    return {"links": before, "capsules": capsules, "joints": len(rig.pose.bones),
            "blender": bpy.app.version_string}


# --------------------------------------------------------------------------
# --check
# --------------------------------------------------------------------------
def check(spec: dict) -> dict:
    import zstandard

    bpy.ops.wm.open_mainfile(filepath=spec["blend"], load_ui=False)
    problems = []
    if any(name.startswith((KINEMA, MESH_POLISH)) for name in sys.modules):
        problems.append("the check itself ran with the add-ons: it proves nothing")
    if bpy.data.libraries:
        problems.append("reads other .blend files: "
                        + ", ".join(sorted(lib.filepath for lib in bpy.data.libraries)))
    loose = sorted(i.name for i in bpy.data.images if i.source == "FILE" and not i.packed_file)
    if loose:
        problems.append(f"images not packed: {', '.join(loose)}")

    assets = [c for c in bpy.data.collections if c.asset_data]
    if [c.name for c in assets] != [spec["name"]]:
        problems.append(f"assets {[c.name for c in assets]}, not {[spec['name']]}")
    for asset in assets:
        if not asset.preview or not any(asset.preview.image_size):
            problems.append(f"asset {asset.name} has no thumbnail")

    rig, visuals = rig_and_visuals()
    if assets and any(o.name not in assets[0].all_objects for o in (rig, *visuals)):
        problems.append("the asset does not hold the whole robot")
    for obj in visuals:
        live = [m for m in obj.modifiers if m.type == "WEIGHTED_NORMAL"
                and m.show_viewport and m.show_render]
        if len(live) != 1:
            problems.append(f"{obj.name} has {len(live)} live Weighted Normal modifiers, not 1")
        if obj.parent != rig or obj.parent_bone not in rig.data.bones:
            problems.append(f"{obj.name} rides on no bone of the rig")

    found = measure(rig, visuals)
    for link in sorted(set(found) | set(spec["links"])):
        was, now = spec["links"].get(link), found.get(link)
        if was is None or now is None:
            problems.append(f"link {link} is {'new' if was is None else 'gone'}")
            continue
        if was["triangles"] != now["triangles"]:
            problems.append(f"link {link}: {now['triangles']} triangles, "
                            f"imported with {was['triangles']}")
        off = max(abs(a - b) for a, b in zip(was["low"] + was["high"], now["low"] + now["high"],
                                             strict=True))
        if not off <= 1e-6:             # metres; NaN is not within it either
            problems.append(f"link {link}: moved by {off:.3g} m")

    data = Path(spec["blend"]).read_bytes()
    if data[:4] == b"\x28\xb5\x2f\xfd":
        with zstandard.ZstdDecompressor().stream_reader(data, read_across_frames=True) as stream:
            data = stream.read()
    if not data.startswith(b"BLENDER"):
        problems.append("could not be read for this machine's paths")
    lowered = data.lower()
    for path in spec["private"]:
        # Without its start, which a shorter path written over it takes: "//" and its end.
        kept = path[4:] if len(path) >= 10 else path
        if any(kept.replace("\\", "/").replace("/", slash).lower().encode("utf-8") in lowered
               for slash in "/\\"):
            problems.append(f"holds a path of this machine, under {path}")
    return {"problems": problems}


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(prog="meshkit-blender-blend")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--build", type=Path)
    mode.add_argument("--check", type=Path)
    args = parser.parse_args(argv)
    spec = json.loads((args.build or args.check).read_text(encoding="utf-8"))
    result = build(spec) if args.build else check(spec)
    Path(spec["result"]).write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__":
    main()
