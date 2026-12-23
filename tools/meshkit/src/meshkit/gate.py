"""The verification gate: does the GLB hold the same geometry as the .dae?

A conversion tool that trusts its own exit status ships broken robots. The
experiment that led here converted FER's meshes to OBJ with assimp: the tool
exited 0, RViz logged no mesh errors, and every link rendered in the wrong
place, because OBJ cannot carry the node transform the COLLADA files use.
Nothing complained. Only a measurement would have.

So every GLB is measured against its source before it may replace anything:

* **triangle count** -- exact. A glTF round trip may re-split vertices, but
  never adds or drops faces.
* **surface area** -- relative. Catches scale errors (a lost ``<unit>`` is a
  1000x factor) and missing or duplicated primitives.
* **area-weighted centroid** and **axis-aligned bounds** -- relative to the
  mesh's own bounding-box diagonal. Catch lost node transforms and axis
  rotations, which leave the count and area untouched.

Positions are compared in Blender's Z-up world on both sides: the source as
kinema's importer lays it out, the GLB as Blender's glTF importer does. That is
the pair kinema itself will produce, so "equal here" means "looks the same in
kinema".
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Tolerance:
    # float32 vertex storage in glTF is ~7 significant digits; 1e-5 of the
    # diagonal leaves room for that while still catching a 0.1 mm shift on a
    # 1 m link.
    position: float = 1e-5
    area: float = 1e-4
    # degrees, on each percentile of the normal-deviation distribution
    # (external.normal_deviation). Blender stores custom normals compressed, so
    # a faithful copy drifts by a fraction of a degree; losing them moves the
    # median by tens of degrees.
    normals: float = 2.0


DEFAULT = Tolerance()

# Degrees. Faces meeting at less than this are smoothed across, sharper edges
# stay sharp: the plan's rule (#24), and Kinema's B8.
SMOOTH_ANGLE = 30.0


# At least this share of a smoothed mesh's corners must be checkable
# (external.smoothing_error leaves out those beside float32 slivers).
CHECKED_SHARE = 0.5


def check_smoothed(smoothing: dict | None, angle: float,
                   tolerance: Tolerance = DEFAULT, *, rule: str = "smoothing") -> list[str]:
    """Reasons a smoothed mesh's normals are not what smoothing at ``angle`` makes.

    An STL has no normals to keep, so its GLB's are new on purpose and cannot
    be compared with the file's. They are compared with the rule instead:
    ``external.smoothing_error`` rebuilds what smoothing by angle gives each
    corner, from the GLB's own triangles, and measures the distance. Both
    failures show -- normals averaged across a sharp edge, and smoothing lost
    (flat normals, an exporter that dropped them) -- and a cone's tip, whose
    normal rightly points up the axis, is no exception.

    The bound is on the 99.9th percentile, not every corner: Blender's own
    choices next to near-degenerate triangles are float32 noise. On G1 and the
    KR 16 it is at most 0.33 degrees, so ``tolerance.normals`` leaves a wide
    margin; losing the smoothing puts it at several degrees on a 32-sided
    cylinder, and tens on a coarse one.
    """
    if not smoothing or smoothing.get("p99_9") is None or not smoothing.get("corners"):
        return ["normals: no corner could be checked against smoothing by angle"]
    if not math.isfinite(smoothing["p99_9"]):
        return [f"normals: the smoothing measurement is {smoothing['p99_9']}, not a number "
                "of degrees"]
    problems = []
    share = smoothing["corners"] / (smoothing["corners"] + smoothing.get("unchecked", 0))
    if share < CHECKED_SHARE:
        problems.append(f"normals: only {share:.0%} of corners could be checked "
                        f"(minimum {CHECKED_SHARE:.0%}); the mesh is mostly slivers")
    if smoothing["p99_9"] > tolerance.normals:
        problems.append(f"normals: p99.9 corner is {smoothing['p99_9']:.1f} deg from what "
                        f"{rule} at {angle:g} deg makes (limit {tolerance.normals:g})")
    return problems


def compare_normals(source: list[float] | None, candidate: list[float] | None,
                    tolerance: Tolerance = DEFAULT, *, reference: str = "the .dae's"
                    ) -> list[str]:
    """Reasons the GLB's shading departs from the reference's; empty means it does not."""
    from meshkit.external import QUANTILES

    if source is None or candidate is None:
        return ["normal deviation missing"]
    problems = []
    for q, a, b in zip(QUANTILES, source, candidate):
        if abs(a - b) > tolerance.normals:
            problems.append(
                f"normals: p{q} deviation from the face is {b:.1f} deg, {reference} is "
                f"{a:.1f} deg (limit {tolerance.normals:g} deg)")
    return problems


def _diagonal(stats: dict) -> float:
    lo, hi = stats.get("aabb_min"), stats.get("aabb_max")
    if lo is None or hi is None:
        return 0.0
    return math.dist(lo, hi)


#: How far, as a fraction of the diagonal, pycollada's area-weighted centroid of
#: a .dae may sit from Blender's or trimesh's. The two triangulate a non-planar
#: polygon differently, which moves the centroid but not the bounds: across the
#: 1,330 .dae files the catalog had converted, the bounds agreed exactly and the
#: centroid by up to 3.4e-4.
PLACEMENT_CENTROID = 1e-3


def placement(file: dict, candidate: dict, tolerance: Tolerance = DEFAULT,
              *, centroid: bool = True) -> list[str]:
    """Reasons ``candidate`` is not where a .dae, read raw (``file``), puts its
    geometry (#45): the bounds at the position tolerance, the centroid within
    ``PLACEMENT_CENTROID``. A turn or a move shows in one or the other -- not a
    turn that maps both onto themselves, as a part symmetric about the axis.
    Without ``centroid``, the bounds alone: for a ``candidate`` the weld took
    doubled faces from, which takes their area, and so the centroid, with them."""
    diagonal = _diagonal(file)
    if not diagonal > 0:      # empty, or NaN: nothing to hold the candidate to
        return ["the .dae's bounding box is empty or not a number"]
    problems = []
    held = [("aabb_min", tolerance.position), ("aabb_max", tolerance.position)]
    if centroid:
        held.append(("centroid", max(tolerance.position, PLACEMENT_CENTROID)))
    for key, limit in held:
        a, b = file.get(key), candidate.get(key)
        if a is None or b is None:
            problems.append(f"{key} missing")
            continue
        offset = math.dist(a, b)
        if not offset <= limit * diagonal:     # NaN fails too
            problems.append(f"{key} moved by {offset:.3e} m ({offset / diagonal:.2e} of the "
                            f"diagonal, limit {limit:.0e})")
    return problems


def compare(source: dict, candidate: dict, tolerance: Tolerance = DEFAULT,
            *, check_frame: bool = True) -> list[str]:
    """Return the reasons ``candidate`` does not match ``source``; empty means it does.

    ``check_frame=False`` compares only what is independent of position and
    orientation -- triangle count and area -- for loaders that do not share
    Blender's world frame.
    """
    problems: list[str] = []

    if not source or not candidate:
        return ["missing measurement"]

    if source.get("triangles", 0) == 0:
        problems.append("source has no triangles")
    if candidate.get("triangles") != source.get("triangles"):
        problems.append(
            f"triangle count {candidate.get('triangles')} != {source.get('triangles')}"
        )

    src_area, cand_area = source.get("area") or 0.0, candidate.get("area") or 0.0
    if not (math.isfinite(src_area) and math.isfinite(cand_area)):
        problems.append(f"surface area is not a number ({src_area} against {cand_area})")
    elif src_area > 0:
        rel = abs(cand_area - src_area) / src_area
        if rel > tolerance.area:
            problems.append(f"surface area differs by {rel:.2e} (limit {tolerance.area:.0e})")
    elif cand_area > 0:
        problems.append("source has zero area but candidate does not")

    if not check_frame:
        return problems

    diagonal = _diagonal(source)
    if not diagonal > 0:      # empty, or NaN
        problems.append("source bounding box is empty or not a number")
        return problems
    limit = tolerance.position * diagonal

    for key in ("centroid", "aabb_min", "aabb_max"):
        a, b = source.get(key), candidate.get(key)
        if a is None or b is None:
            problems.append(f"{key} missing")
            continue
        offset = math.dist(a, b)
        if not offset <= limit:     # NaN fails too
            problems.append(
                f"{key} moved by {offset:.3e} m ({offset / diagonal:.2e} of the diagonal, "
                f"limit {tolerance.position:.0e})"
            )
    return problems
