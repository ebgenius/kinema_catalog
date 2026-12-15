"""convert()'s bookkeeping, with a stand-in for the Blender job: no Blender needed."""

import json
import sys
from pathlib import Path

import pytest

from meshkit import convert as convert_module
from meshkit.blender import TIMED_OUT, Blender
from meshkit.convert import Target, convert, plan

BLENDER = Blender(Path("blender"), (5, 2, 0), "Blender 5.2.0", "test")
STATS = {"triangles": 12, "area": 1.0, "centroid": [0.0, 0.0, 0.0],
         "aabb_min": [-1.0, -1.0, -1.0], "aabb_max": [1.0, 1.0, 1.0]}
# What the stand-in GLBs fingerprint as: they are a few bytes, not a GLB.
GEOMETRY = dict(STATS, digest="stand-in")


@pytest.fixture(autouse=True)
def stand_in_fingerprint(monkeypatch):
    """The GLB sits where the test's stand-in trimesh reading of it says."""
    def fingerprint(path):
        read = convert_module.glb_stats(path)
        return dict(GEOMETRY, **{key: read[key] for key in ("centroid", "aabb_min", "aabb_max")
                                 if key in read})
    monkeypatch.setattr(convert_module, "glb_geometry", fingerprint)


def source(root: Path, name: str) -> Path:
    path = root / "src" / "fork" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("<COLLADA/>", encoding="utf-8")
    return path


def fake_job(monkeypatch, result):
    """Stand in for the Blender job: ``result(job)`` is what it reports for each job."""
    def run_script(blender, script, args, *, log_path, **_):
        jobs = json.loads(Path(args[args.index("--jobs") + 1]).read_text(encoding="utf-8"))
        for job in jobs:
            Path(job["staged"]).write_bytes(b"glb")
        payload = {"environment": {}, "results": [result(job) for job in jobs]}
        Path(args[args.index("--results") + 1]).write_text(json.dumps(payload), encoding="utf-8")
        return 0
    monkeypatch.setattr(convert_module, "run_script", run_script)


def run(targets, tmp_path):
    return convert(targets, BLENDER, report_path=tmp_path / "report.json",
                   progress=lambda _: None)


def test_two_sources_of_one_glb_are_both_refused(tmp_path, monkeypatch):
    root = tmp_path / "catalog"
    dae, stl, other = source(root, "part.dae"), source(root, "part.stl"), source(root, "arm.dae")
    seen = []

    def result(job):
        seen.append(Path(job["source"]).name)
        return {"id": job["id"], "ok": False, "error": "stand-in"}
    fake_job(monkeypatch, result)

    report = run(plan([dae, stl, other], root, None), tmp_path)

    assert seen == ["arm.dae"], "neither part may reach Blender"
    by_name = {Path(i["source"]).name: i for i in report["items"]}
    assert by_name["part.dae"]["status"] == by_name["part.stl"]["status"] == "failed"
    assert str(stl) in by_name["part.dae"]["reason"]
    assert str(dae) in by_name["part.stl"]["reason"]
    assert not (root / "src" / "fork" / "part.glb").exists()


def test_dropped_export_options_and_traceback_reach_the_report(tmp_path, monkeypatch):
    # An export option this Blender does not have (renamed, say) moves every
    # mesh; the report has to say which option went, not only that it failed.
    moved = dict(STATS, centroid=[0.0, 0.5, 0.0])
    fake_job(monkeypatch, lambda job: dict(
        job, ok=True, source_stats=STATS, roundtrip_stats=moved,
        dropped_export_options=["export_yup"], traceback=None))
    (item,) = run(plan([source(tmp_path, "a.dae")], tmp_path, None), tmp_path)["items"]
    assert item["status"] == "failed"
    assert item["dropped_export_options"] == ["export_yup"]
    assert "export_yup" in item["reason"]

    fake_job(monkeypatch, lambda job: dict(job, ok=False, error="RuntimeError: boom",
                                           traceback="Traceback: boom"))
    (item,) = run(plan([source(tmp_path, "b.dae")], tmp_path, None), tmp_path)["items"]
    assert item["traceback"] == "Traceback: boom"
    saved = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert saved["items"][0]["traceback"] == "Traceback: boom"


def test_unwritable_destination_fails_that_mesh_not_the_run(tmp_path, monkeypatch):
    fake_job(monkeypatch, lambda job: dict(job, ok=True))
    monkeypatch.setattr(convert_module, "_judge", lambda result, tolerance: ([], {"geometry": GEOMETRY}))
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where a directory should be", encoding="utf-8")
    targets = [Target("00000", source(tmp_path, "a.dae"), blocker / "a.glb"),
               Target("00001", source(tmp_path, "b.dae"), tmp_path / "out" / "b.glb")]

    report = run(targets, tmp_path)
    first, second = report["items"]
    assert first["status"] == "failed" and "could not be written" in first["reason"]
    assert second["status"] == "converted"
    assert (tmp_path / "out" / "b.glb").read_bytes() == b"glb"
    assert (tmp_path / "report.json").is_file()


def test_timed_out_batch_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(convert_module, "run_script", lambda *args, **kwargs: TIMED_OUT)
    (item,) = run(plan([source(tmp_path, "a.dae")], tmp_path, None), tmp_path)["items"]
    assert item["status"] == "failed" and "timed out" in item["reason"]


def test_failed_copy_leaves_the_previous_glb_whole(tmp_path, monkeypatch):
    # Staging is often on another filesystem, where a move is a copy. One that
    # dies half-way must leave the old .glb as it was -- never a truncated one
    # that the next run would skip as done.
    fake_job(monkeypatch, lambda job: dict(job, ok=True))
    monkeypatch.setattr(convert_module, "_judge", lambda result, tolerance: ([], {"geometry": GEOMETRY}))

    def copy_half(source, destination, **_):
        Path(destination).write_bytes(Path(source).read_bytes()[:1])
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(convert_module.shutil, "copy2", copy_half)

    (target,) = plan([source(tmp_path, "a.dae")], tmp_path, None)
    target.output.write_bytes(b"the previous, verified glb")
    report = convert([target], BLENDER, report_path=tmp_path / "report.json", force=True,
                     progress=lambda _: None)

    (item,) = report["items"]
    assert item["status"] == "failed" and "No space left" in item["reason"]
    assert target.output.read_bytes() == b"the previous, verified glb"
    assert sorted(p.name for p in target.output.parent.iterdir()) == ["a.dae", "a.glb"]


def test_an_import_that_lost_triangles_fails_the_count(tmp_path, monkeypatch):
    # Round trip and trimesh agree with an import that lost an instance --
    # they start from it. The .dae's own count is what shows the loss.
    sys.path.insert(0, str(Path(__file__).parent))
    from test_convert_blender import flat_box_dae, with_second_instance

    dae = tmp_path / "src" / "fork" / "box.dae"
    dae.parent.mkdir(parents=True)
    flat_box_dae(dae)
    with_second_instance(dae)                  # 24 triangles in the file
    one_box = dict(STATS, triangles=12)
    monkeypatch.setattr(convert_module, "glb_stats", lambda path: dict(
        one_box, normal_deviation=[0.0, 0.0, 0.0]))
    result = {"ok": True, "source": str(dae), "staged": str(tmp_path / "x.glb"),
              "source_stats": one_box, "roundtrip_stats": one_box}

    problems, external = convert_module._judge(result, convert_module.DEFAULT)
    assert problems == ["import: the .dae holds 24 triangles, kinema's import 12"]
    assert external["source_triangles"] == 24


def plain_result(tmp_path, stats, *, angle=30.0):
    """A Blender result for an STL: a 1 x 1 x 1 cube at the origin, one triangle at a time."""
    import numpy as np
    import trimesh

    cube = trimesh.creation.box(extents=(1, 1, 1))
    triangles = cube.vertices[cube.faces]
    stl = tmp_path / "src" / "fork" / "cube.stl"
    stl.parent.mkdir(parents=True, exist_ok=True)
    trimesh.Trimesh(triangles.reshape(-1, 3), np.arange(36).reshape(-1, 3),
                    process=False).export(stl)
    return {"ok": True, "source": str(stl), "staged": str(tmp_path / "x.glb"),
            "smooth_angle": angle, "source_stats": stats, "roundtrip_stats": stats}


CUBE = {"triangles": 12, "area": 6.0, "centroid": [0.0, 0.0, 0.0],
        "aabb_min": [-0.5, -0.5, -0.5], "aabb_max": [0.5, 0.5, 0.5]}


def glb_reading(monkeypatch, stats, deviation, *, p99_9=0.0):
    monkeypatch.setattr(convert_module, "glb_stats", lambda path: dict(
        stats, normal_deviation=deviation, normal_deviation_max=max(deviation)))
    monkeypatch.setattr(convert_module, "smoothing_error", lambda path, angle: {
        "corners": 36, "unchecked": 0, "ambiguous_edges": 0, "p99_9": p99_9, "max": p99_9})


def test_an_stl_that_imported_as_it_is_passes(tmp_path, monkeypatch):
    glb_reading(monkeypatch, CUBE, [0.0, 0.0, 0.0])
    problems, external = convert_module._judge(plain_result(tmp_path, CUBE),
                                               convert_module.DEFAULT)
    assert problems == []
    assert external["source_triangles"] == external["source_file_triangles"] == 12


def test_an_stl_import_that_moved_fails_against_the_file(tmp_path, monkeypatch):
    # Blender's round trip and trimesh agree with an import rotated from
    # Y-up -- both start from it. The file, read raw, is what shows it.
    rotated = dict(CUBE, centroid=[0.0, 0.3, 0.0])
    glb_reading(monkeypatch, rotated, [0.0, 0.0, 0.0])
    problems, _ = convert_module._judge(plain_result(tmp_path, rotated), convert_module.DEFAULT)
    assert problems and all(p.startswith("import: centroid moved") for p in problems)


def test_an_stl_not_smoothed_as_the_angle_says_fails_the_shading(tmp_path, monkeypatch):
    glb_reading(monkeypatch, CUBE, [30.0, 50.0, 54.7], p99_9=54.7)
    problems, external = convert_module._judge(plain_result(tmp_path, CUBE, angle=30.0),
                                               convert_module.DEFAULT)
    assert problems == ["shading: normals: p99.9 corner is 54.7 deg from what smoothing "
                        "at 30 deg makes (limit 2)"]
    assert external["smoothing"]["p99_9"] == 54.7


def test_case_is_one_file_everywhere():
    same = convert_module._same_file
    assert same(Path("fork/Part.glb")) == same(Path("fork/part.glb"))


def test_the_smoothing_angle_reaches_the_job(tmp_path, monkeypatch):
    seen = []

    def result(job):
        seen.append(job["smooth_angle"])
        return {"id": job["id"], "ok": False, "error": "stand-in"}
    fake_job(monkeypatch, result)
    convert(plan([source(tmp_path, "a.dae")], tmp_path, None), BLENDER,
            report_path=tmp_path / "report.json", smooth_angle=12.5, progress=lambda _: None)
    assert seen == [12.5]


def test_a_symlinked_folder_is_its_target(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        import pytest
        pytest.skip("this system does not allow symlinks here")
    same = convert_module._same_file
    assert same(link / "part.glb") == same(real / "part.glb")


def test_a_measurement_that_is_not_a_number_leaves_the_report_readable(tmp_path, monkeypatch):
    # Python's json writes NaN and Infinity; a strict reader refuses the file.
    fake_job(monkeypatch, lambda job: dict(job, ok=True))
    monkeypatch.setattr(convert_module, "_judge", lambda result, tolerance: (
        ["shading: normals: the measurement is not a number"],
        {"smoothing": {"p99_9": float("nan"), "max": float("inf")}}))
    (item,) = run(plan([source(tmp_path, "a.dae")], tmp_path, None), tmp_path)["items"]
    assert item["status"] == "failed" and "not a number" in item["problems"][0]
    # What convert returns is what it wrote.
    assert item["external_stats"]["smoothing"] == {"p99_9": None, "max": None}

    def refuse(constant):
        raise ValueError(f"not JSON: {constant}")
    saved = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"),
                       parse_constant=refuse)
    (written,) = saved["items"]
    assert written["external_stats"]["smoothing"] == {"p99_9": None, "max": None}
    assert "not a number" in written["problems"][0]


def test_a_glb_that_stores_no_normals_fails(tmp_path, monkeypatch):
    glb_reading(monkeypatch, CUBE, [0.0, 0.0, 0.0])
    monkeypatch.setattr(convert_module, "glb_stats", lambda path: dict(
        CUBE, normal_deviation=[0.0, 0.0, 0.0], normal_deviation_max=0.0,
        primitives=2, primitives_without_normals=1))
    problems, _ = convert_module._judge(plain_result(tmp_path, CUBE), convert_module.DEFAULT)
    assert problems == ["normals: 1 of 2 triangle primitives store no NORMAL; "
                        "a viewer shades them flat"]


def test_a_glb_trimesh_reads_but_cannot_fingerprint_says_so(tmp_path, monkeypatch):
    glb_reading(monkeypatch, CUBE, [0.0, 0.0, 0.0])

    def broken(path):
        raise MemoryError("too big")
    monkeypatch.setattr(convert_module, "glb_geometry", broken)
    problems, _ = convert_module._judge(plain_result(tmp_path, CUBE), convert_module.DEFAULT)
    assert problems == ["trimesh could not fingerprint the GLB: MemoryError: too big"]


def smoothed_dae_result(tmp_path, monkeypatch, *, moved=None, p99_9=0.0,
                        deviation=(40.0, 50.0, 54.7)):
    """A Blender result for a box .dae that was welded and smoothed at 30 deg.

    The GLB's normals are far from the file's flat ones (``deviation``): the
    kept-normals check would fail them, and the smoothing check is the one
    that applies.
    """
    sys.path.insert(0, str(Path(__file__).parent))
    from test_convert_blender import flat_box_dae

    dae = tmp_path / "src" / "fork" / "box.dae"
    dae.parent.mkdir(parents=True)
    flat_box_dae(dae)                                    # 12 triangles in the file
    # The import, where the file says the box is: the placement check holds it there.
    read = convert_module.dae_stats(dae)
    box = {key: read[key] for key in ("triangles", "area", "centroid", "aabb_min", "aabb_max")}
    welded = None
    if moved is not None:
        welded = dict(box, centroid=[c + d for c, d in zip(box["centroid"], moved)])
    # trimesh reads the GLB, which holds the welded mesh.
    monkeypatch.setattr(convert_module, "glb_stats", lambda path: dict(
        welded or box, normal_deviation=list(deviation), primitives=1,
        primitives_without_normals=0))
    monkeypatch.setattr(convert_module, "smoothing_error", lambda path, angle: {
        "corners": 36, "unchecked": 0, "ambiguous_edges": 0, "p99_9": p99_9, "max": p99_9})
    return {"ok": True, "source": str(dae), "staged": str(tmp_path / "x.glb"),
            "normals": "smoothed", "smooth_angle": 30.0, "doubled_faces": 0,
            "imported_stats": box, "source_stats": welded or box, "roundtrip_stats": welded or box}


def test_a_smoothed_dae_is_held_to_the_rule_not_to_its_old_normals(tmp_path, monkeypatch):
    problems, external = convert_module._judge(smoothed_dae_result(tmp_path, monkeypatch),
                                               convert_module.DEFAULT)
    assert problems == []
    assert external["smoothing"]["p99_9"] == 0.0


def test_a_smoothed_dae_off_the_rule_fails_the_shading(tmp_path, monkeypatch):
    problems, _ = convert_module._judge(smoothed_dae_result(tmp_path, monkeypatch, p99_9=11.0),
                                        convert_module.DEFAULT)
    assert problems == ["shading: normals: p99.9 corner is 11.0 deg from what smoothing "
                        "at 30 deg makes (limit 2)"]


def test_a_weld_that_moved_the_dae_fails(tmp_path, monkeypatch):
    # The round trip and trimesh agree with the welded mesh; the import
    # before the weld is what shows it moved.
    problems, _ = convert_module._judge(
        smoothed_dae_result(tmp_path, monkeypatch, moved=(0.0, 0.0, 0.3)), convert_module.DEFAULT)
    assert problems and all(p.startswith("weld: centroid moved") for p in problems)


def test_a_dae_that_keeps_its_normals_is_held_to_the_files(tmp_path, monkeypatch):
    result = smoothed_dae_result(tmp_path, monkeypatch)
    result.update(normals="kept", smooth_angle=None, doubled_faces=None)
    problems, _ = convert_module._judge(result, convert_module.DEFAULT)
    assert problems and all(p.startswith("shading: normals: p") for p in problems)


def test_an_import_turned_for_its_up_axis_fails_the_placement(tmp_path, monkeypatch):
    """Every other check starts from the import, so only the file's own placement,
    read as RViz reads it, sees an import turned 90 degrees about X (#45)."""
    result = smoothed_dae_result(tmp_path, monkeypatch)

    def turned(point):
        x, y, z = point
        return [x, -z, y]
    box = result["imported_stats"]
    lo, hi = turned(box["aabb_min"]), turned(box["aabb_max"])
    turned_box = dict(box, centroid=turned(box["centroid"]),
                      aabb_min=[min(a, b) for a, b in zip(lo, hi)],
                      aabb_max=[max(a, b) for a, b in zip(lo, hi)])
    result.update(imported_stats=turned_box, source_stats=turned_box, roundtrip_stats=turned_box)
    monkeypatch.setattr(convert_module, "glb_stats", lambda path: dict(
        turned_box, normal_deviation=[40.0, 50.0, 54.7], primitives=1,
        primitives_without_normals=0))
    problems, _ = convert_module._judge(result, convert_module.DEFAULT)
    assert any(p.startswith("placement: centroid moved") for p in problems), problems


def _picture(path: Path, colour: str) -> str:
    import hashlib
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + colour.encode())
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _textured(tmp_path, monkeypatch, *, found=("checker.png",), imported=1, welded=None,
              glb=None, roundtrip=(1, 1)):
    """A .dae result whose ``found`` image files kinema's import took ``imported``
    of; ``welded``: material -> image file after the weld (``checker.png`` on
    ``paint`` by default); ``glb``: material -> image digest in the GLB (each
    welded material's own by default); ``roundtrip``: (images, materials) in
    Blender's reading of the GLB."""
    result = smoothed_dae_result(tmp_path, monkeypatch)
    Path(result["staged"]).write_bytes(b"stand-in")
    digests = {name: _picture(tmp_path / name, name) for name in found}
    welded = {"paint": "checker.png"} if welded is None else welded
    glb = {m: digests[f] for m, f in welded.items()} if glb is None else glb
    monkeypatch.setattr(convert_module, "dae_textures", lambda path: {
        "found": list(found), "digests": sorted(digests.values()), "missing": []})
    monkeypatch.setattr(convert_module, "glb_base_colour", lambda path: {
        "materials": len(glb), "images": len(set(glb.values())),
        "digests": sorted(set(glb.values())), "by_material": glb})
    result["imported_stats"] = dict(result["imported_stats"], textures=imported)
    result["source_stats"] = dict(result["source_stats"], textures=len(set(welded.values())),
                                  textured_materials=len(welded), texture_files={
                                      m: [str(tmp_path / f)] for m, f in welded.items()})
    result["roundtrip_stats"] = dict(result["roundtrip_stats"], textures=roundtrip[0],
                                     textured_materials=roundtrip[1])
    return result


def _texture_problems(result):
    problems, _ = convert_module._judge(result, convert_module.DEFAULT)
    return [p for p in problems if p.startswith("textures:")]


def test_a_texture_carried_through_passes(tmp_path, monkeypatch):
    assert _texture_problems(_textured(tmp_path, monkeypatch)) == []


def test_a_texture_the_import_lost_fails(tmp_path, monkeypatch):
    assert _texture_problems(_textured(tmp_path, monkeypatch, imported=0)) == [
        "textures: the .dae takes its diffuse from 1 image file(s) beside it; kinema's "
        "import has 0 as base colour"]


def test_a_texture_lost_on_the_way_fails(tmp_path, monkeypatch):
    result = _textured(tmp_path, monkeypatch, glb={}, roundtrip=(0, 0))
    assert _texture_problems(result) == [
        "textures: images as base colour: 1 in the welded import, 0 in the GLB, 0 in "
        "Blender's reading of the GLB",
        "textures: materials with an image as base colour: 1 in the welded import, 0 in the "
        "GLB, 0 in Blender's reading of the GLB",
        "textures: 1 material(s) do not have, in the GLB, the image file the import gave "
        "them: paint"]


def test_another_image_in_the_glb_fails(tmp_path, monkeypatch):
    """Counts alone pass a GLB whose one image is not the file's: the bytes do not."""
    result = _textured(tmp_path, monkeypatch, glb={"paint": "5ca1ab1e"})
    assert _texture_problems(result) == [
        "textures: 1 material(s) do not have, in the GLB, the image file the import gave "
        "them: paint"]


def test_a_material_that_lost_a_shared_image_fails(tmp_path, monkeypatch):
    """Two materials share one image; the GLB keeps it on one: one image either way."""
    result = _textured(tmp_path, monkeypatch,
                       welded={"paint": "checker.png", "trim": "checker.png"},
                       glb=None, roundtrip=(1, 1))
    result["source_stats"]["texture_files"].pop("trim")   # its file read as packed
    by_material = {"paint": _picture(tmp_path / "checker.png", "checker.png")}
    monkeypatch.setattr(convert_module, "glb_base_colour", lambda path: {
        "materials": 1, "images": 1, "digests": list(by_material.values()),
        "by_material": by_material})
    assert _texture_problems(result) == [
        "textures: materials with an image as base colour: 2 in the welded import, 1 in the "
        "GLB, 1 in Blender's reading of the GLB"]


def test_a_textured_material_the_weld_emptied_is_not_a_texture_lost(tmp_path, monkeypatch):
    """Its faces were all doubles: kinema's import had it, the welded mesh and
    the GLB do not, and nothing is missing from what shows."""
    result = _textured(tmp_path, monkeypatch, found=("checker.png", "decal.png"), imported=2)
    assert _texture_problems(result) == []


def test_a_missing_image_is_recorded_not_failed(tmp_path, monkeypatch):
    result = _textured(tmp_path, monkeypatch, found=(), imported=0, welded={},
                       roundtrip=(0, 0))
    monkeypatch.setattr(convert_module, "dae_textures",
                        lambda path: {"found": [], "digests": [], "missing": ["logo.jpg"]})
    problems, external = convert_module._judge(result, convert_module.DEFAULT)
    assert not [p for p in problems if p.startswith("textures:")]
    assert external["textures"]["missing"] == ["logo.jpg"]


def test_two_materials_that_exchanged_their_images_fail(tmp_path, monkeypatch):
    """Every count and every image is right; only which material has which is not."""
    result = _textured(tmp_path, monkeypatch, found=("red.png", "blue.png"), imported=2,
                       welded={"paint": "red.png", "trim": "blue.png"}, roundtrip=(2, 2))
    red, blue = (_picture(tmp_path / n, n) for n in ("red.png", "blue.png"))
    swapped = {"paint": blue, "trim": red}
    monkeypatch.setattr(convert_module, "glb_base_colour", lambda path: {
        "materials": 2, "images": 2, "digests": sorted(swapped.values()),
        "by_material": swapped})
    assert _texture_problems(result) == [
        "textures: 2 material(s) do not have, in the GLB, the image file the import gave "
        "them: paint, trim"]
