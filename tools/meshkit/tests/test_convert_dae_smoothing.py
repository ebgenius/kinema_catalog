"""A .dae's normals replaced by smoothing at the angle, through a real Blender (step 6b, #43)."""

from pathlib import Path

import collada
import numpy as np
import pytest
import trimesh
from collada import geometry, material, scene, source

from meshkit.external import smoothing_error
from meshkit.gate import check_smoothed
from test_convert_blender import flat_box_dae, with_second_instance
from test_convert_plain import convert_one, corner_deviation

pytestmark = pytest.mark.blender


def faceted_cylinder_dae(path: Path, *, colours=((0.8, 0.2, 0.1),), sections: int = 32) -> None:
    """A 32-sided cylinder as a faceted CAD export writes it.

    Every triangle on vertices of its own, with its face's normal at each
    corner: the importer keeps those as custom normals and marks every edge
    sharp, so all three repairs -- weld, reset, smoothing by angle -- are
    needed for round sides. With two colours, the sides alternate between them
    in halves, so a material boundary runs down the curved surface.
    """
    mesh = trimesh.creation.cylinder(radius=0.05, height=0.2, sections=sections)
    tri = mesh.vertices[mesh.faces]
    face = mesh.face_normals
    side = np.abs(face[:, 2]) < 0.99
    angle = np.arctan2(tri[:, :, 1].mean(1), tri[:, :, 0].mean(1))
    group = np.where(side & (angle > 0), 1, 0) % len(colours)

    document = collada.Collada()
    document.assetInfo.unitmeter = 1.0
    document.assetInfo.unitname = "meter"
    document.assetInfo.upaxis = "Z_UP"
    nodes = []
    for k, colour in enumerate(colours):
        effect = material.Effect(f"fx{k}", [], "phong", diffuse=colour)
        mat = material.Material(f"mat{k}", f"mat{k}", effect)
        document.effects.append(effect)
        document.materials.append(mat)
        nodes.append(scene.MaterialNode(f"m{k}", mat, []))
    verts = source.FloatSource("v", tri.reshape(-1, 3).ravel(), ("X", "Y", "Z"))
    norms = source.FloatSource("n", face.ravel(), ("X", "Y", "Z"))
    geom = geometry.Geometry(document, "cyl", "cyl", [verts, norms])
    for k in range(len(colours)):
        inputs = source.InputList()
        inputs.addInput(0, "VERTEX", "#v")
        inputs.addInput(1, "NORMAL", "#n")
        index = [[3 * f + c, f] for f in np.flatnonzero(group == k) for c in range(3)]
        geom.primitives.append(geom.createTriangleSet(np.array(index).ravel(), inputs, f"m{k}"))
    document.geometries.append(geom)
    node = scene.Node("cyl", children=[scene.GeometryNode(geom, nodes)])
    document.scenes.append(scene.Scene("scene", [node]))
    document.scene = document.scenes[0]
    path.parent.mkdir(parents=True, exist_ok=True)
    document.write(str(path))


def dae(tmp_path: Path, **kwargs) -> Path:
    path = tmp_path / "catalog" / "src" / "fork" / "meshes" / "visual" / "cyl.dae"
    faceted_cylinder_dae(path, **kwargs)
    return path


def test_a_faceted_dae_is_welded_and_smoothed_by_angle(tmp_path, blender):
    item, glb = convert_one(tmp_path, dae(tmp_path), blender)

    assert item["status"] == "converted", item["problems"]
    assert item["normals"] == "smoothed"
    assert item["smooth_angle"] == 30.0
    assert item["dropped_normals"] is True
    assert item["welded_vertices"] > 0
    assert item["source_stats"]["triangles"] == 128
    deviation = corner_deviation(glb)
    sides, caps = deviation[deviation[:, 0] < 0.5, 1], deviation[deviation[:, 0] > 0.5, 1]
    assert sides.min() > 5.0                     # 5.6 deg: half a section, round
    assert caps.max() < 0.5                      # 90 deg to the sides: sharp


def test_a_smaller_angle_leaves_a_dae_faceted(tmp_path, blender):
    item, glb = convert_one(tmp_path, dae(tmp_path), blender, smooth_angle=10.0)

    assert item["status"] == "converted", item["problems"]
    assert corner_deviation(glb)[:, 1].max() < 0.5      # 11.25 deg sides, over 10: all sharp


def test_keeping_a_daes_normals_keeps_its_facets_and_the_rule_would_fail_them(tmp_path, blender):
    item, glb = convert_one(tmp_path, dae(tmp_path), blender, keep_dae_normals=True)

    assert item["status"] == "converted", item["problems"]
    assert item["normals"] == "kept"
    assert item["smooth_angle"] is None and item["welded_vertices"] is None
    assert corner_deviation(glb)[:, 1].max() < 0.5      # faceted, as the file is
    # What a conversion that skipped any part of the repair would write:
    # the smoothing check fails it.
    assert check_smoothed(smoothing_error(glb, 30.0), 30.0)


def test_a_material_boundary_on_a_curved_surface_leaves_no_seam(tmp_path, blender):
    item, glb = convert_one(tmp_path, dae(tmp_path, colours=((0.8, 0.2, 0.1), (0.1, 0.3, 0.8))),
                            blender)

    assert item["status"] == "converted", item["problems"]
    assert item["joined_parts"] == 2
    scene = trimesh.load(str(glb), force="scene", process=False)
    colours = sorted(tuple(np.round(g.visual.material.baseColorFactor[:3] / 255, 1))
                     for g in scene.geometry.values())
    assert colours == [(0.1, 0.3, 0.8), (0.8, 0.2, 0.1)]
    # Each side corner points straight out, on both sides of the boundary.
    deviation = corner_deviation(glb)
    sides = deviation[deviation[:, 0] < 0.5, 1]
    assert sides.min() > 5.0 and sides.max() < 6.0


def test_parts_that_touch_are_joined_and_keep_their_sharp_edges(tmp_path, blender):
    # Two 10 cm boxes side by side, face to face: four corners at one
    # position each, which the weld joins, as it would in an STL, and the two
    # faces between them are one face twice, so one goes. Every edge there is
    # 90 deg, so each box keeps its flat faces.
    path = tmp_path / "catalog" / "src" / "fork" / "boxes.dae"
    path.parent.mkdir(parents=True)
    flat_box_dae(path)
    with_second_instance(path, offset_cm=10)

    item, glb = convert_one(tmp_path, path, blender)

    assert item["status"] == "converted", item["problems"]
    assert item["joined_parts"] == 2
    assert item["welded_vertices"] == 4
    assert item["doubled_faces"] == 2
    assert item["source_stats"]["triangles"] == 22
    assert corner_deviation(glb)[:, 1].max() < 0.5      # flat faces, every corner sharp


def box_with_a_collapsed_face(path: Path, extra, corners: str) -> None:
    """The flat box .dae, with more vertices and one more triangle on ``corners``.

    ``extra`` makes the new vertices' coordinates from the box's own.
    """
    import re

    path.parent.mkdir(parents=True)
    flat_box_dae(path)
    text = path.read_text(encoding="utf-8")
    head = '<float_array count="24" id="v-array">'
    old = re.search(re.escape(head) + r"([^<]*)", text).group(1)
    values = old.split()
    values += extra(values)
    text = text.replace(head + old, f'<float_array count="{len(values)}" id="v-array">'
                        + " ".join(values))
    text = text.replace('<accessor count="8" source="#v-array"',
                        f'<accessor count="{len(values) // 3}" source="#v-array"')
    text = text.replace('<triangles count="12"', '<triangles count="13"')
    text = re.sub(r"(<p>[^<]*)</p>", lambda m: m.group(1) + f" {corners}</p>", text, count=1)
    path.write_text(text, encoding="utf-8")


def test_a_face_the_weld_collapses_is_counted(tmp_path, blender):
    # A triangle on three vertices, two at one position: kinema's import keeps
    # it, the weld collapses it, and the weld check counts it out.
    path = tmp_path / "catalog" / "src" / "fork" / "box.dae"
    # A ninth vertex, a copy of the first, and a triangle on 0, 8 and 1.
    box_with_a_collapsed_face(path, lambda box: box[:3], "0 0 8 0 1 0")

    item, _ = convert_one(tmp_path, path, blender)

    assert item["status"] == "converted", item["problems"]
    assert item["collapsed_triangles"] == 1
    assert item["source_stats"]["triangles"] == 12


def test_a_collapsed_face_past_the_surface_does_not_fail_the_weld(tmp_path, blender):
    # Two vertices at one point 1 m off the box, and a triangle on them and
    # a corner of the box: no area, but it reaches past the surface, so the
    # box of every triangle shrinks when the weld removes it. The box of the
    # faces with area is what the weld must leave as it was.
    path = tmp_path / "catalog" / "src" / "fork" / "box.dae"
    box_with_a_collapsed_face(path, lambda box: ["100"] * 6, "0 0 8 0 9 0")   # cm

    item, _ = convert_one(tmp_path, path, blender)

    assert item["status"] == "converted", item["problems"]
    assert item["collapsed_triangles"] == 1
    before, after = item["imported_stats"], item["source_stats"]
    assert before["aabb_max"] != after["aabb_max"]
    assert before["surface_aabb_max"] == after["surface_aabb_max"] == after["aabb_max"]
