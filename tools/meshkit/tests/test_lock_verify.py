"""The lock, ``verify``, and convert's respect for both: no Blender needed.

The GLBs here are a box written by trimesh, one vertex per corner per face, so
every corner normal is its face's: what smoothing at 30 degrees makes of a box.
"""

import json
import os
import subprocess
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
from meshkit import verify as verify_module
from meshkit.cli import main
from meshkit.verify import EditError, edit, verify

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


@pytest.mark.parametrize("entry, expect", [
    ("not a table", "not a table"),
    ({"source": "a.dae", "source_sha256": "s", "sha256": "g", "materials": "user"},
     "geometry is None"),
    ({"source": "a.dae", "source_sha256": "s", "sha256": "g", "materials": "theirs",
      "geometry": {"digest": "d"}}, "materials is 'theirs'"),
    ({"source": "a.dae", "source_sha256": "s", "sha256": 1, "materials": "user",
      "geometry": {"digest": "d"}}, "sha256 is 1"),
    ({"source": "a.dae", "source_sha256": "s", "sha256": "g", "materials": "user",
      "geometry": {"digest": "d"}, "normal_deviation": [1.0, "x", 3.0]},
     "normal_deviation is"),
    ({"source": "a.dae", "source_sha256": "s", "sha256": "g", "materials": "user",
      "geometry": {"digest": "d"}, "smooth_angle": True}, "smooth_angle is True"),
    ({"source": "a.dae", "source_sha256": "s", "sha256": "g", "materials": "user",
      "geometry": {"digest": "d"}, "weighted_normals": "30"}, "weighted_normals is '30'"),
    # Past any float: math.isfinite raises, and that must be this refusal.
    ({"source": "a.dae", "source_sha256": "s", "sha256": "g", "materials": "user",
      "geometry": {"digest": "d"}, "smooth_angle": 10 ** 400}, "smooth_angle is 1000"),
])
def test_a_malformed_entry_is_refused(tmp_path, entry, expect):
    (tmp_path / locks.LOCK_NAME).write_text(json.dumps(
        {"schema": locks.SCHEMA, "meshes": {"a.glb": entry}}))
    with pytest.raises(locks.LockError, match=expect):
        locks.Lock.load(tmp_path)


def test_a_lock_that_is_not_a_file_is_not_no_lock(tmp_path, monkeypatch):
    source, glb = locked(tmp_path)
    lock_path = glb.parents[1] / locks.LOCK_NAME
    lock_path.unlink()
    lock_path.mkdir()
    with pytest.raises(locks.LockError, match="not a regular file"):
        locks.Lock.load(lock_path.parent)
    no_blender(monkeypatch)
    item = run(source, tmp_path, force=True)
    assert item["status"] == "failed" and "lock cannot be read" in item["reason"]


def test_saving_keeps_what_another_wrote_meanwhile(tmp_path):
    _, glb = locked(tmp_path)
    first, second = locks.Lock.load(glb.parents[1]), locks.Lock.load(glb.parents[1])
    entry = first.get(glb)
    first.put(glb, dict(entry, materials=locks.USER))
    first.save()
    other = glb.with_name("other.glb")
    second.put(other, dict(entry, source="meshes/other.dae"))
    second.save()                    # read before first saved; must not undo it
    final = locks.Lock.load(glb.parents[1])
    assert final.get(glb)["materials"] == locks.USER
    assert final.get(other)["source"] == "meshes/other.dae"


def test_a_save_waits_for_another_and_says_so_when_it_does_not_finish(tmp_path, monkeypatch):
    _, glb = locked(tmp_path)
    lock = locks.Lock.load(glb.parents[1])
    marker = lock.path.with_name(locks.LOCK_NAME + ".writing")
    marker.write_text("")                          # another meshkit, mid-save
    monkeypatch.setattr(locks, "WAIT", 0.2)
    lock.put(glb, dict(lock.get(glb), materials=locks.USER))
    with pytest.raises(locks.LockError, match="delete"):
        lock.save()
    marker.unlink()
    lock.save()
    assert locks.find(glb)[1]["materials"] == locks.USER
    assert not marker.exists()


def test_a_lock_of_another_schema_is_refused(tmp_path):
    (tmp_path / locks.LOCK_NAME).write_text(json.dumps({"schema": 99, "meshes": {}}))
    with pytest.raises(locks.LockError, match="schema 99"):
        locks.Lock.load(tmp_path)


def test_a_lock_from_before_z_up_says_its_glbs_are_y_up(tmp_path):
    (tmp_path / locks.LOCK_NAME).write_text(json.dumps({"schema": 1, "meshes": {}}))
    with pytest.raises(locks.LockError, match="Y-up") as refused:
        locks.Lock.load(tmp_path)
    # In an order that can be followed: convert can do nothing while it exists,
    # and once it is gone nothing says which GLBs were coloured.
    message = str(refused.value)
    assert message.index('"user"') < message.index("delete this lock")         < message.index("convert --force")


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


def write_wedge(path: Path, weighting: str) -> Path:
    """A wide face and a narrow one 20 degrees apart, smoothed across by ``weighting``,
    or left "flat"."""
    lean = np.radians(20)
    tri = np.array([[[0, 0, 0], [0, .1, 0], [-.1, 0, 0]],
                    [[0, .1, 0], [0, 0, 0], [.01 * np.cos(lean), 0, -.01 * np.sin(lean)]]])
    cross = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    face = cross / np.linalg.norm(cross, axis=1)[:, None]
    angles = np.array([[np.pi / 2, np.pi / 4], [np.pi / 2, np.arctan(.1)]])    # at a, at b
    pull = (np.stack([cross.sum(axis=0)] * 2) if weighting == "area"
            else angles[0][:, None] * face[0] + angles[1][:, None] * face[1])
    pull /= np.linalg.norm(pull, axis=1)[:, None]
    normals = np.repeat(face[:, None, :], 3, axis=1)
    if weighting != "flat":
        normals[0, 0] = normals[1, 1] = pull[0]
        normals[0, 1] = normals[1, 0] = pull[1]
    mesh = trimesh.Trimesh(tri.reshape(-1, 3), np.arange(6).reshape(-1, 3), process=False)
    mesh.vertex_normals = normals.reshape(-1, 3)
    path.write_bytes(export_glb(trimesh.Scene(mesh), include_normals=True))
    return path


def reshaded(tmp_path: Path) -> Path:
    """A GLB recorded as smoothed at 30 degrees, then shaded again, weighted by area."""
    _, glb = locked(tmp_path)
    write_wedge(glb, "angle")
    from meshkit.external import glb_stats
    lock = locks.Lock.load(glb.parents[1])
    lock.put(glb, dict(lock.get(glb), sha256=sha256(glb), geometry=glb_geometry(glb),
                       normal_deviation=glb_stats(glb)["normal_deviation"]))
    lock.save()
    return write_wedge(glb, "area")


def test_weighted_normals_fail_unless_named(tmp_path):
    glb = reshaded(tmp_path)
    (result,) = verify([glb])
    assert result.status == "failed"
    assert all(p.startswith("shading:") for p in result.problems), result.problems


def test_weighted_normals_named_are_recorded_and_held_to(tmp_path):
    glb = reshaded(tmp_path)
    (result,) = verify([glb], weighted_normals=30.0)
    assert result.status == "verified", result.problems
    entry = locks.find(glb)[1]
    assert entry["weighted_normals"] == 30.0 and entry["materials"] == locks.USER
    assert entry["smooth_angle"] == 30.0 and entry["normals"] == "smoothed"  # the conversion's
    (again,) = verify([glb])
    assert again.status == "unchanged"
    write_wedge(glb, "angle")                   # back to the conversion's: not what is recorded
    (result,) = verify([glb])
    assert result.status == "failed" and "weighting normals by area" in result.problems[0]


def test_the_wrong_weighted_angle_fails_and_records_nothing(tmp_path):
    glb = reshaded(tmp_path)
    before = (glb.parents[1] / locks.LOCK_NAME).read_bytes()
    (result,) = verify([glb], weighted_normals=10.0)
    assert result.status == "failed"
    assert (glb.parents[1] / locks.LOCK_NAME).read_bytes() == before


def test_a_recorded_weighted_angle_is_replaced_only_when_asked(tmp_path):
    glb = reshaded(tmp_path)                    # its one edge turns 20 degrees
    assert verify([glb], weighted_normals=30.0)[0].status == "verified"
    before = (glb.parents[1] / locks.LOCK_NAME).read_bytes()
    assert verify([glb], weighted_normals=30.0)[0].status == "unchanged"
    (result,) = verify([glb], weighted_normals=25.0)            # it would pass there too
    assert result.status == "failed" and "--replace-angle" in result.problems[0]
    assert (glb.parents[1] / locks.LOCK_NAME).read_bytes() == before
    (result,) = verify([glb], weighted_normals=10.0, replace_angle=True)
    assert result.status == "failed" and "shading:" in result.problems[0]
    (result,) = verify([glb], weighted_normals=25.0, replace_angle=True)
    assert result.status == "verified", result.problems
    assert locks.find(glb)[1]["weighted_normals"] == 25.0


def test_replace_angle_needs_an_angle(tmp_path):
    from meshkit.cli import main
    with pytest.raises(SystemExit, match="goes with --weighted-normals"):
        main(["verify", str(reshaded(tmp_path)), "--replace-angle"])


def test_flat_normals_are_not_weighted_ones(tmp_path):
    """The conversion's spread is not compared here: the rule alone has to refuse them."""
    glb = write_wedge(reshaded(tmp_path), "flat")
    (result,) = verify([glb], weighted_normals=30.0)
    assert result.status == "failed" and "weighting normals by area" in result.problems[0]


def test_naming_weighted_normals_checks_a_glb_the_hash_would_pass(tmp_path):
    glb = reshaded(tmp_path)
    write_wedge(glb, "angle")                   # byte for byte as recorded: smoothed
    (result,) = verify([glb], weighted_normals=30.0)
    assert result.status == "failed" and "shading:" in result.problems[0]


def test_weighted_normals_do_not_excuse_geometry(tmp_path):
    _, glb = locked(tmp_path)
    write_box(glb, move=1e-5)
    (result,) = verify([glb], weighted_normals=30.0)
    assert any("geometry: not the triangles" in p for p in result.problems), result.problems


def test_a_glb_no_lock_records_fails(tmp_path):
    (result,) = verify([write_box(tmp_path / "loose.glb")])
    assert result.status == "failed" and "convert it first" in result.problems[0]


def test_a_changed_source_is_noted(tmp_path):
    source, glb = locked(tmp_path)
    source.write_text("<COLLADA>upstream moved on</COLLADA>", encoding="utf-8")
    (result,) = verify([glb])
    assert result.status == "unchanged"
    assert any("has changed since it was converted" in n for n in result.notes)


LF_DAE = b"<COLLADA>\n  <asset/>\n</COLLADA>\n"
CRLF_DAE = LF_DAE.replace(b"\n", b"\r\n")


def test_the_source_hash_is_the_same_on_every_checkout(tmp_path):
    lf, crlf = tmp_path / "lf.dae", tmp_path / "crlf.dae"
    lf.write_bytes(LF_DAE)
    crlf.write_bytes(CRLF_DAE)
    assert convert_module.source_sha256(lf) == convert_module.source_sha256(crlf) == sha256(lf)


@pytest.mark.parametrize("recorded_from, checked_out", [
    (CRLF_DAE, LF_DAE),   # a lock written on Windows (autocrlf), read on Linux (#71)
    (LF_DAE, CRLF_DAE),   # a lock written on Linux, read on Windows
])
def test_a_source_checked_out_with_other_line_endings_is_unchanged(tmp_path, recorded_from,
                                                                   checked_out):
    """A lock from before the hash folded line endings holds the raw bytes' hash."""
    source, glb = locked(tmp_path)
    lock = locks.Lock.load(source.parents[1])
    source.write_bytes(recorded_from)
    entry = dict(lock.get(glb), source_sha256=sha256(source))
    lock.put(glb, entry)
    lock.save()
    source.write_bytes(checked_out)
    (result,) = verify([glb])
    assert result.status == "unchanged"
    assert not any("has changed" in n for n in result.notes), result.notes
    assert convert_module.source_unchanged(source, entry["source_sha256"])


def binary_stl(x: float) -> bytes:
    """A one-triangle binary STL whose first vertex has ``x``."""
    import struct
    return (b"\0" * 80 + struct.pack("<I", 1) + struct.pack("<3f", 0, 0, 1)
            + struct.pack("<9f", x, 0, 0, 1, 0, 0, 0, 1, 0) + b"\0\0")


def test_a_binary_stl_is_hashed_as_it_is(tmp_path):
    """Its CR and LF bytes are coordinates, which git never converts: folding them
    would let an edit pass for the recorded mesh (#71)."""
    import struct
    before = binary_stl(struct.unpack("<f", b"\x0d\x0a\x0a\x3f")[0])
    after = binary_stl(struct.unpack("<f", b"\x0a\x0d\x0a\x3f")[0])
    assert before.replace(b"\r\n", b"\n") == after.replace(b"\r\n", b"\n")
    source = tmp_path / "link.stl"
    source.write_bytes(before)
    recorded = convert_module.source_sha256(source)
    assert recorded == sha256(source)
    source.write_bytes(after)
    assert not convert_module.source_unchanged(source, recorded)


@pytest.mark.parametrize("split", [(1 << 20) - 1, 1 << 20, (1 << 20) + 1])
def test_the_streamed_hashes_are_the_whole_files(tmp_path, split):
    """Read a chunk at a time, with a CRLF split across a chunk's end, they are what
    folding the whole file gives."""
    data = bytearray(b"x" * ((2 << 20) + 7))
    data[split - 1:split + 1] = b"\r\n"
    data[100:102] = b"\r\n"
    data[-1:] = b"\r"
    data = bytes(data)
    source = tmp_path / "big.dae"
    source.write_bytes(data)
    lf = data.replace(b"\r\n", b"\n")
    hashes = convert_module._source_hashes(source)
    import hashlib
    assert hashes.raw == hashlib.sha256(data).hexdigest()
    assert hashes.lf == hashlib.sha256(lf).hexdigest()
    assert hashes.crlf == hashlib.sha256(lf.replace(b"\n", b"\r\n")).hexdigest()
    assert hashes.text


def test_a_changed_source_with_other_line_endings_is_still_changed(tmp_path):
    source = tmp_path / "a.dae"
    source.write_bytes(CRLF_DAE)
    recorded = sha256(source)
    source.write_bytes(LF_DAE.replace(b"asset", b"moved"))
    assert not convert_module.source_unchanged(source, recorded)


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


def unreadable(monkeypatch, module, path: Path) -> None:
    """Hashing ``path`` in ``module`` fails as a file held open by another program does:
    ``sha256``, and the source hashers where the module has them."""
    def failing(real):
        def fake(candidate, *rest):
            if Path(candidate).resolve() == path.resolve():
                raise PermissionError(13, "Permission denied")
            return real(candidate, *rest)
        return fake
    for name in ("sha256", "source_sha256", "source_unchanged"):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, failing(getattr(module, name)))


@pytest.mark.parametrize("materials, which", [(locks.USER, "source"),
                                              (locks.MESHKIT, "glb")])
def test_a_file_convert_cannot_read_keeps_the_glb(tmp_path, monkeypatch, materials, which):
    source, glb = locked(tmp_path, materials)
    before = glb.read_bytes()
    no_blender(monkeypatch)
    unreadable(monkeypatch, convert_module, source if which == "source" else glb)
    item = run(source, tmp_path, force=True)
    assert item["status"] == "kept" and "Permission denied" in item["reason"]
    assert glb.read_bytes() == before


def fake_conversion(monkeypatch, tmp_path: Path, made: Path) -> None:
    """Stand in for the Blender job and the gate: every job yields ``made``, and passes."""
    def fake_run(blender, script, args, **kwargs):
        jobs = json.loads(Path(args[args.index("--jobs") + 1]).read_text(encoding="utf-8"))
        for job in jobs:
            Path(job["staged"]).write_bytes(made.read_bytes())
        results = [dict(job, ok=True, normals="smoothed", smooth_angle=30.0) for job in jobs]
        Path(args[args.index("--results") + 1]).write_text(
            json.dumps({"environment": {}, "results": results}), encoding="utf-8")
        return 0
    monkeypatch.setattr(convert_module, "run_script", fake_run)
    monkeypatch.setattr(convert_module, "_judge", lambda result, tolerance: (
        [], {"geometry": glb_geometry(Path(result["staged"])), "normal_deviation": [0, 0, 0]}))


def test_force_replaces_a_glb_as_meshkit_wrote_it(tmp_path, monkeypatch):
    source, glb = locked(tmp_path)
    made = write_box(tmp_path / "made" / "new.glb", move=0.01)   # what Blender makes now
    fake_conversion(monkeypatch, tmp_path, made)

    item = run(source, tmp_path, force=True)
    assert item["status"] == "converted", item["reason"]
    assert glb.read_bytes() == made.read_bytes()
    entry = locks.find(glb)[1]
    assert entry["sha256"] == sha256(glb) and entry["materials"] == locks.MESHKIT
    assert entry["geometry"]["digest"] == glb_geometry(made)["digest"]


def test_a_lock_that_cannot_be_written_is_reported_not_raised(tmp_path, monkeypatch):
    source, glb = locked(tmp_path)
    made = write_box(tmp_path / "made" / "new.glb", move=0.01)
    fake_conversion(monkeypatch, tmp_path, made)

    def refuse(self):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(locks.Lock, "save", refuse)
    (target,) = plan([source], tmp_path, None)
    report = convert([target], BLENDER, report_path=tmp_path / "r.json", force=True,
                     progress=lambda _: None)
    (item,) = report["items"]
    assert item["status"] == "converted" and "not recorded in the lock" in item["reason"]
    assert "still records the GLB this one replaced" in item["reason"]
    assert item["lock"] is None
    assert "No space left" in report["lock_errors"][0]


def test_a_failed_save_relabels_only_its_unsaved_conversions(tmp_path, monkeypatch):
    coloured_source, coloured = locked(tmp_path, materials=locks.USER)
    new_source = coloured_source.with_name("new.dae")
    new_source.write_text("<COLLADA/>", encoding="utf-8")
    fake_conversion(monkeypatch, tmp_path, write_box(tmp_path / "made" / "new.glb"))

    def refuse(self):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(locks.Lock, "save", refuse)
    report = convert(plan([coloured_source, new_source], tmp_path, None), BLENDER,
                     report_path=tmp_path / "r.json", force=True, progress=lambda _: None)
    by_name = {Path(i["source"]).name: i for i in report["items"]}
    assert by_name["box.dae"]["status"] == "kept"
    assert "coloured by hand" in by_name["box.dae"]["reason"]
    assert by_name["new.dae"]["status"] == "converted"
    assert "has no entry for it" in by_name["new.dae"]["reason"]


def test_an_unreadable_lock_keeps_every_glb_it_may_record(tmp_path, monkeypatch):
    source, glb = locked(tmp_path)
    (glb.parents[1] / locks.LOCK_NAME).write_text("{ not json", encoding="utf-8")
    no_blender(monkeypatch)
    item = run(source, tmp_path, force=True)
    assert item["status"] == "failed" and "lock cannot be read" in item["reason"]


# ------------------------------------------------------------------------ edit

def fake_blender(monkeypatch, export, *, meanwhile=None):
    """Stand in for edit's two Blender runs: the export writes what ``export(path)`` does,
    and ``meanwhile()`` runs as if during the window."""
    def fake_run(blender, script, args, *, log_path, **kwargs):
        if "--glb" in args:
            Path(args[args.index("--save") + 1]).write_bytes(b"blend")
            return 0
        export(Path(args[args.index("--export") + 1]))
        if meanwhile:
            meanwhile()
        return 0
    monkeypatch.setattr(verify_module, "run_script", fake_run)


def test_edit_puts_a_recoloured_glb_back_and_records_it(tmp_path, monkeypatch):
    _, glb = locked(tmp_path)
    fake_blender(monkeypatch, lambda path: write_box(path, parts=3))
    result = edit(glb, BLENDER, workdir=tmp_path / "work", script=tmp_path / "paint.py",
                  progress=lambda _: None)
    assert result.status == "verified" and result.materials == locks.USER
    assert glb.read_bytes() == (tmp_path / "work" / "box.edited.glb").read_bytes()
    assert locks.find(glb)[1]["sha256"] == sha256(glb)


def test_edit_in_the_glbs_own_directory_exports_beside_it(tmp_path, monkeypatch):
    # An export that fails the check: had it been written to the GLB's own
    # name, the GLB would now be it.
    _, glb = locked(tmp_path)
    before = glb.read_bytes()
    fake_blender(monkeypatch, lambda path: write_box(path, parts=2, move=0.01))
    result = edit(glb, BLENDER, workdir=glb.parent, script=tmp_path / "x.py",
                  progress=lambda _: None)
    assert result.status == "failed"
    assert glb.read_bytes() == before


def test_edit_leaves_a_glb_that_changed_while_blender_was_open(tmp_path, monkeypatch):
    _, glb = locked(tmp_path)
    lock_before = (glb.parents[1] / locks.LOCK_NAME).read_bytes()
    fake_blender(monkeypatch, lambda path: write_box(path, parts=2),
                 meanwhile=lambda: write_box(glb, parts=3))
    result = edit(glb, BLENDER, workdir=tmp_path / "work", script=tmp_path / "x.py",
                  progress=lambda _: None)
    assert result.status == "failed" and "changed while it was open" in result.problems[0]
    assert glb.read_bytes() == write_box(tmp_path / "third.glb", parts=3).read_bytes()
    assert (glb.parents[1] / locks.LOCK_NAME).read_bytes() == lock_before


def test_edit_that_cannot_write_the_glb_takes_its_record_back(tmp_path, monkeypatch):
    _, glb = locked(tmp_path)
    before = locks.find(glb)[1]
    fake_blender(monkeypatch, lambda path: write_box(path, parts=2))

    def refuse(staged, output):
        raise OSError(13, "Permission denied")
    monkeypatch.setattr(verify_module, "_publish", refuse)
    with pytest.raises(EditError, match="could not be written"):
        edit(glb, BLENDER, workdir=tmp_path / "work", script=tmp_path / "x.py",
             progress=lambda _: None)
    assert locks.find(glb)[1] == before


def test_edit_interrupted_while_writing_the_glb_takes_its_record_back(tmp_path, monkeypatch):
    _, glb = locked(tmp_path)
    before = locks.find(glb)[1]
    fake_blender(monkeypatch, lambda path: write_box(path, parts=2))

    def interrupted(staged, output):
        raise KeyboardInterrupt
    monkeypatch.setattr(verify_module, "_publish", interrupted)
    with pytest.raises(KeyboardInterrupt):
        edit(glb, BLENDER, workdir=tmp_path / "work", script=tmp_path / "x.py",
             progress=lambda _: None)
    assert locks.find(glb)[1] == before


def test_verify_that_cannot_record_fails_that_glb_and_goes_on(tmp_path, monkeypatch):
    _, glb = locked(tmp_path)
    write_box(glb, parts=2)

    def refuse(self):
        raise locks.LockError("the lock went away")
    monkeypatch.setattr(locks.Lock, "save", refuse)
    first, second = verify([glb, tmp_path / "missing.glb"])
    assert first.status == "failed" and "could not be recorded" in first.problems[0]
    assert second.status == "failed"


def test_verify_that_cannot_read_a_glb_fails_that_glb_and_goes_on(tmp_path, monkeypatch):
    _, glb = locked(tmp_path)
    other = write_box(tmp_path / "elsewhere" / "other.glb")
    real = verify_module.sha256

    def unreadable(path):
        if Path(path) == glb.resolve():
            raise PermissionError(13, "Permission denied")
        return real(path)
    monkeypatch.setattr(verify_module, "sha256", unreadable)
    first, second = verify([glb, other])
    assert first.status == "failed" and "Permission denied" in first.problems[0]
    assert second.status == "failed" and "convert it first" in second.problems[0]


def window(monkeypatch, *, code: int, save: Path | None = None):
    """Stand in for the Blender window: exits ``code``, having saved ``save`` or not."""
    def fake(command, **kwargs):
        if save is not None:
            save.write_bytes(b"coloured")
            stat = save.stat()
            os.utime(save, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10 ** 9))
        return subprocess.CompletedProcess(command, code)
    monkeypatch.setattr(verify_module.subprocess, "run", fake)


def test_edit_whose_window_failed_says_so(tmp_path, monkeypatch):
    _, glb = locked(tmp_path)
    fake_blender(monkeypatch, lambda path: write_box(path, parts=2))
    window(monkeypatch, code=1)
    with pytest.raises(EditError, match="exited 1 without saving"):
        edit(glb, BLENDER, workdir=tmp_path / "work", progress=lambda _: None)


def test_edit_whose_window_closed_unsaved_is_unchanged(tmp_path, monkeypatch):
    _, glb = locked(tmp_path)
    fake_blender(monkeypatch, lambda path: write_box(path, parts=2))
    window(monkeypatch, code=0)
    result = edit(glb, BLENDER, workdir=tmp_path / "work", progress=lambda _: None)
    assert result.status == "unchanged" and "not saved" in result.notes[0]


def test_edit_saved_before_blender_failed_is_checked_and_noted(tmp_path, monkeypatch):
    _, glb = locked(tmp_path)
    fake_blender(monkeypatch, lambda path: write_box(path, parts=2))
    window(monkeypatch, code=139, save=tmp_path / "work" / "box.blend")
    result = edit(glb, BLENDER, workdir=tmp_path / "work", progress=lambda _: None)
    assert result.status == "verified"
    assert "exited 139 after box.blend was saved" in result.notes[0]


def test_edit_that_blender_refused_says_why(tmp_path, monkeypatch):
    _, glb = locked(tmp_path)
    before = glb.read_bytes()

    def refuse(blender, script, args, *, log_path, **kwargs):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("Traceback (most recent call last):\nRuntimeError: meshkit: this "
                            "Blender's glTF export has no option(s) export_materials\n")
        return 3
    monkeypatch.setattr(verify_module, "run_script", refuse)
    with pytest.raises(EditError, match="has no option\\(s\\) export_materials"):
        edit(glb, BLENDER, workdir=tmp_path / "work", script=tmp_path / "x.py",
             progress=lambda _: None)
    assert glb.read_bytes() == before


def test_a_source_changed_while_converting_is_not_published(tmp_path, monkeypatch):
    source, glb = locked(tmp_path)
    before, lock_before = glb.read_bytes(), (glb.parents[1] / locks.LOCK_NAME).read_bytes()
    made = write_box(tmp_path / "made" / "new.glb", move=0.01)
    fake_conversion(monkeypatch, tmp_path, made)
    converting = convert_module.run_script

    def edited_meanwhile(*args, **kwargs):
        source.write_text("<COLLADA>edited</COLLADA>", encoding="utf-8")
        return converting(*args, **kwargs)
    monkeypatch.setattr(convert_module, "run_script", edited_meanwhile)
    item = run(source, tmp_path, force=True)
    assert item["status"] == "failed" and "source changed" in item["reason"]
    assert glb.read_bytes() == before
    assert (glb.parents[1] / locks.LOCK_NAME).read_bytes() == lock_before


# ------------------------------------------------------------------------- cli

def test_verify_with_nothing_to_verify_is_an_error():
    with pytest.raises(SystemExit) as exit_:
        main(["verify"])
    assert exit_.value.code != 0


@pytest.mark.parametrize("value", ["nan", "inf", "-1"])
def test_a_tolerance_must_be_a_finite_number_not_below_zero(value):
    with pytest.raises(SystemExit) as exit_:
        main(["verify", "--tolerance-normals", value, "x.glb"])
    assert exit_.value.code == 2


def _turned(box):
    """A box's measurements turned 90 degrees about X, as the old import turned a Y_UP file."""
    lo, hi = [[x, -z, y] for x, y, z in (box["aabb_min"], box["aabb_max"])]
    return dict(box, aabb_min=[min(a, b) for a, b in zip(lo, hi)],
                aabb_max=[max(a, b) for a, b in zip(lo, hi)])


def test_placement_problem_flags_a_y_up_dae_s_glb_turned_off_its_link(tmp_path):
    """Converted before kinema#187, a Y_UP file's GLB was turned off its link (#45);
    its bytes still match the lock, so only the source can show it."""
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from test_convert_blender import flat_box_dae
    from meshkit.external import dae_stats
    from meshkit.verify import placement_problem

    y_up, z_up, untagged = tmp_path / "y.dae", tmp_path / "z.dae", tmp_path / "none.dae"
    flat_box_dae(y_up, up_axis="Y_UP")
    flat_box_dae(z_up)
    flat_box_dae(untagged, up_axis="Y_UP")
    untagged.write_text(untagged.read_text(encoding="utf-8").replace(
        "<up_axis>Y_UP</up_axis>", ""), encoding="utf-8")
    right = dae_stats(y_up)
    assert placement_problem(y_up, right) is None
    problem = placement_problem(y_up, _turned(right))
    assert problem.startswith("placement: not where RViz and Gazebo put y.dae, which declares "
                              "Y_UP: aabb_min moved")
    assert problem.endswith("convert it again with --force")
    assert placement_problem(y_up, _turned(right), coloured=True).endswith(
        "delete it, convert it again and colour the new one")
    assert placement_problem(untagged, _turned(right)).startswith("placement:")   # COLLADA's default
    assert placement_problem(z_up, _turned(right)) is None    # never turned: not read
    assert placement_problem(tmp_path / "x.stl", _turned(right)) is None


def _turned_box_glb(tmp_path, *, materials=locks.MESHKIT):
    """A Y_UP box .dae, and a GLB of it turned 90 degrees about X -- as the importer
    before kinema#187 made it -- locked as a conversion that passed."""
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from test_convert_blender import flat_box_dae
    from meshkit.external import dae_stats

    fork = tmp_path / "fork"
    dae = fork / "meshes" / "box.dae"
    dae.parent.mkdir(parents=True)
    flat_box_dae(dae, up_axis="Y_UP")
    read = dae_stats(dae)
    turned = _turned(read)
    box = trimesh.creation.box(bounds=[turned["aabb_min"], turned["aabb_max"]])
    glb = dae.with_suffix(".glb")
    glb.write_bytes(box.export(file_type="glb"))
    lock = locks.Lock(fork / locks.LOCK_NAME)
    record = locks.entry(source=dae, lock=lock, source_sha256=sha256(dae), sha256=sha256(glb),
                         normals="kept", smooth_angle=None, geometry=glb_geometry(glb),
                         normal_deviation=None, meshkit="test")
    lock.put(glb, dict(record, materials=materials))
    lock.save()
    return glb


def test_verify_fails_a_turned_glb_that_matches_its_lock(tmp_path):
    glb = _turned_box_glb(tmp_path)
    (result,) = verify([glb], record=False)
    assert result.status == "failed"
    assert any(p.startswith("placement: not where RViz and Gazebo put box.dae, which declares "
                            "Y_UP") for p in result.problems), result.problems


def test_edit_will_not_colour_a_turned_glb(tmp_path, monkeypatch):
    """It would only become yours, which convert keeps and verify then fails."""
    glb = _turned_box_glb(tmp_path)
    before = glb.read_bytes()
    with pytest.raises(EditError, match="placement: not where RViz"):
        edit(glb, BLENDER, workdir=tmp_path / "work", script=tmp_path / "paint.py",
             progress=lambda _: None)
    assert glb.read_bytes() == before


def test_placement_holds_bounds_tightly_and_the_centroid_loosely():
    """pycollada and Blender triangulate a non-planar polygon differently: the
    centroid moves by up to 3.4e-4 of the diagonal, the bounds not at all."""
    from meshkit.gate import placement
    file = {"aabb_min": [0.0, 0.0, 0.0], "aabb_max": [1.0, 0.0, 0.0], "centroid": [0.5, 0, 0]}
    assert placement(file, dict(file, centroid=[0.5004, 0, 0])) == []
    assert [p[:16] for p in placement(file, dict(file, centroid=[0.502, 0, 0]))] == [
        "centroid moved b"]
    assert [p[:16] for p in placement(file, dict(file, aabb_max=[1.0001, 0, 0]))] == [
        "aabb_max moved b"]


def test_placement_fails_a_box_it_cannot_measure():
    from meshkit.gate import placement
    nan = float("nan")
    empty = {"aabb_min": [0.0, 0.0, 0.0], "aabb_max": [0.0, 0.0, 0.0], "centroid": [0, 0, 0]}
    assert placement(empty, empty) == ["the .dae's bounding box is empty or not a number"]
    unknown = dict(empty, aabb_max=[nan, 1.0, 1.0])
    assert placement(unknown, unknown) == ["the .dae's bounding box is empty or not a number"]
    box = {"aabb_min": [0.0, 0.0, 0.0], "aabb_max": [1.0, 1.0, 1.0], "centroid": [0.5] * 3}
    assert [p[:8] for p in placement(box, dict(box, centroid=[nan, 0.5, 0.5]))] == ["centroid"]


def test_compare_fails_what_it_cannot_measure():
    from meshkit.gate import compare
    nan = float("nan")
    box = {"triangles": 12, "area": 6.0, "aabb_min": [0.0, 0.0, 0.0],
           "aabb_max": [1.0, 1.0, 1.0], "centroid": [0.5] * 3}
    assert compare(box, box) == []
    assert [p[:24] for p in compare(box, dict(box, area=nan))] == ["surface area is not a nu"]
    assert compare(dict(box, aabb_max=[nan, 1.0, 1.0]), box) == [
        "source bounding box is empty or not a number"]
    assert [p[:8] for p in compare(box, dict(box, centroid=[nan, 0.5, 0.5]))] == ["centroid"]


def test_verify_advises_deleting_a_turned_glb_changed_since_it_was_recorded(tmp_path):
    """convert --force keeps a GLB whose bytes are not the lock's: re-running it
    would change nothing."""
    glb = _turned_box_glb(tmp_path)
    glb.write_bytes(glb.read_bytes() + b"\0" * 4)     # recoloured outside meshkit, say
    (result,) = verify([glb], record=False)
    (placed,) = [p for p in result.problems if p.startswith("placement:")]
    assert placed.endswith("delete it, convert it again and colour the new one")


def test_placement_after_a_weld_that_dropped_faces_holds_the_bounds_alone():
    """A doubled face's copy takes its area, so the centroid, with it."""
    from meshkit.gate import placement
    file = {"aabb_min": [0.0, 0.0, 0.0], "aabb_max": [1.0, 0.0, 0.0], "centroid": [0.5, 0, 0]}
    welded = dict(file, centroid=[0.7, 0, 0])
    assert [p[:8] for p in placement(file, welded)] == ["centroid"]
    assert placement(file, welded, centroid=False) == []
    assert [p[:8] for p in placement(file, dict(welded, aabb_max=[1.1, 0, 0]),
                                     centroid=False)] == ["aabb_max"]
