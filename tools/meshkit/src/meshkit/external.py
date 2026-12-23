"""Second opinions on every GLB, from loaders that are not Blender.

The gate's round trip compares Blender's export with Blender's own import. That
is the right pairing for kinema, but it is one program checking itself: an
exporter bug mirrored by the importer would cancel out and pass. trimesh reads
glTF independently, so the GLB is also loaded here, outside Blender, and its
triangle count and surface area must agree with the source's.

Neither check can see a fault in the *import*, though: the round trip starts
from what kinema's importer produced, so an importer that loses something hands
the loss to both sides. That is not hypothetical -- kinema's importer averaged
every file's authored normals away (fixed in kinema#126), and the geometry checks all
passed. So the shading is also compared end to end, the raw .dae read by
pycollada against the GLB read by trimesh, with no Blender in between.

A GLB is held to the import in full, its position included: meshkit writes
it Z-up, in the link frame, which is what trimesh reads. A .dae read by
pycollada is compared only by what does not depend on where it sits: it
carries its own units and up axis, so positions would differ by design and
prove nothing. Normals are summarised the same way -- see ``normal_deviation``.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import struct
from pathlib import Path
from urllib.parse import unquote

import numpy as np
import trimesh

from meshkit.polygon import newell, project, triangulate

# Percentiles of the normal-deviation distribution the gate compares.
QUANTILES = (50, 90, 99)


def normal_deviation(triangles: np.ndarray, normals: np.ndarray,
                     quantiles: tuple[int, ...] = QUANTILES) -> list[float]:
    """Percentiles of the angle, in degrees, between each corner normal and its face.

    ``triangles`` and ``normals`` are (n, 3, 3): three corners per triangle. The
    angle between a corner's normal and its own triangle's geometric normal does
    not change under rotation, uniform scale or a change of up axis, so a .dae
    and its GLB can be compared without agreeing on a frame, and without
    matching vertices up. Averaging normals across hard edges moves it a lot: a
    flat-shaded link goes from ~0 degrees everywhere to tens of degrees.

    Degenerate triangles have no face normal and are left out.
    """
    edge = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    length = np.linalg.norm(edge, axis=1)
    keep = length > 1e-12
    if not keep.any():
        return [0.0] * len(quantiles)
    face = edge[keep] / length[keep, None]
    corner = normals[keep]
    corner_length = np.linalg.norm(corner, axis=2)
    corner = corner / np.where(corner_length > 0, corner_length, 1.0)[..., None]
    cosine = np.clip((corner * face[:, None, :]).sum(axis=2), -1.0, 1.0)
    angles = np.degrees(np.arccos(cosine)).ravel()
    return [float(v) for v in np.percentile(angles, quantiles)]


def plain_loader(path: Path) -> str:
    """What ``plain_stats`` reads this file with: an OBJ by meshkit's own reader, an STL by trimesh."""
    if path.suffix.lower() == ".obj":
        return "meshkit OBJ reader"
    return f"trimesh {trimesh.__version__}"


def plain_stats(path: Path) -> dict:
    """An STL or OBJ as written, read without Blender: the mesh a weld leaves of it.

    The same quantities as Blender's ``world_stats`` -- triangle count, area,
    area-weighted centroid and bounds -- so the import can be checked against
    the file with no Blender in between. Both formats are read raw, in the
    link's frame, as ROS reads them, so positions compare directly.

    The count is of the triangles the job keeps (``job.weld``): in each object,
    corners at the same position are joined, a face left with a repeated
    corner is split there, and a polygon or triangle on the same corners as an
    earlier one is dropped (``_kept_triangles``). Per object, because Blender
    welds each object on its own: two OBJ objects may each keep a face where
    they touch. An STL is one object, read by trimesh; an OBJ's objects are
    read by ``_obj_objects``. ``file_triangles`` is the count before any of
    that: each polygon as the triangles it splits into.
    """
    objects: list[tuple[np.ndarray, list[list[int]] | np.ndarray]]
    if path.suffix.lower() == ".obj":
        objects = _obj_objects(path)
        loader = plain_loader(path)
    else:
        scene = trimesh.load(str(path), force="scene", process=False)
        pieces: list[np.ndarray] = []
        for node_name in scene.graph.nodes_geometry:
            transform, geometry_name = scene.graph[node_name]
            geometry = scene.geometry[geometry_name]
            faces = getattr(geometry, "faces", None)
            if faces is None or len(faces) == 0:
                continue
            vertices = np.asarray(geometry.vertices, dtype=np.float64)
            vertices = vertices @ transform[:3, :3].T + transform[:3, 3]
            pieces.append(vertices[faces])
        if pieces:
            corners = np.concatenate(pieces).reshape(-1, 3)
            objects = [(corners, np.arange(len(corners)).reshape(-1, 3))]
        else:
            objects = []
        loader = plain_loader(path)
    file_triangles = sum(len(polygons) if isinstance(polygons, np.ndarray)
                         else sum(len(p) - 2 for p in polygons) for _, polygons in objects)
    kept = [_kept_triangles(points, polygons) for points, polygons in objects]
    if not objects or not sum(len(k) for k in kept):
        return {"triangles": 0, "file_triangles": int(file_triangles), "area": 0.0,
                "centroid": None, "aabb_min": None, "aabb_max": None, "loader": loader}
    tri = np.concatenate(kept)
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    each = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    area = float(each.sum())
    points = tri.reshape(-1, 3)
    centroid = ((each[:, None] * (a + b + c) / 3.0).sum(axis=0) / area if area > 0
                else points.mean(axis=0))
    return {
        "triangles": int(len(tri)),
        "file_triangles": int(file_triangles),
        "area": area,
        "centroid": [float(v) for v in centroid],
        "aabb_min": [float(v) for v in points.min(axis=0)],
        "aabb_max": [float(v) for v in points.max(axis=0)],
        "loader": loader,
    }


def _kept_triangles(points: np.ndarray, polygons: list[list[int]] | np.ndarray) -> np.ndarray:
    """(n, 3, 3): the triangles ``job.weld`` leaves of one object's polygons.

    ``polygons`` index ``points``, in file order; an (n, 3) array is all
    triangles. In the job's order:

    1. corners at the same position are joined, and a polygon that then
       repeats a corner is split there into loops (``_simple_loops``), as
       ``remove_doubles`` splits it; a loop of under three corners goes;
    2. a polygon on the same corners as an earlier one goes whole;
    3. the rest are split by ``polygon.triangulate``, and a triangle on the
       same corners as an earlier one goes.

    Triangles alone make steps 2 and 3 one (``_kept_faces``), done at once.
    """
    unique, welded = np.unique(points, axis=0, return_inverse=True)
    welded = welded.ravel()
    if isinstance(polygons, np.ndarray):
        index = welded[polygons]
        return unique[index[_kept_faces(index)]]
    seen_polygons: set[tuple[int, ...]] = set()
    seen_triangles: set[tuple[int, ...]] = set()
    kept: list[tuple[int, int, int]] = []
    for polygon in polygons:
        for loop in _simple_loops([int(welded[i]) for i in polygon]):
            key = tuple(sorted(loop))
            if key in seen_polygons:
                continue
            seen_polygons.add(key)
            for a, b, c in triangulate(unique[loop]):
                triangle = (loop[a], loop[b], loop[c])
                corner_key = tuple(sorted(triangle))
                if corner_key not in seen_triangles:
                    seen_triangles.add(corner_key)
                    kept.append(triangle)
    return unique[np.asarray(kept, dtype=np.int64).reshape(-1, 3)]


def _simple_loops(corners: list[int]) -> list[list[int]]:
    """A polygon's corners split at each repeated one, as Blender's weld splits it.

    ``remove_doubles`` with corners 0 1 2 0' 3 4, 0' welded onto 0, leaves two
    faces, 0 1 2 and 0 3 4; with 0 1 1' 2 it leaves 0 1 2; a loop of under
    three corners is no face and goes.
    """
    loops: list[list[int]] = []
    open_loop: list[int] = []
    for corner in corners:
        if corner in open_loop:
            start = open_loop.index(corner)
            if len(open_loop) - start >= 3:
                loops.append(open_loop[start:])
            del open_loop[start + 1:]
        else:
            open_loop.append(corner)
    if len(open_loop) >= 3:
        loops.append(open_loop)
    return loops


def _along_a_line(loop: np.ndarray) -> bool:
    """True if a loop's corners enclose no area: its Newell normal is zero, to rounding."""
    size = float(np.ptp(loop, axis=0).max())
    return float(np.linalg.norm(newell(loop))) <= 1e-12 * size * size


def _loops_conflict(points: np.ndarray, loops: list[list[int]]) -> str | None:
    """Why one face's loops are not the faces Blender's importer makes of them, or None.

    Blender repairs a face that names a vertex twice by triangulating its
    edges together, so its loops come out filled each -- as ``_simple_loops``
    has them -- only when they are apart: two that share one corner and
    meet nowhere else (probed). Anything else, refused here, Blender gives
    otherwise: a loop inside another is a hole, crossing loops whose turns
    cancel give nothing, a loop written twice gives nothing, a corner on
    another loop's edge splits that edge.

    Judged in the plane of the whole face, from the loops' own normals each
    turned to agree, since a face's Newell normal is zero when its loops turn
    opposite ways with equal areas and would leave no plane to judge in.
    None of the loops lies along a line (``_obj_objects`` has seen to it), so
    their normals, turned to agree with the largest, cannot sum to zero.
    """
    if len(loops) < 2:
        return None
    normals = [newell(points[loop]) for loop in loops]
    largest = max(normals, key=lambda n: float(n @ n))
    normal = sum((n if n @ largest >= 0 else -n) for n in normals)
    every = sorted({i for loop in loops for i in loop})
    flat = dict(zip(every, project(points[every], normal)))

    def turn(o, a, b) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    def on(c, a, b) -> bool:
        return turn(a, b, c) == 0 and min(a[0], b[0]) <= c[0] <= max(a[0], b[0])             and min(a[1], b[1]) <= c[1] <= max(a[1], b[1])

    def inside(c, ring) -> bool:
        crossings = False
        for a, b in ring:
            if (a[1] > c[1]) != (b[1] > c[1]) and                     c[0] < a[0] + (c[1] - a[1]) * (b[0] - a[0]) / (b[1] - a[1]):
                crossings = not crossings
        return crossings

    def edges(loop):
        return [(flat[i], flat[j]) for i, j in zip(loop, loop[1:] + loop[:1])]

    for k, first in enumerate(loops):
        for second in loops[k + 1:]:
            if len(set(first) & set(second)) > 1:
                return "two of its loops share more than one corner"
            for own, other in ((first, second), (second, first)):
                ring = edges(other)
                for i in own:
                    if i in other:
                        continue
                    if any(on(flat[i], a, b) for a, b in ring) or inside(flat[i], ring):
                        return "a corner of one loop lies inside or on another"
            for p, q in edges(first):
                for r, t in edges(second):
                    if turn(p, q, r) * turn(p, q, t) < 0 and turn(r, t, p) * turn(r, t, q) < 0:
                        return "the edges of two of its loops cross"
    return None


def _obj_objects(path: Path) -> list[tuple[np.ndarray, list[list[int]]]]:
    """An OBJ's objects as Blender's importer groups them: its vertices, and each one's polygons.

    trimesh regroups an OBJ's faces by material and does not keep its objects
    apart, so the file is read here: ``v`` and ``f`` lines, negative indices
    counted back from the latest vertex, and a new object at each ``o``, as
    the job imports with ``use_split_objects`` (``g`` does not split, since
    ``use_split_groups`` is off). A ``#`` starts a comment anywhere on a line.
    The polygons are left whole, indexing the file's vertices: they are split
    by ``polygon.triangulate`` (``_kept_triangles``), the function the job
    splits them with, so a concave one keeps its area and a warped one
    becomes the same triangles on both sides.
    """
    # A trailing backslash continues the line, as in Blender's reader.
    text = path.read_text(encoding="utf-8", errors="replace").replace("\\\n", " ")
    vertices: list[list[float]] = []
    read: list[list[tuple[int, list[int]]]] = [[]]      # (face number, corners)
    faces = 0
    for line in text.splitlines():
        parts = line.split("#", 1)[0].split()
        if not parts:
            continue
        if parts[0] == "v":
            vertices.append([float(x) for x in parts[1:4]])
        elif parts[0] == "o":
            if read[-1]:
                read.append([])
        elif parts[0] == "f":
            faces += 1
            corners = []
            for token in parts[1:]:
                number = int(token.split("/")[0])
                if number == 0:
                    raise ValueError(f"face {faces} has vertex index 0; OBJ counts from 1")
                if number < -len(vertices):
                    raise ValueError(f"face {faces} names vertex {number}; "
                                     f"only {len(vertices)} come before it")
                corners.append(number - 1 if number > 0 else len(vertices) + number)
            if len(corners) >= 3:
                read[-1].append((faces, corners))
    points = np.asarray(vertices, dtype=np.float64).reshape(-1, 3)
    objects: list[list[list[int]]] = []
    for faces_read in read:
        polygons = []
        for number, corners in faces_read:
            for i in corners:
                if not 0 <= i < len(points):
                    raise ValueError(f"face {number} names vertex {i + 1}; "
                                     f"the file has {len(points)}")
            if len(set(corners)) == len(corners):
                polygons.append(corners)
                continue
            # A face that names a vertex twice. Blender's importer repairs it
            # by a constrained Delaunay triangulation of its own edges, holes
            # and crossings included. Loops that only touch come out filled
            # each, as ``_simple_loops`` has them (probed); anything else is
            # Blender's own triangulation, which is not reproduced here.
            loops = _simple_loops(corners)
            flat = [_along_a_line(points[loop]) for loop in loops]
            if all(flat):
                continue        # none left, or all flat: Blender drops it (probed)
            if any(flat):
                raise ValueError(
                    f"face {number} names a vertex twice, and one of its loops lies "
                    f"along a line: Blender rebuilds such a face by its own "
                    f"triangulation, which this reader does not reproduce")
            conflict = _loops_conflict(points, loops)
            if conflict:
                raise ValueError(
                    f"face {number} names a vertex twice, and {conflict}: Blender "
                    f"rebuilds such a face by its own triangulation, which this "
                    f"reader does not reproduce")
            polygons += loops
        objects.append(polygons)
    result = []
    for polygons in objects:
        if not polygons:
            continue
        # Each object's own vertices, so welding one is not the whole file's work.
        used = sorted({i for polygon in polygons for i in polygon})
        local = {i: k for k, i in enumerate(used)}
        result.append((points[used], [[local[i] for i in polygon] for polygon in polygons]))
    return result


# glTF primitive modes that draw triangles: TRIANGLES, TRIANGLE_STRIP, TRIANGLE_FAN.
TRIANGLE_MODES = (4, 5, 6)


def primitives_without_normals(path: Path) -> tuple[int, int]:
    """(triangle primitives without a NORMAL attribute, triangle primitives) in a GLB.

    Read from the file's own JSON, since trimesh cannot tell: for a primitive
    with no NORMAL its ``vertex_normals`` are made up, angle-weighted, and on
    a smooth surface they can match what smoothing should have made -- so
    both normal checks would pass a GLB that a viewer shades flat.
    """
    # The header and the JSON chunk only: the binary chunk after them can be
    # most of a large file, and nothing here needs it.
    with path.open("rb") as handle:
        header = handle.read(20)
        if len(header) < 20:
            raise ValueError(f"{path.name} is too short to be a binary glTF")
        magic, _version, _length = struct.unpack_from("<4sII", header, 0)
        chunk_length, chunk_type = struct.unpack_from("<I4s", header, 12)
        if magic != b"glTF" or chunk_type != b"JSON":
            raise ValueError(f"{path.name} is not a binary glTF with its JSON first")
        document = json.loads(handle.read(chunk_length))
    primitives = [primitive for mesh in document.get("meshes", [])
                  for primitive in mesh.get("primitives", [])
                  if primitive.get("mode", 4) in TRIANGLE_MODES]
    missing = sum("NORMAL" not in primitive.get("attributes", {}) for primitive in primitives)
    return missing, len(primitives)


def glb_stats(path: Path) -> dict:
    """Triangle count, surface area and normal deviation of a GLB, transforms applied."""
    # process=False: no vertex merging or cleanup, so the numbers describe the
    # file as written rather than a repaired copy of it.
    scene = trimesh.load(str(path), force="scene", process=False)
    triangles: list[np.ndarray] = []
    normals: list[np.ndarray] = []
    for node_name in scene.graph.nodes_geometry:
        transform, geometry_name = scene.graph[node_name]
        geometry = scene.geometry[geometry_name]
        faces = getattr(geometry, "faces", None)
        if faces is None or len(faces) == 0:
            continue
        linear = transform[:3, :3]
        vertices = geometry.vertices @ linear.T + transform[:3, 3]
        # Normals transform by the inverse transpose; row vectors, so no .T.
        vertex_normals = np.asarray(geometry.vertex_normals) @ np.linalg.inv(linear)
        triangles.append(vertices[faces])
        normals.append(vertex_normals[faces])
    if not triangles:
        return {"triangles": 0, "area": 0.0, "normal_deviation": None,
                "loader": f"trimesh {trimesh.__version__}"}
    tri = np.concatenate(triangles)
    area = float(0.5 * np.linalg.norm(
        np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum())
    corner_normals = np.concatenate(normals)
    missing, primitives = primitives_without_normals(path)
    return {
        "triangles": int(len(tri)),
        "primitives": primitives,
        "primitives_without_normals": missing,
        "area": area,
        "normal_deviation": normal_deviation(tri, corner_normals),
        "normal_deviation_max": normal_deviation(tri, corner_normals, (100,))[0],
        "loader": f"trimesh {trimesh.__version__}",
    }


def glb_geometry(path: Path) -> dict:
    """A GLB's triangles as a fingerprint that colouring leaves as it is.

    Triangle count, area, centroid and bounds, in the GLB's own frame, and
    ``digest``: a sha256 of its triangles as a set. Each triangle is its three
    corners in world space -- the file's float32 positions through its node
    transforms, in float64 and not rounded back, so no change is lost to
    rounding however far from the origin -- turned (not reordered, so the
    winding stays) to start at its smallest corner, and the triangles are sorted. So
    the digest does not change when Blender splits a mesh into one primitive
    per material, re-orders the faces or re-splits the vertices -- what a
    colouring pass does -- and does change when any corner moves by any
    amount, a face is added, dropped or flipped. Measured on a UR5e, a KUKA
    and a G1 link, repainted in Blender 5.2 and exported again: the same digest.
    """
    scene = trimesh.load(str(path), force="scene", process=False)
    parts: list[np.ndarray] = []
    for node_name in scene.graph.nodes_geometry:
        transform, geometry_name = scene.graph[node_name]
        geometry = scene.geometry[geometry_name]
        faces = getattr(geometry, "faces", None)
        if faces is None or len(faces) == 0:
            continue
        parts.append(_world(np.asarray(geometry.vertices, dtype=np.float64), transform)[faces])
    if not parts:
        return {"triangles": 0, "area": 0.0, "centroid": None, "aabb_min": None,
                "aabb_max": None, "digest": hashlib.sha256(b"").hexdigest()}
    tri = np.concatenate(parts)
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    area_each = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    area = float(area_each.sum())
    points = tri.reshape(-1, 3)
    centroid = ((area_each[:, None] * (a + b + c) / 3.0).sum(axis=0) / area
                if area > 0 else points.mean(axis=0))
    return {
        "triangles": int(len(tri)),
        "area": area,
        "centroid": [float(v) for v in centroid],
        "aabb_min": [float(v) for v in points.min(axis=0)],
        "aabb_max": [float(v) for v in points.max(axis=0)],
        "digest": _triangle_set_digest(tri),
    }


def _world(vertices: np.ndarray, transform: np.ndarray) -> np.ndarray:
    """``vertices`` (n, 3) through ``transform`` (4, 4), one element at a time.

    Not a matrix product: how a BLAS splits one may depend on the array's
    length and alignment, and a re-ordered file must give the same bits. With
    the identity, each position comes back exactly as stored.
    """
    x, y, z = vertices[:, 0], vertices[:, 1], vertices[:, 2]
    return np.stack([((x * m[0] + y * m[1]) + z * m[2]) + m[3] for m in transform[:3]],
                    axis=1)


def _triangle_set_digest(tri: np.ndarray) -> str:
    """sha256 of triangles (n, 3, 3), float32 or float64, as a set: see ``glb_geometry``."""
    # -0.0 and 0.0 are one position; Blender may write either.
    words = np.uint32 if tri.dtype == np.float32 else np.uint64
    bits = np.where(tri == 0, tri.dtype.type(0), tri).view(words)
    # Each corner's rank among all corners, in the order of its three words.
    _, rank = np.unique(bits.reshape(-1, 3), axis=0, return_inverse=True)
    rank = rank.reshape(-1, 3)
    # The turn of each triangle that reads smallest; a triangle with two
    # corners alike has two turns starting alike, so all three words decide.
    turns = np.stack([np.roll(rank, -k, axis=1) for k in range(3)], axis=1)  # (n, 3 turns, 3)
    best = np.zeros(len(rank), dtype=np.intp)
    for k in (1, 2):
        a, b = turns[np.arange(len(rank)), k], turns[np.arange(len(rank)), best]
        smaller = ((a[:, 0] < b[:, 0])
                   | ((a[:, 0] == b[:, 0]) & ((a[:, 1] < b[:, 1])
                                              | ((a[:, 1] == b[:, 1]) & (a[:, 2] < b[:, 2])))))
        best = np.where(smaller, k, best)
    order = (best[:, None] + np.arange(3)) % 3
    turned = np.take_along_axis(bits, order[:, :, None], axis=1).reshape(-1, 9)
    turned = turned[np.lexsort(turned.T[::-1])]
    little = "<u4" if words is np.uint32 else "<u8"
    return hashlib.sha256(np.ascontiguousarray(turned, dtype=little).tobytes()).hexdigest()


# Degrees. A face whose normal float32 arithmetic can leave this uncertain
# (``_fan_error``) says nothing reliable about the normals next to it.
UNCERTAIN_FACE = 5.0
# Degrees either side of the smoothing angle: an edge this close to it could
# go either way, so both are allowed. Each edge's band is wider by how far
# float32 rounding can turn its two faces' normals (``_fan_error``).
ANGLE_BAND = 0.01
# float32 epsilons: how far off the dot product can be when Blender takes a
# corner's angle as its arccos, which leaves the angle -- the weight of the
# corner's face in its fan -- uncertain by this many epsilons over its sine
# (``_fan_error``).
WEIGHT_ULPS = 4
# Degrees. A corner whose fan depends on such edges is checked against all of
# them smooth and all of them sharp; it counts as matching one within this.
# One that matches neither may be a mix of the two, which is not rebuilt, so
# it is left unchecked rather than failed.
BAND_MATCH = 1.0
# Square metres. Blender's Weighted Normal modifier drops a fan whose area-weighted
# normals sum to less than this, and the corner keeps the normal weighted by angle.
# Not documented: measured on 24 ABB links, where every corner changes rule here.
SMALL_FAN = 1e-6


def smoothing_error(path: Path, angle: float, weighting: str = "angle") -> dict:
    """How far each corner normal of a GLB lies from what smoothing at ``angle`` makes.

    Smoothing by angle is a rule that can be reproduced: an edge is sharp
    where its two faces meet at more than ``angle`` (or where it is not shared
    by exactly two consistently wound faces); at each vertex, faces joined by
    edges that are not sharp form a fan; and each corner's normal is the fan's
    face normals, weighted by each face's angle at the vertex -- Blender's rule.
    This rebuilds that from the GLB's own triangles, read by trimesh, and
    measures every corner against it. Normals left flat and normals averaged
    across sharp edges both show, and a cone's tip is no exception: there the
    rule itself points the normal up the axis.

    ``weighting`` "area" is the same rule with each face weighing its area, and
    not its angle at the vertex: Blender's Weighted Normal modifier (Face Area,
    weight 50, Keep Sharp) over edges marked sharp at ``angle``. A large flat
    face then keeps its own normal where thin triangles meet it. As in Blender,
    a fan summing to under ``SMALL_FAN`` is weighted by angle all the same.

    Each glTF mesh is rebuilt whole, its primitives (one per material) joined,
    since Blender smoothed it as one object.

    Corners at a vertex of a face whose float32 normal is uncertain by more
    than ``UNCERTAIN_FACE`` degrees are left out (``unchecked``): Blender's
    sharp-edge choices next to such slivers are rounding noise. So is a corner
    whose fan turns on edges within ``ANGLE_BAND`` of the angle -- more, by
    as far as float32 can turn the edge's two faces -- and which matches
    neither all of them smooth nor all of them sharp; and a corner whose fan's
    normal float32 cannot settle, because its weights -- angles under 7e-4
    rad, which Blender may take as 0 -- are all that small, or are uncertain
    on faces turned far enough from the rest to move the normal more than
    ``BAND_MATCH`` (``WEIGHT_ULPS``). A fan of faces facing one way is checked
    however small its angles, once one is surely above 0. On G1 and the KR 16 that is 2% of corners, most
    of them on the KR 16's sub-micrometre triangles.
    """
    scene = trimesh.load(str(path), force="scene", process=False)
    parents = scene.graph.transforms.parents
    meshes: dict[str, list[tuple[np.ndarray, np.ndarray]]] = {}
    for node_name in scene.graph.nodes_geometry:
        transform, geometry_name = scene.graph[node_name]
        geometry = scene.geometry[geometry_name]
        faces = getattr(geometry, "faces", None)
        if faces is None or len(faces) == 0:
            continue
        # trimesh hangs a glTF mesh's primitives under the mesh's node.
        key = (parents.get(node_name, node_name)
               if geometry.metadata.get("from_gltf_primitive") else node_name)
        linear = transform[:3, :3]
        vertices = np.asarray(geometry.vertices, dtype=np.float64) @ linear.T + transform[:3, 3]
        normals = np.asarray(geometry.vertex_normals, dtype=np.float64) @ np.linalg.inv(linear)
        meshes.setdefault(key, []).append((vertices[faces], normals[faces]))
    errors, unchecked, ambiguous = [], 0, 0
    for parts in meshes.values():
        error, skipped, unsure = _fan_error(np.concatenate([t for t, _ in parts]),
                                            np.concatenate([n for _, n in parts]), angle,
                                            weighting)
        errors.append(error)
        unchecked += skipped
        ambiguous += unsure
    error = np.concatenate(errors) if errors else np.zeros(0)
    return {
        "corners": int(len(error)),
        "unchecked": unchecked,
        "ambiguous_edges": ambiguous,
        "p99_9": float(np.percentile(error, 99.9)) if len(error) else None,
        "max": float(error.max()) if len(error) else None,
    }


def _fan_error(tri: np.ndarray, normals: np.ndarray, angle: float,
               weighting: str = "angle") -> tuple[np.ndarray, int, int]:
    """Per checked corner, degrees from the smoothed normal; corners left out; edges unsure.

    ``tri`` and ``normals`` are (n, 3, 3), one mesh. See ``smoothing_error``.
    """
    count = len(tri)
    _, vertex = np.unique(tri.reshape(-1, 3), axis=0, return_inverse=True)
    vertex = vertex.reshape(count, 3)
    cross = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    length = np.linalg.norm(cross, axis=1)
    valid = length > 0
    face = np.where(valid[:, None], cross / np.where(valid, length, 1.0)[:, None], 0.0)

    # How far float32 rounding can turn each face's normal: the cross product's
    # error, from its edges and from where they lie, over its length.
    sides = np.sort(np.stack([np.linalg.norm(tri[:, (i + 1) % 3] - tri[:, i], axis=1)
                              for i in range(3)], axis=1), axis=1)
    reach = np.abs(tri).max(axis=(1, 2))
    eps = float(np.finfo(np.float32).eps)
    with np.errstate(divide="ignore", invalid="ignore"):
        doubt = np.degrees(eps * sides[:, 2] * (sides[:, 1] + 4 * reach) / length)
    unsure_face = ~valid | (doubt > UNCERTAIN_FACE)

    weight = np.empty((count, 3))
    for i in range(3):
        a, b = tri[:, (i + 1) % 3] - tri[:, i], tri[:, (i + 2) % 3] - tri[:, i]
        weight[:, i] = np.arctan2(np.linalg.norm(np.cross(a, b), axis=1), (a * b).sum(axis=1))
    if weighting not in ("angle", "area"):
        raise ValueError(f"weighting is {weighting!r}, not 'angle' or 'area'")

    # Directed edge e = face * 3 + i runs from corner e to corner next(e).
    start, end = vertex.ravel(), vertex[:, [1, 2, 0]].ravel()
    low, high = np.minimum(start, end), np.maximum(start, end)
    order = np.lexsort((high, low))
    new = np.r_[True, (low[order][1:] != low[order][:-1]) | (high[order][1:] != high[order][:-1])]
    group = np.cumsum(new) - 1
    first = np.flatnonzero(new)
    twin = np.bincount(group)[group[first]] == 2
    e1, e2 = order[first[twin]], order[first[twin] + 1]
    wound = start[e1] == end[e2]                 # the two faces agree on orientation
    e1, e2 = e1[wound], e2[wound]
    f1, f2 = e1 // 3, e2 // 3
    dihedral = np.degrees(np.arccos(np.clip((face[f1] * face[f2]).sum(axis=1), -1.0, 1.0)))
    dihedral = np.where(valid[f1] & valid[f2], dihedral, 180.0)
    # Either way within rounding: the fixed band, and as far as float32 can
    # turn each of the two faces -- on thin triangles a metre from the origin,
    # a FANUC wrist's, a tenth of a degree or more.
    band = ANGLE_BAND + np.nan_to_num(doubt[f1] + doubt[f2], nan=0.0, posinf=0.0)
    unsure_edges = int((np.abs(dihedral - angle) <= band).sum())

    def following(e: np.ndarray) -> np.ndarray:
        return e - e % 3 + (e % 3 + 1) % 3

    corners = count * 3
    pull = (weight[..., None] * face[:, None, :]).reshape(corners, 3)
    stored = normals.reshape(corners, 3)
    stored = stored / np.maximum(np.linalg.norm(stored, axis=1), 1e-300)[:, None]
    def angle_between(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        return np.degrees(np.arccos(np.clip((x * y).sum(axis=1), -1.0, 1.0)))

    # The weights as Blender has them: each corner's angle, which it takes
    # as the arccos of a float32 dot product. That dot is off by up to
    # WEIGHT_ULPS float32 epsilons, and arccos turns that into the angle over
    # its sine: large near 0 and near pi alike, where it is capped by the way
    # to the nearer end, 0 or pi, which the angle may come out as. Under
    # 7e-4 rad, all of it may go (probed: a lone 1e-5 rad corner gets a zero
    # normal, and of two at 2e-4 and 6e-4 rad, only the second counts).
    w = weight.ravel()
    slack = np.minimum(np.minimum(w, np.pi - w),
                       WEIGHT_ULPS * eps / np.maximum(np.sin(w), 1e-300))
    area_pull = np.repeat(cross / 2, 3, axis=0)
    corner_face = np.repeat(face, 3, axis=0)
    unsettled = np.zeros(corners, dtype=bool)
    expected = []
    for smooth in (dihedral < angle - band, dihedral <= angle + band):
        a, b = e1[smooth], e2[smooth]
        # Across a smooth edge, the corners at each end join one fan.
        fan = _components(corners, np.r_[a, following(a)], np.r_[following(b), b])
        total = np.zeros((corners, 3))
        np.add.at(total, fan, pull)
        length = np.linalg.norm(total[fan], axis=1)
        unit = total[fan] / np.maximum(length, 1e-300)[:, None]
        # A fan whose every weight may be 0 has no normal Blender settles;
        # and where the weights' slack, on faces facing away from the fan's
        # normal, can turn it more than BAND_MATCH, the normal is float32's
        # choice. A fan of faces facing one way is settled however small its
        # angles, once one of them is surely above 0.
        sure = np.zeros(corners)
        np.add.at(sure, fan, w - slack)
        sway = np.zeros(corners)
        np.add.at(sway, fan, slack * np.linalg.norm(corner_face - unit, axis=1))
        loose = (sure[fan] <= 0) | (
            np.degrees(sway[fan] / np.maximum(length, 1e-300)) > BAND_MATCH)
        if weighting == "area":
            # An area is as sure as its face, which ``doubtful`` below answers for.
            total = np.zeros((corners, 3))
            np.add.at(total, fan, area_pull)
            length = np.linalg.norm(total[fan], axis=1)
            large = length >= SMALL_FAN
            unit = np.where(large[:, None],
                            total[fan] / np.maximum(length, 1e-300)[:, None], unit)
            loose &= ~large
        unsettled |= loose
        expected.append(unit)
    sharp, smooth = (angle_between(e, stored) for e in expected)
    error = np.minimum(sharp, smooth)
    # Where edges near the angle change a corner's fan, Blender may have taken
    # some each way, and neither pass is that mix.
    mixed = (angle_between(*expected) > ANGLE_BAND) & (error > BAND_MATCH)
    doubtful = np.zeros(int(vertex.max()) + 1, dtype=bool)
    doubtful[vertex[unsure_face].ravel()] = True
    checked = ~doubtful[vertex].ravel() & ~mixed & ~unsettled
    return error[checked], int((~checked).sum()), unsure_edges


def _components(size: int, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Connected components of ``size`` nodes joined by edges u-v: the lowest node of each."""
    label = np.arange(size)
    while True:
        before = label
        label = label.copy()
        np.minimum.at(label, u, label[v])
        np.minimum.at(label, v, label[u])
        label = label[label]
        if np.array_equal(label, before):
            return label


def _triangle_sets(primitives):
    """Polylists converted to triangle sets; one that will not convert, as it is.

    The importer's ``_iter_triangle_sets`` does the same, so a polylist whose
    ``triangleset()`` raises is measured rather than failing the whole file.
    """
    for primitive in primitives:
        converter = getattr(primitive, "triangleset", None)
        if callable(converter):
            try:
                yield converter()
                continue
            except Exception:  # noqa: BLE001 - fall through to the raw primitive
                pass
        yield primitive


def _node_transforms(document) -> dict[int, np.ndarray]:
    """``id()`` of each library geometry -> world matrix of the node instancing it.

    The importer's ``_node_transforms`` in numpy, for the unbound walk below.
    """
    transforms: dict[int, np.ndarray] = {}

    def walk(nodes, parent: np.ndarray) -> None:
        for node in nodes:
            matrix = parent
            raw = getattr(node, "matrix", None)
            if raw is not None:
                try:
                    matrix = parent @ np.asarray(raw, dtype=np.float64).reshape(4, 4)
                except Exception:  # noqa: BLE001
                    matrix = parent
            geometry = getattr(node, "geometry", None)
            if geometry is not None:
                transforms.setdefault(id(geometry), matrix)
            walk(getattr(node, "children", ()) or (), matrix)

    try:
        walk(getattr(document.scene, "nodes", ()) or (), np.identity(4))
    except Exception:  # noqa: BLE001
        pass
    return transforms


def _kept_faces(index: np.ndarray) -> np.ndarray:
    """The importer's ``_kept_faces``: which of these (n, 3) faces a Blender mesh keeps.

    ``mesh.validate()`` removes a face that repeats a vertex, and all but one
    of the faces on the same three vertices, in any order or winding. CAD
    exports carry both. The importer leaves them out before building the mesh,
    keeping the first of each, and with them their normals.
    """
    ordered = np.sort(index, axis=1)
    keep = np.zeros(len(index), dtype=bool)
    keep[np.unique(ordered, axis=0, return_index=True)[1]] = True
    return keep & (ordered[:, 0] != ordered[:, 1]) & (ordered[:, 1] != ordered[:, 2])


def _corners(primitive, matrix: np.ndarray | None = None
             ) -> tuple[np.ndarray, np.ndarray] | None:
    """(n, 3, 3) triangles and corner normals of one triangle set, or None.

    Only the faces the import keeps (``_kept_faces``), so the count and the
    shading are both of the mesh Blender builds. ``matrix`` places them; only
    its linear part can change an angle.
    """
    index = getattr(primitive, "vertex_index", None)
    if index is None or index.ndim != 2 or index.shape[1] != 3 or not len(index):
        return None  # lines, or nothing
    kept = _kept_faces(index)
    tri = primitive.vertex[index[kept]]
    normal = getattr(primitive, "normal", None)
    normal_index = getattr(primitive, "normal_index", None)
    has_normals = normal is not None and normal_index is not None and len(normal)
    nor = normal[normal_index[kept]] if has_normals else None
    if matrix is not None:
        linear = matrix[:3, :3]
        tri = tri @ linear.T
        if nor is not None:
            # Normals transform by the inverse transpose; row vectors, so no .T.
            nor = nor @ np.linalg.inv(linear)
    if nor is None:
        face = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        nor = np.repeat(face[:, None, :], 3, axis=1)
    return tri, nor


def _instance_key(bound) -> tuple:
    """Which geometry, placed where: the importer's ``_instance_key``."""
    return (getattr(bound.original, "id", None),
            tuple(round(float(v), 9) for v in np.asarray(bound.matrix).flat))


def _without_bindings(document) -> io.BytesIO:
    """The importer's ``_without_bindings``: every <bind_material> gone, any prefix.

    From the tree pycollada already parsed, as the importer does, not from the
    file: a zipped COLLADA file is an archive, not XML.
    """
    from collada import xmlutil

    root = copy.deepcopy(document.xmlnode.getroot())
    for parent in list(root.iter()):
        for child in list(parent):
            if isinstance(child.tag, str) and child.tag.rpartition("}")[2] == "bind_material":
                parent.remove(child)
    return io.BytesIO(xmlutil.etree.tostring(root))


def _read_dae(path: Path, source=None):
    """The document, loaded the way the importer's ``_load_collada`` loads it."""
    import collada

    return collada.Collada(str(path) if source is None else source, ignore=[
        collada.common.DaeUnsupportedError,
        collada.common.DaeBrokenRefError,
    ])


def dae_stats(path: Path) -> dict:
    """Triangle count and normal deviation of a .dae as written, read by pycollada.

    Both are of the triangles a Blender import keeps (``_kept_faces``), so the
    count can be held against the import's exactly.

    Reads the file the way kinema's importer does, or the check would reject
    meshes the importer converts fine: the same ``ignore`` list and the bound
    scene geometry first. A material that fails to bind -- a texture whose
    image the file never declares -- drops its instances from that walk, so
    when the read reported errors, the document is read again without bindings
    for the instances it lost (if that re-read fails, the importer keeps its
    first read, and so does this); and as a last resort the library geometry is placed
    by whatever nodes survived, as in the importer's fallbacks.
    Triangle sets without normals are given their face normals -- which is
    what Blender shows for them, since the importer leaves such faces flat.
    """
    import collada

    document = _read_dae(path)
    triangles: list[np.ndarray] = []
    normals: list[np.ndarray] = []

    def add(primitives, matrix: np.ndarray | None = None) -> None:
        for primitive in _triangle_sets(primitives):
            corners = _corners(primitive, matrix)
            if corners is not None:
                triangles.append(corners[0])
                normals.append(corners[1])

    placed = []
    for bound in document.scene.objects("geometry"):
        placed.append(_instance_key(bound))
        add(bound.primitives())
    unbound = None
    if getattr(document, "errors", None):
        try:
            unbound = _read_dae(path, source=_without_bindings(document))
        except Exception:  # noqa: BLE001 - the importer keeps its first read too
            pass
    if unbound is not None:
        for bound in unbound.scene.objects("geometry"):
            key = _instance_key(bound)
            if key in placed:
                placed.remove(key)
            else:
                add(bound.primitives())
    geometries = getattr(document, "geometries", ()) or ()
    if not triangles and geometries:
        transforms = _node_transforms(document)
        for geometry in geometries:
            add(getattr(geometry, "primitives", ()) or (), transforms.get(id(geometry)))

    loader = f"pycollada {getattr(collada, '__version__', 'unknown')}"
    if not triangles:
        return {"triangles": 0, "normal_deviation": None, "loader": loader}
    tri = np.concatenate(triangles)
    # Where it sits, as RViz and Gazebo place it: in metres by <unit meter>,
    # through its nodes, and never turned for its <up_axis>.
    unit = float(getattr(document.assetInfo, "unitmeter", 1.0) or 1.0)
    placed = tri * unit
    a, b, c = placed[:, 0], placed[:, 1], placed[:, 2]
    area_each = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    area = float(area_each.sum())
    points = placed.reshape(-1, 3)
    centroid = ((area_each[:, None] * (a + b + c) / 3.0).sum(axis=0) / area if area > 0
                else points.mean(axis=0))
    return {
        "triangles": int(len(tri)),
        "normal_deviation": normal_deviation(tri, np.concatenate(normals)),
        "area": area,
        "centroid": [float(v) for v in centroid],
        "aabb_min": [float(v) for v in points.min(axis=0)],
        "aabb_max": [float(v) for v in points.max(axis=0)],
        "loader": loader,
    }


def _image_path(reference: str, folder: Path) -> Path:
    """The file an ``<image><init_from>`` names, resolved exactly as kinema's
    importer resolves it (``_image_file``): a ``file:`` URI by its own
    ``file_uri_path`` (UNC and drive authorities kept), anything else relative
    to the .dae's folder unless absolute, percent-escapes undone."""
    if reference.lower().startswith("file:"):
        from meshkit.blender_side.kinema_io.resolve import file_uri_path
        return folder / file_uri_path(reference)
    return folder / unquote(reference)


#: Image files the GLB exporter embeds byte for byte (measured: the 26
#: textured UR20 and ANYmal C meshes). Another format it re-encodes, so only
#: its count can be held, not its bytes.
_EMBEDDED_AS_IS = (".png", ".jpg", ".jpeg")


def dae_textures(path: Path) -> dict:
    """The images the .dae's placed geometry takes its diffuse from (#45).

    ``found``: the files on disk, one per distinct file however the file
    spells it, by the reference first seen; ``digests``: sha256 of those of
    them the exporter embeds as they are (``_EMBEDDED_AS_IS``); ``missing``:
    references to files that are not there, which import grey. Only materials
    on primitives the importer builds count -- bound to geometry in the scene,
    and not ``<lines>`` -- as only those show.
    """
    document = _read_dae(path)
    found: dict[str, str] = {}      # normalised file -> reference
    digests, missing = set(), set()
    bound_geometry = document.scene.objects("geometry") if document.scene is not None else ()
    for bound in bound_geometry:
        for primitive in _triangle_sets(bound.primitives()):
            if "line" in type(primitive).__name__.lower():
                continue
            material = getattr(primitive, "material", None)
            diffuse = getattr(getattr(material, "effect", None), "diffuse", None)
            image = getattr(getattr(getattr(diffuse, "sampler", None), "surface", None),
                            "image", None)
            if not getattr(image, "path", None):
                continue
            file = _image_path(image.path, path.parent)
            if not file.is_file():
                missing.add(image.path)
                continue
            key = os.path.normcase(os.path.realpath(file))
            if key not in found:
                found[key] = image.path
                if file.suffix.lower() in _EMBEDDED_AS_IS:
                    digests.add(hashlib.sha256(file.read_bytes()).hexdigest())
    return {"found": sorted(found.values()), "digests": sorted(digests),
            "missing": sorted(missing)}


def _is_image(data: bytes) -> bool:
    return (data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff")
            or (data.startswith(b"RIFF") and data[8:12] == b"WEBP"))


def glb_base_colour(path: Path) -> dict:
    """What a GLB's materials take their base colour from, counting only images
    embedded in the file with the start of a PNG, JPEG or WebP.

    ``materials``: how many materials have such an image as base colour;
    ``images``: how many distinct images they use; ``digests``: sha256 of each;
    ``by_material``: each such material's name and its image's sha256.
    """
    data = path.read_bytes()
    length = struct.unpack_from("<I", data, 12)[0]
    document = json.loads(data[20:20 + length])
    binary_start = 20 + length + 8
    textures, images = document.get("textures", []), document.get("images", [])
    used: dict[int, str] = {}
    by_material: dict[str, str] = {}
    materials = 0
    for number, material in enumerate(document.get("materials", [])):
        info = material.get("pbrMetallicRoughness", {}).get("baseColorTexture")
        if info is None:
            continue
        texture = textures[info["index"]]
        source = texture.get("source")
        if source is None:   # an extension's image (WebP, KTX2) only
            source = next((e.get("source") for e in texture.get("extensions", {}).values()
                           if isinstance(e, dict) and "source" in e), None)
        if source is None or "bufferView" not in images[source]:
            continue
        view = document["bufferViews"][images[source]["bufferView"]]
        start = binary_start + view.get("byteOffset", 0)
        picture = data[start:start + view.get("byteLength", 0)]
        if not _is_image(picture[:12]):
            continue
        materials += 1
        used[source] = hashlib.sha256(picture).hexdigest()
        by_material[material.get("name", f"#{number}")] = used[source]
    return {"materials": materials, "images": len(used), "digests": sorted(set(used.values())),
            "by_material": by_material}
