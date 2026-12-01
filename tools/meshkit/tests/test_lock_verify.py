"""The lock, ``verify``, and convert's respect for both: no Blender needed.

The GLBs here are a box written by trimesh, one vertex per corner per face, so
every corner normal is its face's: what smoothing at 30 degrees makes of a box.
"""

import json
from pathlib import Path

import numpy as np
import pytest
import trimesh
from trimesh.exchange.gltf import export_glb

from meshkit import convert as convert_module
from meshkit import lock as locks
from meshkit.blender import Blender
from meshkit.convert import convert, plan, sha256
from meshkit.external import _triangle_set_digest, glb_geometry
from meshkit.verify import verify

BLENDER = Blender(Path("blender"), (5, 2, 0), "Blender 5.2.0", "test")
BOX = trimesh.creation.box(extents=(0.2, 0.1, 0.3))


def write_box(path: Path, *, parts: int = 1, order=None, turn: int = 0,
              move: float = 0.0, flat_normals: bool = True) -> Path:
    """The box as a GLB: split into ``parts`` coloured primitives, faces in ``order``,
    each triangle's corners turned by ``turn``, its first corner moved by ``move``."""
    faces = BOX.faces[order if order is not None else np.arange(len(BOX.faces))]
    faces = np.roll(faces, -turn, axis=1)
    scene = trimesh.Scene()
    for index, chunk in enumerate(np.array_split(faces, parts)):
        vertices = BOX.vertices[chunk].reshape(-1, 3).copy()
        if index == 0 and move:
            vertices[0, 2] += move
        mesh = trimesh.Trimesh(vertices, np.arange(len(vertices)).reshape(-1, 3), process=False)
        if not flat_normals:
            mesh.vertex_normals = vertices / np.linalg.norm(vertices, axis=1, keepdims=True)
        else:
            mesh.vertex_normals = np.repeat(mesh.face_normals, 3, axis=0)
        mesh.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
            name=f"paint {index}", baseColorFactor=[255, 80 * index % 255, 0, 255]))
        scene.add_geometry(mesh, geom_name=f"part{index}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(export_glb(scene, include_normals=True))
    return path


def locked(tmp_path: Path, materials: str = locks.MESHKIT) -> tuple[Path, Path]:
    """A fork with a box.dae, its box.glb, and a lock recording the GLB as written."""
    fork = tmp_path / "src" / "fork"
    source = fork / "meshes" / "box.dae"
    source.parent.mkdir(parents=True)
    source.write_text("<COLLADA/>", encoding="utf-8")
    glb = write_box(source.with_suffix(".glb"))
    lock = locks.Lock(fork / locks.LOCK_NAME)
    from meshkit.external import glb_stats
    lock.put(glb, dict(locks.entry(
        source=source, lock=lock, source_sha256=sha256(source), sha256=sha256(glb),
        normals="smoothed", smooth_angle=30.0, geometry=glb_geometry(glb),
        normal_deviation=glb_stats(glb)["normal_deviation"], meshkit="test"),
        materials=materials))
    lock.save()
    return source, glb


# ------------------------------------------------------------------ the digest

def test_the_digest_ignores_what_colouring_changes():
    tri = BOX.vertices[BOX.faces].astype(np.float32)
    digest = _triangle_set_digest(tri)
    shuffled = tri[np.random.default_rng(1).permutation(len(tri))]
    assert _triangle_set_digest(shuffled) == digest
    assert _triangle_set_digest(np.roll(tri, 1, axis=1)) == digest        # turned, same winding
    negative_zero = np.where(tri == 0, np.float32(-0.0), tri)
    assert _triangle_set_digest(negative_zero) == digest


def test_the_digest_sees_any_change_to_a_triangle():
    tri = BOX.vertices[BOX.faces].astype(np.float32)
    digest = _triangle_set_digest(tri)
    moved = tri.copy()
    moved[3, 1, 0] = np.nextafter(moved[3, 1, 0], np.float32(1))         # one float32 step
    assert _triangle_set_digest(moved) != digest
    flipped = tri.copy()
    flipped[0] = flipped[0, ::-1]
    assert _triangle_set_digest(flipped) != digest
    assert _triangle_set_digest(tri[1:]) != digest
    assert _triangle_set_digest(np.concatenate([tri, tri[:1]])) != digest   # a doubled face


def test_a_triangle_with_two_corners_alike_has_one_digest():
    a, b = [0.0, 0.0, 0.0], [1.0, 0.0, 0.0]
    one = np.array([[a, a, b]], dtype=np.float32)
    assert (_triangle_set_digest(one) == _triangle_set_digest(np.roll(one, 1, axis=1))
            == _triangle_set_digest(np.roll(one, 2, axis=1)))


def test_a_glb_repainted_and_reordered_has_the_same_geometry(tmp_path):
    original = glb_geometry(write_box(tmp_path / "a.glb"))
    repainted = glb_geometry(write_box(tmp_path / "b.glb", parts=3,
                                       order=np.arange(len(BOX.faces))[::-1], turn=2))
    assert repainted["digest"] == original["digest"]
    assert repainted["triangles"] == original["triangles"]
    assert repainted["area"] == pytest.approx(original["area"])   # summed in another order
    assert glb_geometry(write_box(tmp_path / "c.glb", move=1e-6))["digest"] != original["digest"]


# -------------------------------------------------------------------- the lock

def test_the_lock_lives_at_the_fork_root_or_its_mirror(tmp_path):
    root = tmp_path / "catalog"
    source = root / "src" / "fork" / "meshes" / "a.dae"
    assert locks.lock_dir(root, source, source.with_suffix(".glb"), None) == root / "src" / "fork"
    out = tmp_path / "out"
    assert locks.lock_dir(root, source, out / "x.glb", out) == out / "src" / "fork"
    elsewhere = tmp_path / "loose" / "a.dae"
    assert locks.lock_dir(root, elsewhere, elsewhere.with_suffix(".glb"), None) == elsewhere.parent


def test_the_lock_is_read_back_as_written(tmp_path):
    source, glb = locked(tmp_path)
    lock = locks.Lock.load(glb.parents[1])
    (key,) = lock.entries
    assert key == "meshes/box.glb"
    assert lock.get(glb)["source"] == "meshes/box.dae"
    assert lock.source_of(lock.get(glb)) == source
    assert locks.find(glb)[1]["sha256"] == sha256(glb)
    text = lock.path.read_text(encoding="utf-8")
    assert text.endswith("}\n") and "\r" not in text


def test_a_lock_of_another_schema_is_refused(tmp_path):
    (tmp_path / locks.LOCK_NAME).write_text(json.dumps({"schema": 99, "meshes": {}}))
    with pytest.raises(locks.LockError, match="schema 99"):
        locks.Lock.load(tmp_path)


# ---------------------------------------------------------------------- verify

def test_an_untouched_glb_is_unchanged(tmp_path):
    _, glb = locked(tmp_path)
    (result,) = verify([glb])
    assert result.status == "unchanged" and result.materials == locks.MESHKIT


def test_a_recoloured_glb_passes_and_is_recorded_as_yours(tmp_path):
    _, glb = locked(tmp_path)
    write_box(glb, parts=2, turn=1)
    (result,) = verify([glb])
    assert result.status == "verified", result.problems
    entry = locks.find(glb)[1]
    assert entry["materials"] == locks.USER and entry["sha256"] == sha256(glb)


def test_no_record_checks_and_writes_nothing(tmp_path):
    _, glb = locked(tmp_path)
    before = (glb.parents[1] / locks.LOCK_NAME).read_bytes()
    write_box(glb, parts=2)
    (result,) = verify([glb], record=False)
    assert result.status == "verified"
    assert (glb.parents[1] / locks.LOCK_NAME).read_bytes() == before


@pytest.mark.parametrize("change, expect", [
    (dict(move=1e-5), "geometry: not the triangles"),
    (dict(move=0.05), "aabb_max moved"),
    (dict(flat_normals=False), "shading:"),
])
def test_a_change_beyond_colour_fails_and_records_nothing(tmp_path, change, expect):
    _, glb = locked(tmp_path)
    before = (glb.parents[1] / locks.LOCK_NAME).read_bytes()
    write_box(glb, parts=2, **change)
    (result,) = verify([glb])
    assert result.status == "failed"
    assert any(expect in p for p in result.problems), result.problems
    assert (glb.parents[1] / locks.LOCK_NAME).read_bytes() == before


def test_a_glb_no_lock_records_fails(tmp_path):
    (result,) = verify([write_box(tmp_path / "loose.glb")])
    assert result.status == "failed" and "convert it first" in result.problems[0]


def test_a_changed_source_is_noted(tmp_path):
    source, glb = locked(tmp_path)
    source.write_text("<COLLADA>upstream moved on</COLLADA>", encoding="utf-8")
    (result,) = verify([glb])
    assert result.status == "unchanged"
    assert any("has changed since it was converted" in n for n in result.notes)


# --------------------------------------------------------------------- convert

def no_blender(monkeypatch):
    """Fail the test if convert reaches the Blender job."""
    def refuse(*args, **kwargs):
        raise AssertionError("convert ran Blender for a GLB it should have kept")
    monkeypatch.setattr(convert_module, "run_script", refuse)


def run(source: Path, tmp_path: Path, **kwargs) -> dict:
    (target,) = plan([source], tmp_path, None)
    (item,) = convert([target], BLENDER, report_path=tmp_path / "r.json",
                      progress=lambda _: None, **kwargs)["items"]
    return item


def test_force_keeps_a_glb_you_coloured(tmp_path, monkeypatch):
    source, glb = locked(tmp_path, materials=locks.USER)
    no_blender(monkeypatch)
    before = glb.read_bytes()
    item = run(source, tmp_path, force=True)
    assert item["status"] == "kept" and "coloured by hand" in item["reason"]
    assert "source has changed" not in item["reason"]
    assert glb.read_bytes() == before

    source.write_text("<COLLADA>upstream moved on</COLLADA>", encoding="utf-8")
    item = run(source, tmp_path, force=True)
    assert item["status"] == "kept" and "source has changed" in item["reason"]


def test_force_keeps_a_change_not_yet_recorded(tmp_path, monkeypatch):
    source, glb = locked(tmp_path)
    write_box(glb, parts=2)                    # coloured, verify not yet run
    no_blender(monkeypatch)
    item = run(source, tmp_path, force=True)
    assert item["status"] == "kept" and "meshkit verify it" in item["reason"]


def test_force_replaces_a_glb_as_meshkit_wrote_it(tmp_path, monkeypatch):
    source, glb = locked(tmp_path)
    ran = []

    def fake_run(blender, script, args, **kwargs):
        ran.append(source)
        return 1                               # no results: the item fails, untouched
    monkeypatch.setattr(convert_module, "run_script", fake_run)
    item = run(source, tmp_path, force=True)
    assert ran and item["status"] == "failed"


def test_an_unreadable_lock_keeps_every_glb_it_may_record(tmp_path, monkeypatch):
    source, glb = locked(tmp_path)
    (glb.parents[1] / locks.LOCK_NAME).write_text("{ not json", encoding="utf-8")
    no_blender(monkeypatch)
    item = run(source, tmp_path, force=True)
    assert item["status"] == "failed" and "lock cannot be read" in item["reason"]
