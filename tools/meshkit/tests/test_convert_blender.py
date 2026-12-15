"""End to end through a real Blender: skipped where none is installed."""

import re
import struct
import zlib
from pathlib import Path

import numpy as np
import pytest
import collada
from collada import source, geometry, material, scene

from meshkit.convert import convert, plan
from meshkit.external import dae_stats, glb_base_colour, glb_geometry, glb_stats

pytestmark = pytest.mark.blender


def png(path, size=4):
    """A small RGB checker PNG, written without an imaging library."""
    rows = b"".join(b"\0" + bytes(c for x in range(size)
                                   for c in ((220, 40, 40) if (x + y) % 2 else (30, 30, 200)))
                    for y in range(size))

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def flat_box_dae(path, *, offset_z=0.192, unit_meter=0.01, up_axis="Z_UP", texture=None):
    """A 10 x 10 x 20 cm box in centimetres, flat-shaded, placed by its node.

    Three things a careless conversion loses: the node transform (the OBJ
    failure), the unit, and per-face normals (the kinema importer bug).
    ``texture`` names an image for the diffuse, with UVs on every face (#45).
    """
    mesh = collada.Collada()
    mesh.assetInfo.unitmeter = unit_meter
    mesh.assetInfo.unitname = "centimeter"  # pycollada writes no <unit> without a name
    mesh.assetInfo.upaxis = up_axis
    if texture is None:
        effect = material.Effect("fx", [], "phong", diffuse=(0.25, 0.25, 0.25))
    else:
        image = material.CImage("img", texture)
        surface = material.Surface("surf", image)
        sampler = material.Sampler2D("samp", surface)
        mesh.images.append(image)
        effect = material.Effect("fx", [surface, sampler], "phong",
                                 diffuse=material.Map(sampler, "UVMap"))
    mat = material.Material("mat", "mat", effect)
    mesh.effects.append(effect)
    mesh.materials.append(mat)

    lo, hi = np.array([-5.0, -5.0, 0.0]), np.array([5.0, 5.0, 20.0])
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1])
                        for z in (lo[2], hi[2])])
    faces = [((0, 1, 3, 2), (-1, 0, 0)), ((4, 6, 7, 5), (1, 0, 0)), ((0, 4, 5, 1), (0, -1, 0)),
             ((2, 3, 7, 6), (0, 1, 0)), ((0, 2, 6, 4), (0, 0, -1)), ((1, 5, 7, 3), (0, 0, 1))]
    normals = np.array([n for _, n in faces], dtype=float)
    uvs = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]])
    index = []
    for f, (quad, _) in enumerate(faces):
        a, b, c, d = quad
        for tri, corners_uv in (((a, b, c), (0, 1, 2)), ((a, c, d), (0, 2, 3))):
            for v, uv in zip(tri, corners_uv):
                index += [v, f] + ([uv] if texture else [])
    verts = source.FloatSource("v", corners.ravel(), ("X", "Y", "Z"))
    norms = source.FloatSource("n", normals.ravel(), ("X", "Y", "Z"))
    sources = [verts, norms]
    if texture:
        sources.append(source.FloatSource("uv", uvs.ravel(), ("S", "T")))
    geom = geometry.Geometry(mesh, "box", "box", sources)
    inputs = source.InputList()
    inputs.addInput(0, "VERTEX", "#v")
    inputs.addInput(1, "NORMAL", "#n")
    if texture:
        inputs.addInput(2, "TEXCOORD", "#uv", set="0")
    geom.primitives.append(geom.createTriangleSet(np.array(index), inputs, "m"))
    mesh.geometries.append(geom)
    node = scene.Node("box", children=[scene.GeometryNode(geom, [scene.MaterialNode("m", mat, [])])],
                      transforms=[scene.TranslateTransform(0, 0, offset_z / unit_meter)])
    mesh.scenes.append(scene.Scene("scene", [node]))
    mesh.scene = mesh.scenes[0]
    mesh.write(str(path))


def _break_texture(text):
    """Point the first effect in ``text`` at a texture whose image is never declared."""
    text = text.replace('<technique sid="common">', (
        '<newparam sid="surf"><surface type="2D"><init_from>no_such_image</init_from>'
        '</surface></newparam><newparam sid="samp"><sampler2D><source>surf</source>'
        '</sampler2D></newparam><technique sid="common">'), 1)
    return re.sub(r"<diffuse>.*?</diffuse>",
                  '<diffuse><texture texture="samp" texcoord="UVMap"/></diffuse>', text,
                  count=1, flags=re.S)


def with_second_instance(path, *, broken_material=False, broken_first=False, offset_cm=100):
    """Instance the box's geometry again, from a second node ``offset_cm`` along x.

    ``broken_material`` gives one node -- the second, or with ``broken_first``
    the first -- a material of its own, whose texture names an image the file
    never declares: only that instance fails to bind, and the scene still
    yields the other.
    """
    text = path.read_text(encoding="utf-8")
    node = re.search(r'<node id="box".*?</node>', text, re.S).group(0)
    first = node
    second = re.sub(r"<translate>\S+", f"<translate>{offset_cm}",
                    node.replace('id="box"', 'id="box2"', 1), count=1)
    if broken_material:
        effect = re.search(r'<effect id="fx".*?</effect>', text, re.S).group(0)
        text = text.replace(effect, effect + _break_texture(effect.replace('id="fx"', 'id="fx2"')))
        text = text.replace("</library_materials>", '<material id="mat2" name="mat2">'
                            '<instance_effect url="#fx2"/></material></library_materials>', 1)
        if broken_first:
            first = first.replace('target="#mat"', 'target="#mat2"')
        else:
            second = second.replace('target="#mat"', 'target="#mat2"')
    path.write_text(text.replace(node, first + second), encoding="utf-8")


def with_lines(path):
    """Add a <lines> primitive, three of the box's vertical edges, as some CAD
    exports do.

    Read three indices at a time, (0-1, 2-3, 4-5) make the faces (0, 1, 2) and
    (3, 4, 5): real triangles, which mesh.validate() keeps. Edges that share
    endpoints would repeat a vertex and be dropped anyway.
    """
    text = path.read_text(encoding="utf-8")
    lines = ('<lines count="3"><input offset="0" semantic="VERTEX" source="#v-vertices" />'
             '<p>0 1 2 3 4 5</p></lines>')
    path.write_text(text.replace("</triangles>", "</triangles>" + lines, 1), encoding="utf-8")


def with_degenerate_and_duplicate_faces(path, *, flipped=True):
    """Add a face that repeats a vertex, before the box's own, and the first
    face again after them, reversed and -- as a double-sided export has it --
    facing the other way.

    CAD exports carry both. Blender's mesh.validate() drops them, so the box
    still imports as 12 triangles, and every one of them must keep its own
    normals though the face read first is dropped. ``flipped=False`` gives the
    copy face 0's normals instead, so it faces away from them.
    """
    text = path.read_text(encoding="utf-8").replace('<triangles count="12"',
                                                    '<triangles count="14"', 1)
    # (0, 0, 1) repeats vertex 0; (3, 1, 0) is face (0, 1, 3) reversed, with
    # normal 1, the box's +x, where face 0 has -x -- or, unflipped, face 0's -x.
    copy = "3 1 1 1 0 1" if flipped else "3 0 1 0 0 0"
    text = re.sub(r"(<triangles\b.*?<p>)(.*?)(</p>)",
                  lambda m: f"{m.group(1)}0 0 0 0 1 0 {m.group(2)} {copy}{m.group(3)}",
                  text, count=1, flags=re.S)
    path.write_text(text, encoding="utf-8")


def with_prefixed_bindings(path):
    """Spell every <bind_material> with a namespace prefix: valid, and read the same."""
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"<COLLADA\b", '<COLLADA xmlns:c="http://www.collada.org/2005/11/COLLADASchema"',
                  text, count=1)
    text = text.replace("<bind_material>", "<c:bind_material>")
    path.write_text(text.replace("</bind_material>", "</c:bind_material>"), encoding="utf-8")


def with_broken_texture(path):
    """Point the box's material at a texture whose image the file never declares.

    Common in CAD exports. Strict pycollada refuses such a file; the tolerant
    read cannot bind the material, and drops each <instance_geometry> with it.
    """
    path.write_text(_break_texture(path.read_text(encoding="utf-8")), encoding="utf-8")


def test_convert_keeps_geometry_placement_and_shading(tmp_path, blender):
    root = tmp_path / "catalog"
    dae = root / "src" / "fork" / "pkg" / "meshes" / "visual" / "box.dae"
    dae.parent.mkdir(parents=True)
    flat_box_dae(dae)
    before = dae.read_bytes()

    out = tmp_path / "out"
    report = convert(plan([dae], root, out), blender,
                     report_path=tmp_path / "report.json", progress=lambda _: None)

    (item,) = report["items"]
    assert item["status"] == "converted", item["problems"]
    glb = out / "src" / "fork" / "pkg" / "meshes" / "visual" / "box.glb"
    assert glb.is_file()
    assert dae.read_bytes() == before, "the source must never be touched"

    stats = item["source_stats"]
    assert stats["triangles"] == 12
    assert stats["area"] == pytest.approx(2 * 0.01 + 4 * 0.02)          # m^2, units applied
    assert stats["centroid"][2] == pytest.approx(0.192 + 0.10, abs=1e-6)  # node transform kept
    assert max(glb_stats(glb)["normal_deviation"]) < 1.0                 # still flat-shaded


def test_existing_output_is_skipped_without_force(tmp_path, blender):
    root = tmp_path / "catalog"
    dae = root / "src" / "fork" / "box.dae"
    dae.parent.mkdir(parents=True)
    flat_box_dae(dae)
    dae.with_suffix(".glb").write_bytes(b"not touched")

    report = convert(plan([dae], root, None), blender,
                     report_path=tmp_path / "report.json", progress=lambda _: None)
    assert report["items"][0]["status"] == "skipped"
    assert dae.with_suffix(".glb").read_bytes() == b"not touched"


@pytest.mark.parametrize("prefixed", [False, True], ids=["plain", "prefixed-bindings"])
def test_broken_texture_keeps_every_instance_where_its_node_puts_it(tmp_path, blender, prefixed):
    # The importer used to fall back to the library geometry alone: the node's
    # offset and the second instance were lost, and every check still passed,
    # because they all start from what the importer produced (fixed in kinema#126).
    root = tmp_path / "catalog"
    dae = root / "src" / "fork" / "box.dae"
    dae.parent.mkdir(parents=True)
    flat_box_dae(dae)
    with_second_instance(dae)
    with_broken_texture(dae)
    if prefixed:
        with_prefixed_bindings(dae)

    report = convert(plan([dae], root, tmp_path / "out"), blender,
                     report_path=tmp_path / "report.json", progress=lambda _: None)

    (item,) = report["items"]
    assert item["status"] == "converted", item["problems"]
    assert any("material binding failed" in w for w in item["importer_warnings"])
    stats = item["source_stats"]
    assert stats["triangles"] == 24
    assert stats["centroid"] == pytest.approx([0.5, 0.0, 0.192 + 0.10], abs=1e-6)


@pytest.mark.parametrize("broken_first, offset_cm, centroid_x", [
    (False, 100, 0.5),
    (True, 100, 0.5),
    # Same geometry, same place: the two instances share a key, and which of
    # them the recovery counts as lost cannot change a single triangle.
    (True, 0, 0.0),
], ids=["bound-first", "lost-first", "lost-first-same-place"])
def test_one_broken_material_loses_no_instance(tmp_path, blender, broken_first, offset_cm,
                                               centroid_x):
    # Only the second node's material fails to bind. pycollada drops that one
    # instance, the scene walk is not empty, and the recovery must not wait
    # for it to be: the second box was dropped without a warning.
    root = tmp_path / "catalog"
    dae = root / "src" / "fork" / "box.dae"
    dae.parent.mkdir(parents=True)
    flat_box_dae(dae)
    with_second_instance(dae, broken_material=True, broken_first=broken_first,
                         offset_cm=offset_cm)

    report = convert(plan([dae], root, tmp_path / "out"), blender,
                     report_path=tmp_path / "report.json", progress=lambda _: None)

    (item,) = report["items"]
    assert item["status"] == "converted", item["problems"]
    assert any("1 instance(s)" in w for w in item["importer_warnings"])
    stats = item["imported_stats"]
    assert stats["triangles"] == 24
    assert stats["centroid"] == pytest.approx([centroid_x, 0.0, 0.192 + 0.10], abs=1e-6)
    assert "mat" in stats["materials"]   # the instance that bound keeps its material
    # The re-read bakes the lost instance's node into its vertices too, so
    # both parts share one placement and are joined.
    assert item["joined_parts"] == 2
    # In one place, the weld then keeps one copy of each face: the first,
    # the instance that bound, with its material.
    assert item["source_stats"]["triangles"] == 24 - item["doubled_faces"]
    assert item["doubled_faces"] == (12 if offset_cm == 0 else 0)
    assert "mat" in item["source_stats"]["materials"]


def test_lines_do_not_become_triangles(tmp_path, blender):
    # Read three indices at a time, three edges made two triangles the file
    # never had (franka's link7 carries such a <lines>). The count check is the
    # one that sees it; the others all start from the import.
    root = tmp_path / "catalog"
    dae = root / "src" / "fork" / "box.dae"
    dae.parent.mkdir(parents=True)
    flat_box_dae(dae)
    with_lines(dae)

    report = convert(plan([dae], root, tmp_path / "out"), blender,
                     report_path=tmp_path / "report.json", progress=lambda _: None)

    (item,) = report["items"]
    assert item["status"] == "converted", item["problems"]
    assert item["source_stats"]["triangles"] == 12


@pytest.mark.parametrize("flipped", [True, False], ids=["flipped-copy", "unflipped-copy"])
def test_faces_blender_drops_change_nothing(tmp_path, blender, flipped):
    # The .dae says 14 triangles; Blender keeps 12. The count check has to
    # count the way Blender does, or it rejects every CAD mesh that has these,
    # and the shading check has to measure the same 12: the unflipped copy
    # faces away from its normals. The import itself set each face's normals
    # by position after dropping the first face, so every face took the next
    # one's (fixed in kinema#126).
    root = tmp_path / "catalog"
    dae = root / "src" / "fork" / "box.dae"
    dae.parent.mkdir(parents=True)
    flat_box_dae(dae)
    with_degenerate_and_duplicate_faces(dae, flipped=flipped)

    report = convert(plan([dae], root, tmp_path / "out"), blender,
                     report_path=tmp_path / "report.json", progress=lambda _: None)

    (item,) = report["items"]
    assert item["status"] == "converted", item["problems"]
    assert item["source_stats"]["triangles"] == 12
    assert max(glb_stats(Path(item["output"]))["normal_deviation"]) < 1.0  # still flat-shaded


def _convert_one(tmp_path, blender, dae):
    out = tmp_path / "out"
    report = convert(plan([dae], tmp_path / "catalog", out), blender,
                     report_path=tmp_path / "report.json", progress=lambda _: None)
    (item,) = report["items"]
    return item, out / dae.relative_to(tmp_path / "catalog").with_suffix(".glb")


def test_a_y_up_dae_is_placed_as_rviz_places_it(tmp_path, blender):
    """RViz and Gazebo ignore <up_axis>, and so does the conversion (kinema#187).
    Before, a Y_UP file came out turned 90 degrees about X, off its link."""
    dae = tmp_path / "catalog" / "src" / "fork" / "box.dae"
    dae.parent.mkdir(parents=True)
    flat_box_dae(dae, up_axis="Y_UP")
    item, glb = _convert_one(tmp_path, blender, dae)
    assert item["status"] == "converted", item["problems"]
    assert item["up_axis"] == "Y_UP"
    read = dae_stats(dae)
    geometry_ = glb_geometry(glb)
    for key in ("aabb_min", "aabb_max", "centroid"):
        assert geometry_[key] == pytest.approx(read[key], abs=1e-6)
    assert geometry_["aabb_max"][2] == pytest.approx(0.192 + 0.20, abs=1e-6)   # up is Z


def test_a_textured_dae_keeps_its_image(tmp_path, blender):
    """The diffuse's image goes into the GLB as its base colour (#45)."""
    dae = tmp_path / "catalog" / "src" / "fork" / "box.dae"
    dae.parent.mkdir(parents=True)
    png(dae.parent / "checker.png")
    flat_box_dae(dae, texture="checker.png")
    item, glb = _convert_one(tmp_path, blender, dae)
    assert item["status"] == "converted", item["problems"]
    import hashlib
    digest = hashlib.sha256((dae.parent / "checker.png").read_bytes()).hexdigest()
    colour = glb_base_colour(glb)
    assert (colour["materials"], colour["images"], colour["digests"]) == (1, 1, [digest])
    assert list(colour["by_material"].values()) == [digest]
    for stats in ("imported_stats", "roundtrip_stats"):
        assert (item[stats]["textures"], item[stats]["textured_materials"]) == (1, 1)
    # kinema's import loaded the file; the GLB's own image is packed, so has none.
    (files,) = item["imported_stats"]["texture_files"].values()
    assert [Path(f).name for f in files] == ["checker.png"]
    assert item["roundtrip_stats"]["texture_files"] == {}
    assert list(colour["by_material"]) == list(item["imported_stats"]["texture_files"])


def test_a_textured_dae_whose_image_is_missing_converts_grey(tmp_path, blender):
    """As kinema imports it: grey, with a warning, and the gate does not fail it."""
    dae = tmp_path / "catalog" / "src" / "fork" / "box.dae"
    dae.parent.mkdir(parents=True)
    flat_box_dae(dae, texture="not_here.png")
    item, glb = _convert_one(tmp_path, blender, dae)
    assert item["status"] == "converted", item["problems"]
    assert glb_base_colour(glb)["images"] == 0
    assert any("not_here.png" in w for w in item["importer_warnings"])
    assert item["external_stats"]["textures"]["missing"] == ["not_here.png"]
