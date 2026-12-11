"""meshkit.split: primitives over 65,535 faces, split so RViz on Jazzy can load them (#68)."""

import json
import struct
from pathlib import Path

import numpy as np
import pytest
import trimesh
from trimesh.exchange.gltf import export_glb

from meshkit import convert as convert_module
from meshkit import split as S
from meshkit.external import glb_geometry, glb_stats, smoothing_error
from meshkit.verify import check

#: A grid of N x N vertices: 2 (N - 1)^2 faces. 188 gives 69,938 faces on 35,344
#: vertices, the range that crashes RViz: over 65,535 faces, under 65,536 vertices.
N = 188


def grid(n: int = N) -> trimesh.Trimesh:
    """A gently waved square, its normals the surface's own (worked out, since trimesh
    without scipy takes 20 s to average them)."""
    u, v = (a.ravel() for a in np.meshgrid(np.linspace(0, 1, n), np.linspace(0, 1, n)))
    vertices = np.column_stack([u, v, 0.05 * np.sin(6 * u) * v])
    i = np.arange(n * n).reshape(n, n)[:-1, :-1].ravel()
    faces = np.concatenate([np.column_stack([i, i + 1, i + n]),
                            np.column_stack([i + 1, i + n + 1, i + n])])
    mesh = trimesh.Trimesh(vertices, faces, process=False)
    normals = np.column_stack([-0.3 * np.cos(6 * u) * v, -0.05 * np.sin(6 * u), np.ones_like(u)])
    mesh.vertex_normals = normals / np.linalg.norm(normals, axis=1, keepdims=True)
    mesh.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
        name="paint", baseColorFactor=[200, 30, 30, 255]))
    return mesh


def rewrite(path: Path, change) -> None:
    """Rewrite the GLB at ``path``: ``change(document, binary)`` returns the new binary."""
    data = path.read_bytes()
    length = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20:20 + length])
    binary = data[20 + length + 8:]
    binary = change(doc, binary)
    text = json.dumps(doc).encode()
    text += b" " * (-len(text) % 4)
    binary += b"\0" * (-len(binary) % 4)
    doc_chunk = struct.pack("<I4s", len(text), b"JSON") + text
    bin_chunk = struct.pack("<I4s", len(binary), b"BIN\0") + binary
    path.write_bytes(struct.pack("<4sII", b"glTF", 2, 12 + len(doc_chunk) + len(bin_chunk))
                     + doc_chunk + bin_chunk)


def binary_chunk(path: Path) -> bytes:
    data = path.read_bytes()
    length = struct.unpack_from("<I", data, 12)[0]
    return data[20 + length + 8:]


def write_glb(path: Path, *meshes: trimesh.Trimesh) -> Path:
    scene = trimesh.Scene()
    for index, mesh in enumerate(meshes):
        scene.add_geometry(mesh, geom_name=f"part{index}")
    path.write_bytes(export_glb(scene, include_normals=True))
    return path


def document(path: Path) -> dict:
    data = path.read_bytes()
    length = struct.unpack_from("<I", data, 12)[0]
    return json.loads(data[20:20 + length])


@pytest.fixture
def big(tmp_path) -> Path:
    return write_glb(tmp_path / "big.glb", grid(), trimesh.creation.box(extents=(1, 1, 1)))


def test_the_grid_is_in_the_range_that_crashes_rviz(big):
    (primitive, _) = [m["primitives"][0] for m in document(big)["meshes"]]
    accessors = document(big)["accessors"]
    assert accessors[primitive["indices"]]["count"] // 3 > S.LIMIT
    assert accessors[primitive["attributes"]["POSITION"]]["count"] < 65536


def test_a_large_primitive_is_split_and_nothing_else_changes(big):
    before = (glb_geometry(big), glb_stats(big), smoothing_error(big, 30.0))
    small_before = document(big)["meshes"][1]
    assert S.largest_primitive(big) == 2 * (N - 1) ** 2

    assert S.split_primitives(big) == 1

    after = (glb_geometry(big), glb_stats(big), smoothing_error(big, 30.0))
    meshes = document(big)["meshes"]
    assert [len(m["primitives"]) for m in meshes] == [2, 1]
    assert S.largest_primitive(big) == S.LIMIT
    # The same triangles, normals and shading: the lock's digest, the gate's numbers.
    assert after[0]["digest"] == before[0]["digest"]
    assert after[1]["triangles"] == before[1]["triangles"]
    assert after[1]["area"] == pytest.approx(before[1]["area"], rel=1e-12)
    assert after[1]["normal_deviation"] == before[1]["normal_deviation"]
    assert after[1]["primitives_without_normals"] == 0
    assert {k: v for k, v in after[2].items() if not isinstance(v, list)} == \
        {k: v for k, v in before[2].items() if not isinstance(v, list)}
    # Each piece keeps the material, and the mesh it did not touch is as it was.
    pieces = meshes[0]["primitives"]
    assert len({p.get("material") for p in pieces}) == 1
    assert meshes[1]["primitives"][0].keys() == small_before["primitives"][0].keys()
    # Every piece is out of the crash range, and indexed as its vertex count says.
    accessors = document(big)["accessors"]
    for piece in pieces:
        assert accessors[piece["indices"]]["count"] // 3 <= S.LIMIT
        assert "min" in accessors[piece["attributes"]["POSITION"]]


def test_the_buffer_keeps_only_what_is_used(big):
    S.split_primitives(big)
    doc = document(big)
    used = {i for m in doc["meshes"] for p in m["primitives"]
            for i in [*p["attributes"].values(), p["indices"]]}
    assert used == set(range(len(doc["accessors"])))
    assert sorted(a["bufferView"] for a in doc["accessors"]) == list(range(len(doc["bufferViews"])))
    assert doc["buffers"] == [{"byteLength": sum(v["byteLength"] for v in doc["bufferViews"])
                               + sum(-v["byteLength"] % 4 for v in doc["bufferViews"])}]


def test_a_glb_under_the_limit_is_left_byte_for_byte(tmp_path):
    glb = write_glb(tmp_path / "small.glb", grid(40))
    before = glb.read_bytes()
    assert S.split_primitives(glb) == 0
    assert glb.read_bytes() == before
    assert S.primitive_problem(glb) is None


def test_an_embedded_image_survives_the_repack(big):
    """A textured GLB holds its image in a buffer view no accessor uses (#45)."""
    image = b"\x89PNG not really, but bytes the repack must carry" * 3

    def add_image(doc, binary):
        binary += b"\0" * (-len(binary) % 4)
        doc["bufferViews"].append({"buffer": 0, "byteOffset": len(binary),
                                   "byteLength": len(image)})
        doc["images"] = [{"bufferView": len(doc["bufferViews"]) - 1, "mimeType": "image/png"}]
        doc["buffers"][0]["byteLength"] = len(binary) + len(image)
        return binary + image
    rewrite(big, add_image)
    assert S.split_primitives(big) == 1
    doc = document(big)
    view = doc["bufferViews"][doc["images"][0]["bufferView"]]
    start = view["byteOffset"]
    assert binary_chunk(big)[start:start + view["byteLength"]] == image


def test_the_rule_names_the_crash(big):
    problem = S.primitive_problem(big)
    assert problem and "69,938 faces" in problem and "65,535" in problem and "#1914" in problem
    S.split_primitives(big)
    assert S.primitive_problem(big) is None


def test_a_morphed_primitive_is_refused_not_split(big):
    def morph(doc, binary):
        doc["meshes"][0]["primitives"][0]["targets"] = [{}]
        return binary
    rewrite(big, morph)
    with pytest.raises(S.SplitError, match="morph targets"):
        S.split_primitives(big)


def test_a_sparse_accessor_is_refused_not_split(big):
    def sparse(doc, binary):
        position = doc["meshes"][0]["primitives"][0]["attributes"]["POSITION"]
        doc["accessors"][position]["sparse"] = {"count": 1, "indices": {"bufferView": 0},
                                                "values": {"bufferView": 0}}
        return binary
    rewrite(big, sparse)
    with pytest.raises(S.SplitError, match="sparse"):
        S.split_primitives(big)


@pytest.mark.parametrize("extension", ["KHR_draco_mesh_compression", "EXT_meshopt_compression",
                                       "EXT_mesh_gpu_instancing", "SOMEONE_new_thing"])
def test_a_glb_with_an_extension_that_may_point_at_buffers_is_refused(big, extension):
    """Instancing points at accessors from a node, compression at buffer views from
    an extension: a repack that knows neither would lose them."""
    def uses(doc, binary):
        doc["extensionsUsed"] = [extension]
        return binary
    rewrite(big, uses)
    before = big.read_bytes()
    with pytest.raises(S.SplitError, match=extension):
        S.split_primitives(big)
    assert big.read_bytes() == before


def test_material_extensions_are_split_through(big):
    def uses(doc, binary):
        doc["extensionsUsed"] = ["KHR_materials_emissive_strength", "KHR_texture_transform"]
        return binary
    rewrite(big, uses)
    assert S.split_primitives(big) == 1
    assert document(big)["extensionsUsed"] == ["KHR_materials_emissive_strength",
                                               "KHR_texture_transform"]


def test_an_extension_does_not_stop_a_glb_with_nothing_to_split(tmp_path):
    glb = write_glb(tmp_path / "small.glb", grid(40))

    def uses(doc, binary):
        doc["extensionsUsed"] = ["EXT_mesh_gpu_instancing"]
        return binary
    rewrite(glb, uses)
    assert S.split_primitives(glb) == 0


@pytest.mark.parametrize("mode, faces", [(5, 69938 * 3 - 2), (6, 69938 * 3 - 2)])
def test_a_large_strip_or_fan_counts_and_is_refused(big, mode, faces):
    """A strip's or fan's faces are its indices less two: the gate counts them, and
    the split, which cuts lists, refuses them -- so the gate fails the GLB."""
    def as_strip(doc, binary):
        doc["meshes"][0]["primitives"][0]["mode"] = mode
        return binary
    rewrite(big, as_strip)
    assert S.largest_primitive(big) == faces
    with pytest.raises(S.SplitError, match="strip or fan"):
        S.split_primitives(big)
    assert f"{faces:,} faces" in S.primitive_problem(big)


def test_a_non_indexed_primitive_is_split_too(tmp_path):
    flat = grid(40)
    flat = trimesh.Trimesh(flat.vertices[flat.faces].reshape(-1, 3),
                           np.arange(flat.faces.size).reshape(-1, 3), process=False)
    flat.vertex_normals = np.tile([0.0, 0.0, 1.0], (len(flat.vertices), 1))
    glb = write_glb(tmp_path / "flat.glb", flat)

    def drop_indices(doc, binary):
        del doc["meshes"][0]["primitives"][0]["indices"]
        return binary
    rewrite(glb, drop_indices)
    digest = glb_geometry(glb)["digest"]
    original, S.LIMIT = S.LIMIT, 1000
    try:
        assert S.split_primitives(glb) == 1
        assert S.largest_primitive(glb) == 1000
    finally:
        S.LIMIT = original
    assert glb_geometry(glb)["digest"] == digest


def test_convert_splits_the_staged_glb_before_its_checks(big, monkeypatch):
    """The gate's own reading: _judge splits, then finds nothing over the limit."""
    stats = glb_stats(big)
    monkeypatch.setattr(convert_module, "_judge_plain", lambda result, external, tolerance: [])
    result = {"ok": True, "source": str(big.with_suffix(".stl")), "staged": str(big),
              "smooth_angle": 30.0,
              "source_stats": {k: stats[k] for k in ("triangles", "area")} | {
                  k: glb_geometry(big)[k] for k in ("centroid", "aabb_min", "aabb_max")}}
    result["roundtrip_stats"] = result["source_stats"]
    problems, _ = convert_module._judge(result, convert_module.DEFAULT)
    assert result["split_primitives"] == 1
    assert not [p for p in problems if p.startswith("primitives")], problems
    assert S.largest_primitive(big) == S.LIMIT


def test_the_gate_fails_a_glb_it_could_not_split(big, monkeypatch):
    stats = glb_stats(big)
    monkeypatch.setattr(convert_module, "_judge_plain", lambda result, external, tolerance: [])
    monkeypatch.setattr(convert_module, "split_primitives", lambda path: 0)
    result = {"ok": True, "source": str(big.with_suffix(".stl")), "staged": str(big),
              "smooth_angle": 30.0, "source_stats": {"triangles": stats["triangles"]}}
    result["roundtrip_stats"] = result["source_stats"]
    problems, _ = convert_module._judge(result, convert_module.DEFAULT)
    assert any("69,938 faces" in p for p in problems), problems


def test_verify_fails_a_recorded_glb_from_before_the_rule(tmp_path):
    """Byte for byte what the lock records, but converted before the gate counted
    faces: verify does not take the hash's word for it."""
    from meshkit import lock as locks
    from meshkit.convert import sha256
    from meshkit.verify import verify
    fork = tmp_path / "fork"
    source = fork / "meshes" / "big.stl"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"solid big\nendsolid big\n")
    glb = write_glb(fork / "meshes" / "big.glb", grid())
    lock = locks.Lock(fork / locks.LOCK_NAME)
    lock.put(glb, locks.entry(source=source, lock=lock, source_sha256=sha256(source),
                              sha256=sha256(glb), normals="kept", smooth_angle=None,
                              geometry=glb_geometry(glb), normal_deviation=None, meshkit="test"))
    lock.save()
    (result,) = verify([glb])
    assert result.status == "failed"
    assert any("69,938 faces" in p and "convert splits them" in p for p in result.problems)


def test_verify_holds_a_glb_to_the_rule(big):
    entry = {"geometry": glb_geometry(big), "normal_deviation": glb_stats(big)["normal_deviation"],
             "normals": "kept"}
    assert any(p.startswith("primitives: one has 69,938 faces") for p in check(big, entry))
    S.split_primitives(big)
    assert check(big, entry) == []
