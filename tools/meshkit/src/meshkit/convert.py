"""``meshkit convert``: .dae, .stl and .obj visual meshes to .glb, gated.

Every mesh is welded and its normals replaced by smoothing at one angle, so
the shading check holds them to what smoothing by angle makes of the GLB's own
triangles (``_judge_smoothing``), not to the file's. A .dae converted with
``keep_dae_normals`` keeps its own, and check 4 below holds them to the file's.
For an .stl or .obj, check 3 reads the file without pycollada
(``external.plain_stats``, ``_judge_plain``); for a smoothed .dae, the weld
must leave the import's geometry as it was (``_weld_changes``).

Every GLB is produced in a staging directory and only moved next to its source
once it has passed every check -- five for a smoothed .dae, four for one that
keeps its normals and so is not welded:

1. the round trip inside Blender, from the welded mesh (``gate.compare``),
2. the independent trimesh reading of the GLB (``external.glb_stats``),
3. the triangle count of the raw .dae against the import's -- the one count
   that does not start from the import (``external.dae_stats``),
4. the shading: by the rule for a smoothed mesh, or for a .dae that keeps its
   normals, raw .dae against GLB with no Blender in between
   (``gate.compare_normals``), and
5. for a smoothed .dae, the weld: the import before it against after
   (``_weld_changes``).

A file that fails any of them stays out of the tree, and the report says why. So
do two sources that would write the same GLB (``part.dae`` beside ``part.stl``):
neither is converted, rather than one silently replacing the other. Nothing
is ever deleted: the .dae stays where it is, because rewriting references to
the new file is a separate, reviewable step.

Every GLB written is recorded in its fork's ``meshkit.lock.json`` (``lock``),
and a GLB the lock says you coloured -- or one changed since meshkit wrote it --
is kept as it is, ``--force`` or not.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import collada

from meshkit import __version__
from meshkit._vendor import VENDORED_FILE, importer_provenance
from meshkit.blender import TIMED_OUT, Blender, run_script
from meshkit import lock as locks
from meshkit.split import SplitError, primitive_problem, split_primitives
from meshkit.external import (_EMBEDDED_AS_IS, dae_stats, dae_textures, glb_base_colour,
                              glb_geometry, glb_stats, plain_loader, plain_stats,
                              smoothing_error)
from meshkit.gate import (DEFAULT, SMOOTH_ANGLE, Tolerance, check_smoothed, compare,
                          compare_normals, placement)

JOB_SCRIPT = Path(__file__).parent / "blender_side" / "job.py"


def site_packages() -> Path:
    """The directory holding meshkit's pinned pycollada, for the Blender job."""
    return Path(collada.__file__).resolve().parent.parent


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


#: How much of a file git reads to call it binary: a NUL anywhere in it.
GIT_TEXT_PROBE = 8000


@dataclass(frozen=True)
class _SourceHashes:
    raw: str     # the bytes as they are on disk
    lf: str      # with CRLF folded to LF
    crlf: str    # with every LF of the folded form as CRLF: a Windows checkout's
    text: bool   # whether git takes it for text, and so converts its line endings


def _source_hashes(path: Path) -> _SourceHashes:
    """Every form of a source's hash, in one pass over it, a chunk at a time."""
    raw, lf, crlf = hashlib.sha256(), hashlib.sha256(), hashlib.sha256()
    text, carry, first = True, b"", True
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            if first:
                text, first = b"\0" not in chunk[:GIT_TEXT_PROBE], False
            raw.update(chunk)
            data = carry + chunk
            # A CR at the end may be the first half of a CRLF split across chunks.
            carry, data = (b"\r", data[:-1]) if data.endswith(b"\r") else (b"", data)
            folded = data.replace(b"\r\n", b"\n")
            lf.update(folded)
            crlf.update(folded.replace(b"\n", b"\r\n"))
    lf.update(carry)
    crlf.update(carry)
    return _SourceHashes(raw.hexdigest(), lf.hexdigest(), crlf.hexdigest(), text)


def source_sha256(path: Path) -> str:
    """The hash a lock records for a source mesh.

    Git stores a text ``.dae`` or ASCII ``.stl`` with LF, and a Windows checkout
    (``core.autocrlf``) writes it with CRLF, so the bytes on disk depend on where
    the fork was checked out. For a file git takes for text, the hash is of its
    content with CRLF folded to LF, the same on every checkout. A binary file
    (a NUL in its first 8000 bytes, as git decides it), such as a binary STL, is
    never converted, and its CR and LF bytes are data: it is hashed as it is."""
    hashes = _source_hashes(path)
    return hashes.lf if hashes.text else hashes.raw


def source_unchanged(path: Path, recorded: str | None) -> bool:
    """Whether a source mesh is the one a lock recorded as ``recorded``.

    A lock written before ``source_sha256`` folded line endings holds the hash of
    the bytes as they were on disk, and those were CRLF on a Windows checkout. So
    a text source counts as the recorded one when its content as stored (LF), as
    a Windows checkout writes it (CRLF), or as it is on disk has that hash. A
    binary source counts only as it is on disk."""
    hashes = _source_hashes(path)
    forms = {hashes.raw, hashes.lf, hashes.crlf} if hashes.text else {hashes.raw}
    return recorded in forms


def _hash_or_none(path: Path) -> str | None:
    """``source_sha256``, or None for a file gone or unreadable: one source must not end
    the run."""
    try:
        return source_sha256(path)
    except OSError:
        return None


@dataclass
class Target:
    id: str
    source: Path
    output: Path
    lock_dir: Path | None = None    # whose meshkit.lock.json records the GLB; None: no lock


@dataclass
class Item:
    id: str
    source: str
    output: str
    status: str                     # converted | failed | skipped | kept (yours, see lock)
    reason: str | None = None
    problems: list[str] = field(default_factory=list)
    source_sha256: str | None = None
    output_sha256: str | None = None
    lock: str | None = None         # the meshkit.lock.json that records the GLB
    up_axis: str | None = None
    unit_meter: float | None = None
    # "smoothed" (welded, its normals replaced by smoothing at smooth_angle) or
    # "kept" (a .dae's own, with --keep-dae-normals); and what the smoothing did.
    normals: str | None = None
    smooth_angle: float | None = None
    welded_vertices: int | None = None
    joined_parts: int | None = None         # a .dae's material parts made one object
    split_primitives: int | None = None     # primitives over split.LIMIT faces, split (#68)
    doubled_faces: int | None = None        # triangles, dropped as repeats of earlier ones
    collapsed_triangles: int | None = None  # removed by the weld: collapsed, or split off a polygon
    dropped_normals: bool | None = None     # the file's own, replaced by the smoothing
    neutral_material: bool | None = None
    importer_warnings: list[str] = field(default_factory=list)
    # glTF export options this Blender does not have, so the export ran without them.
    dropped_export_options: list[str] = field(default_factory=list)
    traceback: str | None = None    # of a Blender job that raised
    imported_stats: dict | None = None      # the import, before the weld
    source_stats: dict | None = None        # what the GLB must hold
    roundtrip_stats: dict | None = None
    external_stats: dict | None = None
    seconds: float | None = None


def plan(sources: list[Path], root: Path, out_dir: Path | None) -> list[Target]:
    """Where each GLB goes -- next to its source, or mirrored under ``out_dir`` --
    and which lock records it (``lock.lock_dir``)."""
    targets = []
    for index, source in enumerate(sorted(set(sources))):
        if out_dir is None:
            output = source.with_suffix(".glb")
        else:
            output = (out_dir / source.relative_to(root)).with_suffix(".glb")
        targets.append(Target(f"{index:05d}", source, output,
                              locks.lock_dir(root, source, output, out_dir)))
    return targets


def _yours(target: Target, recorded: dict | None) -> str | None:
    """Why the GLB at ``target.output`` is yours to keep, or None if meshkit may replace it.

    Yours when the lock says so, and when it has changed since meshkit wrote
    it: a change not yet recorded is as likely to be colouring as anything.
    A GLB the lock does not know is meshkit's, as before there was a lock.

    A file that cannot be read here -- gone since the scan, or held open by
    another program -- keeps the GLB and says so: one file must not end the
    run, and a GLB not read cannot be shown to be meshkit's.
    """
    if recorded is None or not target.output.is_file():
        return None
    if recorded.get("materials") == locks.USER:
        reason = f"coloured by hand ({locks.LOCK_NAME}); convert never replaces it"
        try:
            changed = not source_unchanged(target.source, recorded.get("source_sha256"))
        except OSError as exc:
            return reason + f"; its source could not be read: {exc}"
        if changed:
            reason += ("; its source has changed since it was converted -- check it with "
                       "meshkit verify, and colour a new conversion if it fails")
        return reason
    try:
        written = sha256(target.output)
    except OSError as exc:
        return (f"could not be read to compare with {locks.LOCK_NAME} ({exc}); kept, as it "
                f"may be a change of yours")
    if recorded.get("sha256") != written:
        return (f"changed since meshkit wrote it, and not recorded in {locks.LOCK_NAME}: "
                "meshkit verify it to keep it as yours, or delete it to convert again")
    return None


def _publish(staged: Path, output: Path) -> None:
    """Put a verified GLB at ``output`` whole, or leave ``output`` as it was.

    Staging sits in the system temp directory, often another filesystem, where
    a move is a copy -- and a copy that dies half-way leaves a truncated .glb
    that the next run skips as done, or under --force, a good one truncated.
    So the copy is made beside the destination, and renamed over it once whole.
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp",
                                    dir=output.parent)
    os.close(handle)
    temporary = Path(name)
    try:
        shutil.copy2(staged, temporary)   # copy2: the mode too, not mkstemp's 0600
        os.replace(temporary, output)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _same_file(path: Path) -> str:
    """One key for every spelling of a path, case included.

    Case-folded everywhere, not only where the filesystem ignores case
    (Windows, and macOS by default): ``Part.glb`` and ``part.glb`` are two
    files on Linux but one in a clone on either of the others, and a fork is
    cloned on all three. The directory is resolved, so a symlinked folder
    meets its target; the file name is not, since ``_publish`` replaces the
    entry itself rather than what it points to.
    """
    resolved = os.path.join(os.path.realpath(path.parent), path.name)
    return os.path.normcase(resolved).casefold()


def _judge(result: dict, tolerance: Tolerance) -> tuple[list[str], dict | None]:
    """The checks for one Blender result: problems found, and the outside numbers.

    First the staged GLB's primitives over ``split.LIMIT`` faces are split (#68),
    so that every check reads the GLB that would go in; how many is put in
    ``result["split_primitives"]``."""
    if not result.get("ok"):
        return [result.get("error", "Blender job failed without a message")], None
    problems = [f"round trip: {p}" for p in
                compare(result["source_stats"], result["roundtrip_stats"], tolerance)]
    staged = Path(result["staged"])
    # A staged GLB that is not there fails below, where trimesh reads it.
    if staged.is_file():
        try:
            result["split_primitives"] = split_primitives(staged)
        except (SplitError, OSError, KeyError, TypeError, ValueError) as exc:
            problems.append(f"primitives: could not split them: {type(exc).__name__}: {exc}")
    external = None
    try:
        external = glb_stats(Path(result["staged"]))
    except Exception as exc:  # noqa: BLE001 - an unreadable GLB is a failure, not a crash
        problems.append(f"trimesh could not read the GLB: {type(exc).__name__}: {exc}")
        return problems, external
    # RViz on Jazzy before 14.1.25 crashes on a larger primitive (#68).
    if staged.is_file() and (too_large := primitive_problem(staged)):
        problems.append(too_large)
    try:
        # What the lock records, and meshkit verify holds an edit to. Its
        # centroid and bounds are where the GLB sits: Z-up, in the link frame,
        # so where the import put the mesh.
        external["geometry"] = glb_geometry(Path(result["staged"]))
    except Exception as exc:  # noqa: BLE001
        problems.append(f"trimesh could not fingerprint the GLB: {type(exc).__name__}: {exc}")
        # Count and area still: where the GLB sits is the fingerprint's to say.
        problems += [f"trimesh: {p}" for p in compare(
            result["source_stats"], external, tolerance, check_frame=False)]
    else:
        where = {key: external["geometry"][key] for key in ("centroid", "aabb_min", "aabb_max")}
        problems += [f"trimesh: {p}" for p in compare(
            result["source_stats"], {**external, **where}, tolerance)]
    # Both normal checks read trimesh's normals, which it makes up where the
    # GLB stores none: they would pass a GLB a viewer shades flat.
    if external.get("primitives_without_normals"):
        problems.append(f"normals: {external['primitives_without_normals']} of "
                        f"{external['primitives']} triangle primitives store no NORMAL; "
                        f"a viewer shades them flat")
    if Path(result["source"]).suffix.lower() != ".dae":
        return problems + _judge_plain(result, external, tolerance), external
    smoothed = result.get("normals") == "smoothed"
    try:
        source = dae_stats(Path(result["source"]))
        external["source_normal_deviation"] = source["normal_deviation"]
        external["source_triangles"] = source["triangles"]
        # Every other count starts from the import; this one is the file's own.
        # Held against the import as kinema shows it, before any weld.
        imported = (result.get("imported_stats") or result.get("source_stats") or {}
                    ).get("triangles")
        if source["triangles"] != imported:
            problems.append(f"import: the .dae holds {source['triangles']} triangles, "
                            f"kinema's import {imported}")
        # Where RViz and Gazebo put it: its units and nodes, no turn for its
        # <up_axis>. Every other check starts from the import, so only this one
        # sees an import that turned the file (as kinema's did before #187).
        if result.get("imported_stats") and source["triangles"]:
            problems += [f"placement: {p}" for p in placement(
                source, result["imported_stats"], tolerance)]
        if not smoothed:
            problems += [f"shading: {p}" for p in compare_normals(
                source["normal_deviation"], external["normal_deviation"], tolerance)]
    except Exception as exc:  # noqa: BLE001
        problems.append(f"pycollada could not read the .dae: {type(exc).__name__}: {exc}")
    problems += _texture_problems(result, external)
    if smoothed:
        problems += [f"weld: {p}" for p in _weld_changes(result, tolerance)]
        problems += _judge_smoothing(result, external, tolerance)
    return problems, external


def _texture_problems(result: dict, external: dict) -> list[str]:
    """Reasons a .dae's texture diffuse did not reach its GLB (#45).

    The files the .dae's placed materials take their diffuse from, read by
    pycollada and resolved as kinema's importer resolves them, against:

    * the images feeding a base colour in kinema's import, and in the GLB --
      the same files, held by their bytes where the exporter embeds them as
      they are (PNG and JPEG), by count otherwise;
    * the materials with such an image, the same number in kinema's import, in
      the GLB, and in Blender's reading of it back, so that a material losing
      an image another one still uses is seen;
    * each material's image, by name -- which the exporter keeps -- the file
      kinema's import loaded against the image the GLB gives that material, by
      its bytes (PNG and JPEG), so that two materials exchanging theirs is seen.

    An image the file names but that is not there imports grey, as in kinema,
    and is recorded, not failed.
    """
    try:
        textures = dae_textures(Path(result["source"]))
    except Exception as exc:  # noqa: BLE001
        return [f"textures: pycollada could not read the .dae's materials: "
                f"{type(exc).__name__}: {exc}"]
    external["textures"] = textures
    if not Path(result["staged"]).is_file():
        return []   # a GLB that is not there fails where trimesh reads it
    try:
        in_glb = glb_base_colour(Path(result["staged"]))
    except Exception as exc:  # noqa: BLE001
        return [f"textures: could not read the GLB's images: {type(exc).__name__}: {exc}"]
    external["base_colour"] = in_glb
    imported = result.get("imported_stats") or {}
    wanted = len(textures["found"])
    problems = [(f"textures: the .dae takes its diffuse from {wanted} image file(s) beside "
                 f"it; {reading} has {count} as base colour")
                for reading, count in (
                    ("kinema's import", imported.get("textures")),
                    ("the GLB", in_glb["images"]),
                    ("Blender's reading of the GLB",
                     (result.get("roundtrip_stats") or {}).get("textures")))
                if count != wanted]
    if not set(textures["digests"]) <= set(in_glb["digests"]):
        problems.append(f"textures: {len(set(textures['digests']) - set(in_glb['digests']))} "
                        f"of the .dae's images are not in the GLB as they are on disk")
    materials = {"kinema's import": imported.get("textured_materials"),
                 "the GLB": in_glb["materials"],
                 "Blender's reading of the GLB":
                     (result.get("roundtrip_stats") or {}).get("textured_materials")}
    if len(set(materials.values())) > 1:
        problems.append("textures: materials with an image as base colour: " + ", ".join(
            f"{count} in {reading}" for reading, count in materials.items()))
    swapped = []
    for name, files in sorted((imported.get("texture_files") or {}).items()):
        embedded = [f for f in files if Path(f).suffix.lower() in _EMBEDDED_AS_IS]
        if len(embedded) != 1 or not Path(embedded[0]).is_file():
            continue   # held by the counts above
        digest = hashlib.sha256(Path(embedded[0]).read_bytes()).hexdigest()
        if in_glb["by_material"].get(name) != digest:
            swapped.append(name)
    if swapped:
        problems.append(f"textures: {len(swapped)} material(s) do not have, in the GLB, the "
                        f"image kinema's import gave them: {', '.join(swapped)}")
    return problems


def _weld_changes(result: dict, tolerance: Tolerance) -> list[str]:
    """Reasons the weld changed a .dae's geometry: the import before it against after.

    Joining vertices at one position moves nothing, so bounds stay, and the
    triangles go down by those it dropped as doubled or collapsed, and by no
    more. A collapsed face has no area, so with none doubled the area and
    centroid stay too. A doubled face's copy takes its area with it, so then
    those two are not held. A collapsed face can reach past the surface,
    though -- two corners at one point, the third anywhere -- so with one
    collapsed, the bounds held are those of the triangles with area, before
    and after. (An STL's or OBJ's weld is checked against the file itself,
    ``plain_stats``, which welds the same way.)
    """
    before, after = result.get("imported_stats"), result["source_stats"]
    if not before:
        return ["the import was not measured before the weld"]
    doubled = result.get("doubled_faces") or 0
    collapsed = result.get("collapsed_triangles") or 0
    expected = dict(before, triangles=before.get("triangles", 0) - doubled - collapsed)
    if doubled:
        expected.update(area=after.get("area"), centroid=after.get("centroid"))
    if collapsed:
        surface = ("surface_aabb_min", "surface_aabb_max")
        expected.update(aabb_min=before.get(surface[0]), aabb_max=before.get(surface[1]))
        after = dict(after, aabb_min=after.get(surface[0]), aabb_max=after.get(surface[1]))
    return compare(expected, after, tolerance)


def _judge_smoothing(result: dict, external: dict, tolerance: Tolerance) -> list[str]:
    """The normals of a smoothed mesh against what smoothing by angle makes of its triangles.

    They are new on purpose, so they cannot be held against the file's.
    Instead they must be what smoothing by angle makes of the GLB's own
    triangles (``external.smoothing_error``, ``gate.check_smoothed``).
    """
    try:
        external["smoothing"] = smoothing_error(Path(result["staged"]), result["smooth_angle"])
    except Exception as exc:  # noqa: BLE001
        return [f"shading: could not measure the smoothing: {type(exc).__name__}: {exc}"]
    return [f"shading: {p}" for p in check_smoothed(
        external["smoothing"], result["smooth_angle"], tolerance)]


def _judge_plain(result: dict, external: dict, tolerance: Tolerance) -> list[str]:
    """The STL and OBJ checks that start from the file rather than the import.

    * **the file against the import:** ``plain_stats`` reads the file raw,
      welds it as the job does, and its triangles, area, centroid and bounds must match
      what Blender imported -- positions included, since both read it in the
      link's frame. Geometry unchanged means this.
    * **the shading:** ``_judge_smoothing``, as for a smoothed .dae.
    """
    problems: list[str] = []
    path = Path(result["source"])
    try:
        source = plain_stats(path)
    except Exception as exc:  # noqa: BLE001
        # Named, since an OBJ is read by meshkit's own reader, not trimesh.
        return [f"import: {plain_loader(path)} could not read the source: "
                f"{type(exc).__name__}: {exc}"]
    external["source_triangles"] = source["triangles"]
    external["source_file_triangles"] = source["file_triangles"]
    problems += [f"import: {p}" for p in compare(source, result["source_stats"], tolerance)]
    return problems + _judge_smoothing(result, external, tolerance)


def convert(
    targets: list[Target],
    blender: Blender,
    *,
    report_path: Path,
    batch_size: int = 25,
    force: bool = False,
    dry_run: bool = False,
    tolerance: Tolerance = DEFAULT,
    smooth_angle: float = SMOOTH_ANGLE,
    keep_dae_normals: bool = False,
    progress=print,
) -> dict:
    provenance = importer_provenance()
    report: dict = {
        "meshkit": __version__,
        "started": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "blender": {"path": str(blender.path), "version": blender.version_string},
        "importer": provenance,
        "tolerance": asdict(tolerance),
        "dry_run": dry_run,
        "environment": None,
        "items": [],
    }
    items: list[Item] = []

    # Two sources, one GLB: part.dae and part.stl side by side. Both would pass
    # and the second would replace the first, so neither goes.
    claims: dict[str, list[Target]] = {}
    for target in targets:
        claims.setdefault(_same_file(target.output), []).append(target)

    # Read before anything is written, and written back after each batch.
    lock_files: dict[Path, locks.Lock | locks.LockError] = {}

    def lock_of(target: Target) -> locks.Lock | locks.LockError | None:
        if target.lock_dir is None:
            return None
        if target.lock_dir not in lock_files:
            try:
                lock_files[target.lock_dir] = locks.Lock.load(target.lock_dir)
            except locks.LockError as exc:
                lock_files[target.lock_dir] = exc
        return lock_files[target.lock_dir]

    pending: list[Target] = []
    for target in targets:
        rivals = [t for t in claims[_same_file(target.output)] if t is not target]
        lock = lock_of(target)
        if isinstance(lock, locks.LockError):
            # Unread, it cannot say which GLBs are yours: none is touched.
            items.append(Item(target.id, str(target.source), str(target.output), "failed",
                              reason=f"the lock cannot be read, so nothing it may record is "
                                     f"replaced: {lock}"))
            continue
        yours = _yours(target, lock.get(target.output) if lock else None)
        if rivals:
            items.append(Item(target.id, str(target.source), str(target.output), "failed",
                              reason="the same GLB is the output of "
                                     + ", ".join(str(t.source) for t in rivals)
                                     + "; neither is converted"))
        elif yours:
            items.append(Item(target.id, str(target.source), str(target.output), "kept",
                              reason=yours, lock=str(lock.path)))
            progress(f"  kept {target.output.name} -- {yours}")
        elif target.output.exists() and not force:
            items.append(Item(target.id, str(target.source), str(target.output),
                              "skipped", reason="output exists (use --force to redo)"))
        else:
            pending.append(target)

    if dry_run:
        for target in pending:
            items.append(Item(target.id, str(target.source), str(target.output),
                              "skipped", reason="dry run"))
        report["items"] = [asdict(i) for i in items]
        return _finish(report, report_path)

    logs = report_path.parent / (report_path.stem + "-logs")
    with tempfile.TemporaryDirectory(prefix="meshkit-") as staging_root:
        staging = Path(staging_root)
        for number, start in enumerate(range(0, len(pending), batch_size), start=1):
            batch = pending[start:start + batch_size]
            progress(f"batch {number}: {len(batch)} mesh(es)")
            jobs = [{"id": t.id, "source": str(t.source), "smooth_angle": smooth_angle,
                     "keep_dae_normals": keep_dae_normals,
                     "staged": str(staging / f"{t.id}.glb")} for t in batch]
            jobs_file = staging / f"jobs-{number}.json"
            results_file = staging / f"results-{number}.json"
            jobs_file.write_text(json.dumps(jobs, indent=2), encoding="utf-8")

            # Each source as Blender is about to read it: what the lock records,
            # and what it must still be when its GLB goes in.
            read = {t.id: _hash_or_none(t.source) for t in batch}
            began = time.perf_counter()
            code = run_script(
                blender, JOB_SCRIPT,
                ["--importer", str(VENDORED_FILE), "--site", str(site_packages()),
                 "--jobs", str(jobs_file), "--results", str(results_file)],
                log_path=logs / f"batch-{number}.log",
            )
            progress(f"  blender exited {code} after {time.perf_counter() - began:.1f}s")

            payload = (json.loads(results_file.read_text(encoding="utf-8"))
                       if results_file.is_file() else {"results": []})
            report["environment"] = report["environment"] or payload.get("environment")
            by_id = {r["id"]: r for r in payload.get("results", [])}

            try:
                for target in batch:
                    result = by_id.get(target.id)
                    item = Item(target.id, str(target.source), str(target.output), "failed",
                                source_sha256=read[target.id])
                    if result is None:
                        timed_out = " (timed out)" if code == TIMED_OUT else ""
                        item.reason = (f"no result -- Blender exited {code}{timed_out}; "
                                       f"see {logs / f'batch-{number}.log'}")
                        items.append(item)
                        continue
                    item.up_axis = result.get("up_axis")
                    item.unit_meter = result.get("unit_meter")
                    item.normals = result.get("normals")
                    item.smooth_angle = result.get("smooth_angle")
                    item.welded_vertices = result.get("welded_vertices")
                    item.joined_parts = result.get("joined_parts")
                    item.doubled_faces = result.get("doubled_faces")
                    item.collapsed_triangles = result.get("collapsed_triangles")
                    item.dropped_normals = result.get("dropped_normals")
                    item.neutral_material = result.get("neutral_material")
                    item.importer_warnings = result.get("importer_warnings", [])
                    item.dropped_export_options = result.get("dropped_export_options", [])
                    item.traceback = result.get("traceback")
                    item.imported_stats = result.get("imported_stats")
                    item.source_stats = result.get("source_stats")
                    item.roundtrip_stats = result.get("roundtrip_stats")
                    item.seconds = result.get("seconds")

                    problems, external = _judge(result, tolerance)
                    item.split_primitives = result.get("split_primitives")
                    item.external_stats = external
                    item.problems = problems
                    if problems:
                        item.reason = "failed verification"
                        if item.dropped_export_options:
                            # A renamed option (export_yup, say) fails every mesh the
                            # same way; this is the line that says why.
                            item.reason += ("; this Blender has no glTF export option(s) "
                                            + ", ".join(item.dropped_export_options))
                    elif read[target.id] is None or _hash_or_none(target.source) != read[target.id]:
                        # A source edited mid-run: the GLB may hold either
                        # version, and the gate's .dae reads may hold the other.
                        item.reason = ("the source changed, or could not be read, while it "
                                       "was being converted; convert it again")
                    else:
                        try:
                            # Hashed in staging, meshkit's own: the same bytes as
                            # the GLB, which another program may already hold.
                            staged_sha256 = sha256(Path(result["staged"]))
                            _publish(Path(result["staged"]), target.output)
                        except OSError as exc:
                            # One unwritable destination must not end the run: the
                            # GLBs already in place need their report.
                            item.reason = f"passed verification, but could not be written: {exc}"
                        else:
                            item.status = "converted"
                            item.output_sha256 = staged_sha256
                            _record(lock_of(target), target, item, result, external)
                    items.append(item)
                    mark = "ok  " if item.status == "converted" else "FAIL"
                    detail = problems[0] if problems else item.reason
                    progress(f"  {mark} {target.source.name}"
                             + (f" -- {detail}" if item.status != "converted" else ""))
            finally:
                # After each batch, and however it ended -- an exception, a
                # Ctrl-C -- so every GLB already in place is recorded.
                _save_locks(lock_files, items, report, progress)

    report["items"] = [asdict(i) for i in sorted(items, key=lambda i: i.id)]
    return _finish(report, report_path)


def _save_locks(lock_files: dict, items: list[Item], report: dict, progress) -> None:
    """Write every lock with entries not yet saved; one that fails is reported, not raised.

    Its GLBs are already in place by then, and the run goes on. A lock that
    could not be written is not tried again. The GLBs it was to record --
    the conversions since its last save, and later ones -- are reported as
    converted but unrecorded, and ``convert`` exits non-zero. Others under it,
    kept or recorded in an earlier batch, are as reported.
    """
    for directory, lock in list(lock_files.items()):
        if not isinstance(lock, locks.Lock) or not lock.dirty:
            continue
        pending = lock.pending
        try:
            lock.save()
        except (OSError, locks.LockError) as exc:
            error = locks.LockError(f"{lock.path} could not be written: {exc}")
            error.lock = lock
            lock_files[directory] = error
            report.setdefault("lock_errors", []).append(str(error))
            progress(f"  {error}")
            for item in items:
                if (item.status == "converted" and item.lock == str(lock.path)
                        and lock.key(Path(item.output)) in pending):
                    _unrecorded(item, error, lock.had_entry(lock.key(Path(item.output))))


def _unrecorded(item: Item, error: Exception, had_entry: bool) -> None:
    """Say a GLB went in but its lock entry did not, and what the next convert will do."""
    item.lock = None
    if had_entry:
        then = ("the lock still records the GLB this one replaced, so the next convert "
                "keeps this one as a change not yet recorded; once the lock is fixed, "
                "delete it to convert it again")
    else:
        then = ("the lock has no entry for it, so the next convert treats it as any GLB "
                "it does not know: skipped, and replaced under --force")
    item.reason = f"converted, but not recorded in the lock ({error}): {then}"


def _record(lock: locks.Lock | locks.LockError | None, target: Target, item: Item,
            result: dict, external: dict) -> None:
    """Note a GLB just written in its lock, as meshkit's."""
    if lock is None:
        return
    if isinstance(lock, locks.LockError):
        # Only a lock whose save failed gets here: one unreadable at the start
        # kept its targets from converting at all.
        failed = lock.lock
        _unrecorded(item, lock, failed.had_entry(failed.key(target.output)))
        return
    lock.put(target.output, locks.entry(
        source=target.source, lock=lock, source_sha256=item.source_sha256,
        sha256=item.output_sha256, normals=result.get("normals"),
        smooth_angle=result.get("smooth_angle"), geometry=external["geometry"],
        normal_deviation=external.get("normal_deviation"), meshkit=__version__))
    item.lock = str(lock.path)


def _finish(report: dict, report_path: Path) -> dict:
    counts: dict[str, int] = {}
    for item in report["items"]:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    report["summary"] = counts
    report["finished"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    # The report returned is the one written, so a caller sees what a reader
    # of the file sees.
    report = _json_safe(report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    return report


def _json_safe(value):
    """``value`` with every NaN or infinity as None: JSON has no word for them.

    Python's ``json`` would write ``NaN`` and ``Infinity``, which a strict
    reader refuses, so one bad measurement would make the whole report
    unreadable. The item's problems already say what was not a number.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _json_safe(v) for key, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value
