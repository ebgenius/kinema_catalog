"""meshkit's Blender-side job. Runs inside a headless Blender, never outside it.

    blender --background --factory-startup --python job.py -- \\
        --importer kinema_io/dae.py --site <meshkit site-packages> \\
        (--probe | --jobs jobs.json) --results results.json

For every job it:

1. starts from an empty scene,
2. imports the .dae with kinema's own COLLADA importer, or an .stl or .obj
   with Blender's own, raw; then welds it, replaces its normals by smoothing
   at the job's angle (a .dae keeps its own if the job says so), and gives a
   bare STL the neutral material --
3. measures the imported geometry in world space,
4. exports those objects to a glTF binary at the job's *staging* path,
5. starts from an empty scene again and re-imports that GLB with Blender's glTF
   importer -- the path kinema takes when it meets a .glb -- undoing the
   importer's Y-up turn, as kinema's glTF Up Axis "Z" does (``import_glb``),
6. measures again.

The GLB is written Z-up: the link frame's own coordinates, as an STL holds
them, which is how RViz up to Kilted and Gazebo on every release read a GLB.

It only reports. Deciding whether the two measurements agree, and whether the
GLB may leave staging, is meshkit's job, outside Blender, where the comparison
is plain Python and can be unit-tested.

Results are rewritten after every job, so a crash half-way through a batch
still leaves an account of everything finished before it.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
import traceback
import types
from pathlib import Path

import bpy
import numpy as np
from mathutils import Matrix


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(prog="meshkit-blender-job")
    parser.add_argument("--importer", required=True, type=Path)
    parser.add_argument("--site", required=True, type=Path,
                        help="meshkit's site-packages, for a pinned pycollada")
    parser.add_argument("--results", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--jobs", type=Path)
    mode.add_argument("--probe", action="store_true")
    return parser.parse_args(argv)


# --------------------------------------------------------------------- loading

def load_pinned_collada(site: Path):
    """Import pycollada from meshkit's environment, whatever else is on sys.path.

    A Blender profile with kinema installed already has a pycollada on sys.path
    (the extension's bundled wheel), and it survives --factory-startup. Which
    one wins would then depend on the machine. Loading the package from
    meshkit's own environment explicitly makes the version the one uv.lock pins.

    Only ``collada`` itself is taken from there. Its dependencies resolve
    normally, and meshkit's site-packages is *appended*, so Blender's own numpy
    keeps precedence over the copy in meshkit's environment.
    """
    package_dir = site / "collada"
    spec = importlib.util.spec_from_file_location(
        "collada", package_dir / "__init__.py",
        submodule_search_locations=[str(package_dir)],
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"no pycollada in {site}")
    if str(site) not in sys.path:
        sys.path.append(str(site))
    module = importlib.util.module_from_spec(spec)
    sys.modules["collada"] = module
    spec.loader.exec_module(module)
    return module


def load_importer(path: Path):
    """Load kinema's dae.py by path, without importing the kinema package.

    It imports ``resolve.py`` beside it (``from .resolve import ...``), so its
    folder is registered as a package of its own first, whose modules the
    import system then finds there by name.
    """
    package = "meshkit_kinema_io"
    folder = types.ModuleType(package)
    folder.__path__ = [str(path.parent)]
    sys.modules[package] = folder
    spec = importlib.util.spec_from_file_location(f"{package}.{path.stem}", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load importer from {path}")
    module = importlib.util.module_from_spec(spec)
    # Registered before executing, not after: dae.py defines @dataclass classes
    # under `from __future__ import annotations`, and dataclasses resolves their
    # annotations through sys.modules[cls.__module__]. An unregistered module
    # makes that lookup None and the import dies inside dataclasses.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_polygon():
    """meshkit's ``polygon`` module, by path: the split ``external.plain_stats`` uses."""
    path = Path(__file__).resolve().parent.parent / "polygon.py"
    spec = importlib.util.spec_from_file_location("meshkit_polygon", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- measurement

def reset_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def mesh_objects() -> list[bpy.types.Object]:
    return [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]


def base_colour_images(material, files: bool = False) -> set[str]:
    """The images with pixels feeding ``material``'s Base Color through an Image
    Texture node: how kinema shows a texture diffuse (#45), and how Blender's
    glTF importer reads a ``baseColorTexture`` back. By name, or with ``files``,
    by the file each was loaded from (none for one packed, as from a GLB)."""
    if not material.use_nodes or material.node_tree is None:
        return set()
    links = material.node_tree.links
    # Upstream of Base Color, through any node between: Blender's glTF
    # importer puts a multiply there when the material has a colour factor.
    sockets = [node.inputs["Base Color"] for node in material.node_tree.nodes
               if node.type == "BSDF_PRINCIPLED"]
    found, seen = set(), set()
    while sockets:
        socket = sockets.pop()
        for link in links:
            if link.to_socket != socket or link.from_node.name in seen:
                continue
            node = link.from_node
            seen.add(node.name)
            if node.type == "TEX_IMAGE":
                image = node.image
                if image is not None and image.size[0] > 0 and image.size[1] > 0:
                    if not files:
                        found.add(image.name)
                    elif image.source == "FILE" and image.packed_file is None:
                        found.add(bpy.path.abspath(image.filepath))
            else:
                sockets.extend(node.inputs)
    return found


def world_stats(objects: list[bpy.types.Object], *, every_slot: bool = False) -> dict:
    """Triangle count, surface area, area-weighted centroid and AABB, in world space.

    Measured on the evaluated mesh with each object's world matrix applied, so a
    transform lost anywhere between import and re-import shows up as a moved
    centroid or a shifted box -- which is how the scattered-links failure of a
    naive OBJ conversion would have been caught.

    Textures are counted on the materials that own a face, as the glTF
    exporter writes no other; with ``every_slot``, on every material slot, as
    the .dae binds them -- for the import before the weld, held against the
    file, where a primitive whose faces the importer dropped still has its slot.
    """
    depsgraph = bpy.context.evaluated_depsgraph_get()
    triangles: list[np.ndarray] = []
    materials: set[str] = set()
    textures: set[str] = set()
    textured: set[str] = set()      # materials with an image as base colour
    texture_files: dict[str, list[str]] = {}   # material -> the files it was loaded from
    for obj in objects:
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            mesh.calc_loop_triangles()
            count = len(mesh.vertices)
            coords = np.empty(count * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", coords)
            coords = coords.reshape(-1, 3).astype(np.float64)
            matrix = np.array(obj.matrix_world, dtype=np.float64)
            world = coords @ matrix[:3, :3].T + matrix[:3, 3]
            tri_count = len(mesh.loop_triangles)
            indices = np.empty(tri_count * 3, dtype=np.int32)
            mesh.loop_triangles.foreach_get("vertices", indices)
            if tri_count:
                triangles.append(world[indices.reshape(-1, 3)])
            slots = np.empty(len(mesh.polygons), dtype=np.int32)
            mesh.polygons.foreach_get("material_index", slots)
            # Slots with a face: the glTF exporter writes no other, so a
            # material the weld emptied is not counted as a texture lost.
            shown = set(slots.tolist())
        finally:
            evaluated.to_mesh_clear()
        for number, slot in enumerate(obj.material_slots):
            if slot.material is not None:
                materials.add(slot.material.name)
                if number not in shown and not every_slot:
                    continue
                if (images := base_colour_images(slot.material)):
                    textures.update(images)
                    textured.add(slot.material.name)
                    files = base_colour_images(slot.material, files=True)
                    if files:
                        texture_files[slot.material.name] = sorted(files)

    if not triangles:
        return {"objects": len(objects), "triangles": 0, "area": 0.0,
                "centroid": None, "aabb_min": None, "aabb_max": None,
                "materials": sorted(materials), "textures": len(textures),
                "textured_materials": len(textured), "texture_files": texture_files}

    tris = np.concatenate(triangles)
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    area_each = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    area = float(area_each.sum())
    points = tris.reshape(-1, 3)
    if area > 0:
        centroid = (area_each[:, None] * (a + b + c) / 3.0).sum(axis=0) / area
    else:
        centroid = points.mean(axis=0)
    # The box of the triangles with area: a face the weld collapses has two
    # corners at exactly one point, so exactly none, and may reach past the
    # surface; the weld check holds this box when it removed one.
    surface = tris[area_each > 0].reshape(-1, 3)
    return {
        "objects": len(objects),
        "triangles": int(len(tris)),
        "textures": len(textures),
        "textured_materials": len(textured),
        "texture_files": texture_files,
        "area": area,
        "centroid": [float(v) for v in centroid],
        "aabb_min": [float(v) for v in points.min(axis=0)],
        "aabb_max": [float(v) for v in points.max(axis=0)],
        "surface_aabb_min": [float(v) for v in surface.min(axis=0)] if len(surface) else None,
        "surface_aabb_max": [float(v) for v in surface.max(axis=0)] if len(surface) else None,
        "materials": sorted(materials),
    }


# ------------------------------------------------------------------ gltf i/o

def _supported_kwargs(operator, wanted: dict) -> dict:
    """Keep only the keyword arguments this Blender's operator actually has.

    glTF operator options get renamed between Blender releases; passing an
    unknown one raises. Filtering keeps the job working across 5.x point
    releases, and the dropped names are reported rather than hidden.
    """
    known = set(operator.get_rna_type().properties.keys())
    return {key: value for key, value in wanted.items() if key in known}


EXPORT_OPTIONS = {
    "export_format": "GLB",
    "use_selection": True,
    "export_apply": True,
    # Z-up, not the glTF spec's Y-up: RViz up to Kilted and Gazebo on every
    # release read a GLB's coordinates as they are, as they read an STL's.
    # Only RViz from Lyrical on turns them; kinema reads either (glTF Up Axis).
    "export_yup": False,
    "export_texcoords": True,
    "export_normals": True,
    "export_materials": "EXPORT",
    "export_cameras": False,
    "export_lights": False,
    "export_animations": False,
    "export_extras": False,
}


def export_glb(objects: list[bpy.types.Object], output: Path,
               options: dict | None = None) -> list[str]:
    operator = bpy.ops.export_scene.gltf
    options = EXPORT_OPTIONS if options is None else options
    kwargs = _supported_kwargs(operator, options)
    dropped = sorted(set(options) - set(kwargs))
    bpy.ops.object.select_all(action="DESELECT")
    for obj in objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = objects[0]
    output.parent.mkdir(parents=True, exist_ok=True)
    operator(filepath=str(output), **kwargs)
    return dropped


# Blender's glTF importer always reads a file as Y-up, turning (x, y, z) to
# (x, -z, y): +90 degrees about X. It has no option not to. This turns it
# back, (x, y, z) to (x, z, -y), written out so that no entry is 6e-17.
UNTURN = Matrix(((1, 0, 0, 0), (0, 0, 1, 0), (0, -1, 0, 0), (0, 0, 0, 1)))


def unturn(objects) -> None:
    """Undo the importer's Y-up turn on ``objects``, just imported from a Z-up GLB.

    It turned vertices and node transforms alike, so turning back each object
    with no parent among them puts every point at the file's own coordinates."""
    objects = list(objects)
    for obj in objects:
        if obj.parent not in objects:
            obj.matrix_world = UNTURN @ obj.matrix_world
    bpy.context.view_layer.update()


def import_glb(path: Path) -> list[bpy.types.Object]:
    """A Z-up GLB, as meshkit writes it, at the coordinates it holds."""
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(path))
    unturn(obj for obj in bpy.data.objects if obj not in before)
    return mesh_objects()


# ------------------------------------------------------------- stl and obj

# The material an STL is given, having none: named so a person or a script can
# find it and put a real one in its place.
NEUTRAL = "meshkit_neutral"

# Weld distance, in metres: zero, so only corners at exactly the same position
# join. A CAD export writes a shared corner once per triangle, bit for bit the
# same. Any distance above zero also joins corners that are merely close:
# KUKA's KR 16 R2010-2 has edges of 0.1 nm near its origin, and a 1 nm weld
# collapsed 13 of its triangles.
WELD = 0.0


def import_plain(source: Path) -> list[bpy.types.Object]:
    """An STL or OBJ imported as its numbers say, in metres, axes untouched.

    ROS reads both formats raw, in the link's frame: no unit, no up axis. So
    the axes are Y forward and Z up -- the identity -- not the OBJ importer's
    Y-up default, which would rotate every mesh. Validation is off: it removes
    faces, and the triangle count is held against the file's own.
    """
    suffix = source.suffix.lower()
    if suffix == ".stl":
        operator, wanted = bpy.ops.wm.stl_import, {
            "global_scale": 1.0, "use_scene_unit": False, "use_facet_normal": False,
            "forward_axis": "Y", "up_axis": "Z", "use_mesh_validate": False}
    elif suffix == ".obj":
        operator, wanted = bpy.ops.wm.obj_import, {
            "global_scale": 1.0, "clamp_size": 0.0, "forward_axis": "Y", "up_axis": "Z",
            "use_split_objects": True, "use_split_groups": False, "validate_meshes": False}
    else:
        raise ValueError(f"not an STL or OBJ file: {source.name}")
    operator(filepath=str(source), **_supported_kwargs(operator, wanted))
    return mesh_objects()


def to_triangles(bm) -> int:
    """Every face as triangles, each set of corners once; returns how many triangles went.

    In file order, so the first face of each set stays, with its material:

    - a face on the same vertices as an earlier face goes whole, in any
      winding or starting corner. Split first, ``f 1 2 3 4`` and ``f 2 3 4 1``
      would take different diagonals and leave four distinct triangles of one
      square;
    - then each face is split by ``polygon.triangulate``, and a triangle on
      the same vertices as an earlier one goes -- a triangle the file also
      writes on its own, before or after the polygon.

    What went is counted in triangles, the ones each face would have made,
    so the count closes the gap between the file's triangles and the GLB's.

    Not ``bmesh.ops.triangulate``: its choice of diagonal for a warped quad is
    its own, and a warped quad's area depends on the diagonal. The import
    check reads the file with the same function, so both hold the same
    triangles. Each new corner takes its old corner's data (UVs, colours), and
    each face the old face's material and flags. After ``remove_doubles`` no
    face repeats a vertex: the weld splits such a face at the repeat.
    """
    import bmesh

    triangulate = load_polygon().triangulate
    bm.verts.index_update()
    seen_faces: set[tuple[int, ...]] = set()
    seen_triangles: set[tuple[int, ...]] = set()
    gone: list = []                    # faces dropped whole
    splits: list = []                  # (polygon, the triangles of it kept)
    dropped = 0
    for face in list(bm.faces):        # in file order: the first of each set stays
        loops = list(face.loops)
        key = tuple(sorted(loop.vert.index for loop in loops))
        if key in seen_faces:
            gone.append(face)
            dropped += len(loops) - 2
            continue
        seen_faces.add(key)
        corners = np.array([loop.vert.co for loop in loops], dtype=np.float64)
        kept = []
        for triangle in triangulate(corners):
            corner_key = tuple(sorted(loops[i].vert.index for i in triangle))
            if corner_key in seen_triangles:
                dropped += 1
            else:
                seen_triangles.add(corner_key)
                kept.append(triangle)
        if len(loops) > 3:
            splits.append((face, kept))
        elif not kept:
            gone.append(face)
    if gone:
        # FACES: an edge only a dropped face used goes with it; the corners
        # are all a kept face's.
        bmesh.ops.delete(bm, geom=gone, context="FACES")
    for face, kept in splits:
        loops = list(face.loops)
        for triangle in kept:
            made = bm.faces.new([loops[i].vert for i in triangle], face)
            # ``faces.new`` keeps the corners in the order given.
            for loop, i in zip(made.loops, triangle):
                loop.copy_from(loops[i])
        bm.faces.remove(face)
    return dropped


def drop_coincident_faces(bm) -> int:
    """Drop each face on the same positions as an earlier one; returns the triangles that went.

    Run before the weld, because the weld settles such pairs itself and not
    by file order: a red ``f 4 5 6`` and then a blue ``f 1 2 3``, vertices
    4-6 copies of 1-3, leave only the blue one (Blender 5.2, probed) -- the
    weld keeps the lower-numbered corners and drops the face it made a twin.
    Keyed by position, any winding or starting corner, which is what makes
    corners one vertex at a weld distance of zero. A face that repeats a
    position is left to the weld, which splits it, and to ``to_triangles``.
    """
    import bmesh

    seen: set[tuple] = set()
    gone = []
    dropped = 0
    for face in bm.faces:            # in file order: the first of each set stays
        key = tuple(sorted(tuple(v.co) for v in face.verts))
        if len(set(key)) < len(key):
            continue
        if key in seen:
            gone.append(face)
            dropped += len(key) - 2
        else:
            seen.add(key)
    if gone:
        bmesh.ops.delete(bm, geom=gone, context="FACES")
    return dropped


def _triangles_in(bm) -> int:
    """The triangles a bmesh's faces make: ``n - 2`` for a face of ``n`` corners."""
    return sum(len(face.verts) - 2 for face in bm.faces)


def weld(objects: list[bpy.types.Object]) -> tuple[int, int, int]:
    """Join vertices at the same position, so faces share edges; drop doubled faces.

    Returns how many vertices were joined, how many triangles dropped as
    doubled, and how many triangles the weld itself removed. That is a
    triangle left with two corners at one point (zero area, so the surface
    is the same), or, in a polygon that comes back to a position it already
    passed, the triangles across that point: ``remove_doubles`` splits the
    polygon there, so ``0 1 2 0'`` becomes one triangle where it was two,
    with no face fewer (probed). Counted in triangles, ``n - 2`` for each
    face of ``n`` corners, so a split counts as what it loses and never
    below zero. kinema's importer makes triangles only, so for a .dae
    it is always a collapse.

    Polygons (an OBJ's quads) are split into triangles here too, before
    anything is smoothed, so the smoothing works on the faces the GLB holds
    (``to_triangles``).

    With no shared edges there is nothing to smooth across. An STL writes
    each corner once per triangle; Blender 5.2's STL importer already shares
    identical ones (on G1 and the KR 16 this joins nothing), so this is the
    guarantee rather than the work, for an importer or an OBJ that does not.
    A triangle left with two corners at one point collapses here, as Blender's
    own validation would remove it.

    Then every face on the same vertices as an earlier one in its object, in
    any winding, is dropped, and so is every triangle that repeats an earlier
    one once polygons are split. Blender is not consistent about these on its own:
    the STL importer drops them, the OBJ importer keeps them, and the weld
    drops one of a pair only if it is the weld that joined their corners --
    and then whichever it likes (``drop_coincident_faces``). Dropped
    always, first in the file kept, the rule is one, and the same one the .dae path applies
    (``external._kept_faces``); ``external.plain_stats`` counts the file
    the same way, per object.
    """
    import bmesh

    joined = dropped = collapsed = 0
    for obj in objects:
        bm = bmesh.new()
        try:
            bm.from_mesh(obj.data)
            # Before the weld, which drops a face it makes a twin of and
            # keeps the twin -- the later face, when the earlier one's
            # corners are the copies.
            dropped += drop_coincident_faces(bm)
            before, triangles = len(bm.verts), _triangles_in(bm)
            bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=WELD)
            joined += before - len(bm.verts)
            # Doubled faces went above, so a triangle the weld removes is one
            # it collapsed or split off -- or, from a face that repeats a
            # position (which the drop above leaves to the weld), the twin
            # its split makes of another such face. All count here. WELD is
            # 0, so the weld joins no corners the drop above did not see.
            collapsed += triangles - _triangles_in(bm)
            # Triangles before smoothing: the GLB holds triangles, and the
            # gate rebuilds the smoothing from those. A warped quad smoothed
            # whole has one normal the two triangles it is exported as do not.
            dropped += to_triangles(bm)
            bm.to_mesh(obj.data)
        finally:
            bm.free()
        obj.data.update()
    return joined, dropped, collapsed


def drop_authored_normals(objects: list[bpy.types.Object]) -> bool:
    """Clear the normals a file brought (an OBJ's ``vn``, a .dae's); True if any had them.

    Both importers keep them as custom normals, which outrank smoothing: the
    mesh would leave exactly as the file shaded it, faceted or not -- and CAD
    exports mostly are: a UR5e link's .dae has about 95% of its corners on
    their own face's normal. Both also mark sharp every edge where they differ.
    Smoothing replaces both (``smooth_by_angle``), so the result depends on
    the geometry and the angle alone -- which is what the gate can check.
    """
    dropped = False
    for obj in objects:
        if obj.data.has_custom_normals:
            with bpy.context.temp_override(object=obj, active_object=obj,
                                           selected_objects=[obj]):
                bpy.ops.mesh.customdata_custom_splitnormals_clear()
            dropped = True
    return dropped


def smooth_by_angle(objects: list[bpy.types.Object], degrees: float) -> None:
    """Smooth where faces meet at under ``degrees``; sharper edges stay sharp.

    Blender's own Shade Smooth by Angle, the rule Kinema's B8 applies on import,
    so a converted mesh and an imported one look alike. The glTF exporter then
    writes the resulting corner normals into the GLB.

    ``keep_sharp_edges=False``: the angle alone decides. An STL has no sharp
    marks to keep; an OBJ's and a .dae's come from the normals just dropped,
    on a faceted export nearly every edge.
    """
    import math

    bpy.ops.object.select_all(action="DESELECT")
    for obj in objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = objects[0]
    bpy.ops.object.shade_smooth_by_angle(angle=math.radians(degrees), keep_sharp_edges=False)


def give_neutral_material(objects: list[bpy.types.Object]) -> bool:
    """The neutral material on every object that has none; True if any had none."""
    bare = [obj for obj in objects if not any(slot.material for slot in obj.material_slots)]
    if not bare:
        return False
    # Always a new one: an OBJ may already carry a material by this name, and
    # it is the file's to keep. Blender then names this one meshkit_neutral.001.
    material = bpy.data.materials.new(NEUTRAL)
    material.use_nodes = True
    principled = material.node_tree.nodes.get("Principled BSDF")
    if principled is not None:
        principled.inputs["Base Color"].default_value = (0.7, 0.7, 0.7, 1.0)
        principled.inputs["Metallic"].default_value = 0.0
        principled.inputs["Roughness"].default_value = 0.5
    for obj in bare:
        obj.data.materials.clear()
        obj.data.materials.append(material)
    return True


# ------------------------------------------------------------------- the job

def join_parts(objects: list[bpy.types.Object]) -> list[bpy.types.Object]:
    """A .dae's objects as one, a material slot each, so the weld can join them.

    kinema's importer makes an object of each triangle set, which is one
    material's part of a surface: a UR5e link's housing comes as up to eight.
    Smoothing does not cross objects, so where one material meets another on
    a curved surface, each side's last row of normals stays flat -- a seam.
    Joined, the weld then shares those vertices, as it shares any two at one
    position in an STL, and the GLB's mesh holds one surface.

    Left apart if they do not share one placement or share a mesh. The
    importer bakes every node's transform into the vertices, so they share
    one, the parts its re-read recovers after a material failed to bind
    included -- except in its last resort, for a file where no instance can
    be read, which places each library geometry by its node's transform: those
    join only where the transforms are one.
    """
    if len(objects) < 2:
        return objects
    placements = {tuple(round(x, 9) for row in obj.matrix_world for x in row) for obj in objects}
    if len(placements) > 1 or len({obj.data.name for obj in objects}) < len(objects):
        return objects
    bpy.ops.object.select_all(action="DESELECT")
    for obj in objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = objects[0]
    bpy.ops.object.join()
    return [bpy.context.view_layer.objects.active]


def smooth(objects: list[bpy.types.Object], degrees: float, result: dict, *,
           join: bool = False) -> list[bpy.types.Object]:
    """Weld, drop the normals the file brought, and smooth by angle: every format alike.

    The steps of the repair by hand in Blender -- Merge by Distance, Reset
    Vectors, Set Sharpness by Angle, Shade Smooth -- the last two in one
    operator (``smooth_by_angle``). The weld is exact, by position: a CAD
    export's faces already share their vertices where they should, and a
    distance would also collapse its micrometre edges. ``join`` first makes
    one object of a .dae's material parts (``join_parts``).

    Returns the objects, joined or not. A mesh several objects share is
    welded once.
    """
    if join:
        before = len(objects)
        objects = join_parts(objects)
        result["joined_parts"] = before if len(objects) < before else 0
    meshes = list({obj.data.name: obj for obj in objects}.values())
    (result["welded_vertices"], result["doubled_faces"],
     result["collapsed_triangles"]) = weld(meshes)
    result["dropped_normals"] = drop_authored_normals(meshes)
    smooth_by_angle(objects, degrees)
    result["smooth_angle"] = degrees
    result["normals"] = "smoothed"
    return objects


def run_one(importer, job: dict) -> dict:
    source = Path(job["source"])
    staged = Path(job["staged"])
    result: dict = {"id": job["id"], "source": str(source), "staged": str(staged)}
    started = time.perf_counter()
    try:
        reset_scene()
        if source.suffix.lower() == ".dae":
            # As RViz and Gazebo read a mesh a description points at: its
            # units and node transforms, but no turn for its <up_axis>.
            imported = importer.import_dae(source, apply_up_axis=False)
            result["importer_warnings"] = list(imported.warnings)
            result["unit_meter"] = imported.unit_meter
            result["up_axis"] = imported.up_axis
            objects = list(imported.objects)
            if not objects:
                raise RuntimeError("the importer produced no geometry")
            result["imported_stats"] = world_stats(objects, every_slot=True)   # what kinema shows
            if job.get("keep_dae_normals"):
                # Shading the file meant: the GLB carries it as imported.
                result["normals"] = "kept"
            else:
                objects = smooth(objects, job["smooth_angle"], result, join=True)
        else:
            objects = import_plain(source)
            if not objects:
                raise RuntimeError("the importer produced no geometry")
            result["imported_stats"] = world_stats(objects, every_slot=True)   # the file, as read
            objects = smooth(objects, job["smooth_angle"], result)
            result["neutral_material"] = give_neutral_material(objects)
        # What the GLB must hold: the welded mesh, which only lost the
        # degenerate and doubled faces (``weld``).
        result["source_stats"] = world_stats(objects)

        result["dropped_export_options"] = export_glb(objects, staged)
        if not staged.is_file():
            raise RuntimeError("the glTF exporter wrote no file")

        reset_scene()
        result["roundtrip_stats"] = world_stats(import_glb(staged))
        result["ok"] = True
    except Exception as exc:  # noqa: BLE001 - one bad file must not stop the batch
        result["ok"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["traceback"] = traceback.format_exc()
    result["seconds"] = round(time.perf_counter() - started, 3)
    return result


def environment(collada) -> dict:
    return {
        "blender": bpy.app.version_string,
        "python": sys.version.split()[0],
        "numpy": np.__version__,
        "collada_version": getattr(collada, "__version__", "unknown"),
        "collada_path": str(Path(collada.__file__).parent),
        "gltf_export": _has_operator("export_scene", "gltf"),
        "gltf_import": _has_operator("import_scene", "gltf"),
    }


def _has_operator(module: str, name: str) -> bool:
    try:
        getattr(getattr(bpy.ops, module), name).get_rna_type()
        return True
    except (AttributeError, KeyError):
        return False


def write(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(path)


def main() -> int:
    args = parse_args()
    collada = load_pinned_collada(args.site)
    payload = {"environment": environment(collada), "results": []}

    if args.probe:
        # The probe only reports the environment. It has no use for the
        # importer, and must not run one that doctor reports as drifted.
        write(args.results, payload)
        return 0

    importer = load_importer(args.importer)
    jobs = json.loads(args.jobs.read_text(encoding="utf-8"))
    for job in jobs:
        payload["results"].append(run_one(importer, job))
        write(args.results, payload)
    write(args.results, payload)
    return 0


if __name__ == "__main__":
    # No sys.exit: background Blender exits on its own once the script returns,
    # and --python-exit-code already turns an uncaught exception into a
    # non-zero status. SystemExit inside a --python script is not something to
    # rely on across Blender releases.
    main()
