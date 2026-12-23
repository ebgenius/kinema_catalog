"""``meshkit verify`` and ``meshkit edit``: a GLB you coloured, held to the one meshkit wrote.

Colouring changes materials and nothing else. So an edited GLB must hold the
triangles meshkit wrote, exactly -- the lock's geometry digest, which a
colouring pass in Blender leaves as it is (``external.glb_geometry``) -- and
normals still those the conversion made: smoothed by the same rule, within the
gate's tolerance, since Blender stores normals compressed and a round trip
turns them by a few hundredths of a degree. Materials, UVs and names are not
checked. A GLB that passes is recorded as yours (``materials: user``), and
``convert`` leaves it alone from then on.

A GLB shaded again with weighted normals (Blender's Weighted Normal modifier,
by face area) differs from the conversion's smoothing on purpose. Told the
angle its edges were marked sharp at, ``verify`` rebuilds that shading instead
and holds every corner to it as strictly, then records the angle.

No Blender is needed to verify: trimesh reads the GLB, as the gate's second
opinion does. ``edit`` needs one, to colour in.
"""

from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from meshkit import lock as locks
from meshkit.blender import Blender, run_script
from meshkit.convert import _publish, sha256, source_unchanged
from meshkit.external import (dae_stats, glb_geometry, glb_stats, primitives_without_normals,
                              smoothing_error)
from meshkit.gate import DEFAULT, Tolerance, check_smoothed, compare, compare_normals, placement
from meshkit.scan import _up_axis
from meshkit.split import SplitError, primitive_problem, split_primitives

EDIT_SCRIPT = Path(__file__).parent / "blender_side" / "edit.py"


@dataclass
class Checked:
    glb: str
    # unchanged (as recorded) | verified (changed, and passes) | failed
    status: str
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    materials: str | None = None    # the lock's, after this
    lock: str | None = None


def check(glb: Path, entry: dict, tolerance: Tolerance = DEFAULT) -> list[str]:
    """Reasons ``glb`` is not the geometry and shading its lock ``entry`` records."""
    try:
        geometry = glb_geometry(glb)
        stats = glb_stats(glb)
        missing, primitives = primitives_without_normals(glb)
    except Exception as exc:  # noqa: BLE001 - an unreadable GLB fails, it does not crash
        return [f"trimesh could not read the GLB: {type(exc).__name__}: {exc}"]
    problems = []
    expected = entry.get("geometry") or {}
    if geometry["digest"] != expected.get("digest"):
        differences = compare(expected, geometry, tolerance)
        problems.append("geometry: not the triangles meshkit wrote -- " + (
            "; ".join(differences) if differences else
            "a corner moved, or a face was flipped or swapped for another, by less than "
            "the count, area and bounds can show"))
    if missing:
        problems.append(f"normals: {missing} of {primitives} triangle primitives store no "
                        f"NORMAL; a viewer shades them flat")
    if (too_large := primitive_problem(glb)):
        problems.append(too_large)
    weighted = entry.get("weighted_normals")
    # The deviation from the face is a summary of the conversion's shading, which a
    # GLB shaded again is meant to leave: 17 of the 24 ABB links are over the limit
    # on it. The rule below stands in for it, corner by corner. The corners it
    # leaves out, at slivers, are then held only by their share (CHECKED_SHARE).
    if weighted is None:
        problems += [f"shading: {p}" for p in compare_normals(
            entry.get("normal_deviation"), stats["normal_deviation"], tolerance,
            reference="the conversion's")]
    if weighted is not None or entry.get("normals") == "smoothed":
        angle, weighting, rule = ((entry.get("smooth_angle"), "angle", "smoothing")
                                  if weighted is None else
                                  (weighted, "area", "weighting normals by area"))
        try:
            smoothing = smoothing_error(glb, angle, weighting)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"shading: could not measure the smoothing: "
                            f"{type(exc).__name__}: {exc}")
        else:
            problems += [f"shading: {p}" for p in check_smoothed(smoothing, angle, tolerance,
                                                                rule=rule)]
    return problems


def placement_problem(source: Path, recorded: dict, tolerance: Tolerance = DEFAULT,
                      *, coloured: bool = False) -> str | None:
    """Why a .dae's GLB, as its lock records it, is not where RViz and Gazebo put
    the .dae, or None.

    Only a file that declares an up axis other than Z_UP (none declared is
    COLLADA's Y_UP) can be off: the importer before kinema#187 turned those 90
    degrees about X, and every check then started from the turned import (#45).
    Held by the gate's placement rule (``gate.placement``), against the
    geometry the lock records: the welded mesh, whose bounds a weld keeps --
    across the 1,330 .dae files converted, the raw file's bounds and the lock's
    agreed exactly. The centroid is held too, unless the weld dropped
    triangles: a doubled face's copy takes its area with it, which moves the
    centroid however the GLB sits (as ``convert``'s weld check allows). A
    source pycollada cannot read is not checked: the GLB is still held to its
    lock. ``coloured``: the GLB is yours, or has changed since it was recorded,
    both of which ``convert`` keeps, so the advice is to start again from a new
    conversion.
    """
    if source.suffix.lower() != ".dae" or not source.is_file():
        return None
    axis = _up_axis(source) or "Y_UP"
    if axis == "Z_UP":
        return None
    try:
        read = dae_stats(source)
    except Exception:  # noqa: BLE001 - a cross-check: a source it cannot read is not one
        return None
    if not read["triangles"] or not recorded:
        return None
    moved = placement(read, recorded, tolerance,
                      centroid=read["triangles"] == recorded.get("triangles"))
    if not moved:
        return None
    advice = ("convert keeps a GLB that is yours or has changed since it was recorded, so "
              "delete it, convert it again and colour the new one" if coloured
              else "convert it again with --force")
    return (f"placement: not where RViz and Gazebo put {source.name}, which declares {axis}: "
            + "; ".join(moved) + f"; {advice}")


def _kept_by_convert(glb: Path, entry: dict) -> bool:
    """Whether ``convert --force`` would leave ``glb`` as it is: one recorded as
    yours, or one whose bytes are not the lock's."""
    if entry.get("materials") == locks.USER:
        return True
    try:
        return glb.is_file() and sha256(glb) != entry.get("sha256")
    except OSError:
        return False


def _source_notes(lock: locks.Lock, entry: dict) -> list[str]:
    source = lock.source_of(entry)
    if not source.is_file():
        return [f"its source {entry.get('source')} is not there: checked against the "
                f"conversion the lock records"]
    if not source_unchanged(source, entry.get("source_sha256")):
        return [f"its source {entry.get('source')} has changed since it was converted: "
                f"the GLB holds the old mesh"]
    return []


def _find(glb: Path) -> tuple[locks.Lock, dict] | str:
    try:
        found = locks.find(glb)
    except locks.LockError as exc:
        return str(exc)
    if found is None:
        return f"no {locks.LOCK_NAME} above it records it: convert it first"
    return found


def _adopt(lock: locks.Lock, glb: Path, entry: dict, digest: str) -> None:
    """Record ``glb`` as the file hashing to ``digest``, and as yours.
    The conversion's measurements stay."""
    lock.put(glb, dict(entry, sha256=digest, materials=locks.USER))
    lock.save()


def verify(glbs: list[Path], *, record: bool = True, tolerance: Tolerance = DEFAULT,
           weighted_normals: float | None = None,
           replace_angle: bool = False) -> list[Checked]:
    """Check each GLB against its lock; with ``record``, keep the ones that pass as yours.

    ``weighted_normals``: the GLBs were shaded again with normals weighted by face
    area, edges sharp above this angle: hold them to that, and record it. One
    recorded at another angle fails, unless ``replace_angle``: a mesh with no edge
    between the two passes at both, so passing does not show which was meant.

    One GLB that cannot be read -- nor its source -- fails alone: the rest
    are still checked."""
    results = []
    for glb in glbs:
        glb = glb.resolve()
        try:
            results.append(_verify_one(glb, record, tolerance, weighted_normals,
                                       replace_angle))
        except OSError as exc:
            results.append(Checked(str(glb), "failed", [f"could not be read: {exc}"]))
    return results


def _verify_one(glb: Path, record: bool, tolerance: Tolerance,
                weighted_normals: float | None = None,
                replace_angle: bool = False) -> Checked:
    found = _find(glb)
    if isinstance(found, str):
        return Checked(str(glb), "failed", [found])
    lock, entry = found
    # A shading the lock does not have yet: the hash alone cannot vouch for it.
    recorded = entry.get("weighted_normals")
    reshaded = weighted_normals is not None and weighted_normals != recorded
    if reshaded and recorded is not None and not replace_angle:
        return Checked(str(glb), "failed", [
            f"recorded with normals weighted at {recorded:g} degrees, not "
            f"{weighted_normals:g}: if you shaded it again, add --replace-angle"],
            materials=entry.get("materials"), lock=str(lock.path))
    if reshaded:
        entry = dict(entry, weighted_normals=weighted_normals)
    result = Checked(str(glb), "failed", notes=_source_notes(lock, entry),
                     lock=str(lock.path))
    # A gate from before the placement check (#45) passed GLBs turned off their
    # link. Held against the source as it is, so not when it has changed.
    source = lock.source_of(entry)
    misplaced = None if result.notes else placement_problem(
        source, entry.get("geometry") or {}, tolerance, coloured=_kept_by_convert(glb, entry))
    if not glb.is_file():
        result.problems.append("the GLB is not there")
    elif (digest := sha256(glb)) == entry.get("sha256") and not reshaded:
        # Byte for byte what passed the gate, or a check like this one -- but a
        # gate from before the face limit (#68) passed GLBs that crash RViz.
        if (too_large := primitive_problem(glb)):
            result.problems.append(too_large)
        if misplaced:
            result.problems.append(misplaced)
        if not result.problems:
            result.status = "unchanged"
    else:
        result.problems = check(glb, entry, tolerance) + ([misplaced] if misplaced else [])
        if not result.problems:
            # The hash recorded is the one checked: read again here, so a
            # GLB replaced during the check is not recorded as the one
            # that passed. A change after this is one the lock does not
            # have, which convert keeps and verify checks again.
            try:
                if sha256(glb) != digest:
                    result.problems.append("the GLB changed while it was being checked")
            except OSError as exc:
                result.problems.append(f"the GLB could not be read again after the "
                                       f"check: {exc}")
        if not result.problems:
            result.status = "verified"
            if record:
                try:
                    _adopt(lock, glb, entry, digest)
                except (OSError, locks.LockError) as exc:
                    result.status = "failed"
                    result.problems.append(f"passed, but could not be recorded: {exc}")
                else:
                    entry = lock.get(glb)
            else:
                result.notes.append("not recorded (--no-record): convert still treats it "
                                    "as a change to keep, unrecorded")
    result.materials = entry.get("materials")
    return result


def fork_glbs(root: Path, fork: str) -> list[Path]:
    """Every GLB a fork's lock records."""
    lock = locks.Lock.load(root / "src" / fork)
    return [lock.dir / key for key in sorted(lock.entries)]


class EditError(RuntimeError):
    pass


def _said(log: Path) -> str:
    """The last ``meshkit:`` line edit.py left in ``log``, as ``: <it>``; else nothing."""
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    said = [line[line.index("meshkit: ") + len("meshkit: "):] for line in lines
            if "meshkit: " in line]
    return f": {said[-1]}" if said else ""


def edit(glb: Path, blender: Blender, *, workdir: Path, script: Path | None = None,
         tolerance: Tolerance = DEFAULT, progress=print) -> Checked:
    """Open ``glb`` in Blender to colour, then put it back only if it passes ``check``.

    Blender opens a .blend made from the GLB; save it and close Blender, and
    meshkit exports it with the conversion's own glTF options -- same axes,
    normals and names -- checks it, and only then replaces the GLB and records
    it as yours. With ``script``, the script runs on the .blend headless
    instead of a person in the window: a recolouring done by code.

    The work stays in ``workdir``, the .blend included, whatever happens.
    """
    glb = glb.resolve()
    found = _find(glb)
    if isinstance(found, str):
        raise EditError(found)
    lock, entry = found
    # Colouring a GLB that sits off its link would only make it yours: convert
    # keeps it then, and the next verify fails it.
    if not _source_notes(lock, entry) and (misplaced := placement_problem(
            lock.source_of(entry), entry.get("geometry") or {}, tolerance,
            coloured=_kept_by_convert(glb, entry))):
        raise EditError(misplaced)
    original = sha256(glb)
    workdir.mkdir(parents=True, exist_ok=True)
    # Named so that no workdir, the GLB's own directory included, puts the
    # export over the GLB: neither name can be ``<stem>.glb``.
    blend, staged = workdir / f"{glb.stem}.blend", workdir / f"{glb.stem}.edited.glb"

    code = run_script(blender, EDIT_SCRIPT, ["--glb", str(glb), "--save", str(blend)],
                      log_path=workdir / "open.log")
    if code or not blend.is_file():
        raise EditError(f"Blender could not open the GLB (exit {code}){_said(workdir / 'open.log')}"
                        f"; see {workdir / 'open.log'}")

    export = ["--blend", str(blend), "--export", str(staged)]
    window_notes = []
    if script is None:
        saved = blend.stat().st_mtime_ns
        progress(f"opening {blend.name} in Blender: colour it, save it, and close Blender")
        # The window is yours: your preferences and add-ons, not a factory startup.
        code = subprocess.run([str(blender.path), str(blend)], check=False).returncode
        if blend.stat().st_mtime_ns == saved:
            if code:
                # Not "you saved nothing": a Blender that could not open a
                # window -- no display, a broken install -- ends here too.
                raise EditError(f"Blender exited {code} without saving {blend.name}; if no "
                                f"window opened, it could not open one here. The GLB is as "
                                f"it was; --script colours without a window")
            return Checked(str(glb), "unchanged", notes=["the .blend was not saved: "
                                                         "nothing to put back"],
                           materials=entry.get("materials"), lock=str(lock.path))
        if code:
            # What was saved is checked like any other: a crash after the save
            # loses nothing the check would not catch.
            window_notes.append(f"Blender exited {code} after {blend.name} was saved; "
                                f"the saved .blend is what was checked")
    else:
        export += ["--run", str(script.resolve())]
    code = run_script(blender, EDIT_SCRIPT, export, log_path=workdir / "export.log")
    if code or not staged.is_file():
        raise EditError(f"Blender could not export the .blend (exit {code})"
                        f"{_said(workdir / 'export.log')}; see {workdir / 'export.log'}. "
                        f"Your work is in {blend}")

    # Blender's glTF importer joins a mesh's primitives, and its exporter writes
    # one per material: a GLB split by convert comes back whole (#68).
    try:
        split_primitives(staged)
    except (SplitError, OSError, KeyError, TypeError, ValueError):
        pass  # check() says so: primitive_problem cannot count, or counts too many
    result = Checked(str(glb), "failed", problems=check(staged, entry, tolerance),
                     notes=window_notes + _source_notes(lock, entry), lock=str(lock.path))
    # Blender may have been open for an hour: whatever changed the GLB since
    # it was read is not written over.
    if not result.problems and sha256(glb) != original:
        result.problems.append("the GLB changed while it was open in Blender; it is "
                               "left as it now is")
    if result.problems:
        result.notes.append(f"the GLB is as it was; your work is in {blend}, and the export "
                            f"that failed is {staged}")
        result.materials = entry.get("materials")
        return result
    # The lock first, read again for anything recorded meanwhile; then the GLB.
    # Should the GLB not go in, the entry goes back: a lock never says yours of
    # a file that is not.
    found = _find(glb)
    if isinstance(found, str):
        raise EditError(f"{found}; the GLB is as it was, your work is in {blend}")
    lock, before = found
    try:
        _adopt(lock, glb, before, sha256(staged))
    except (OSError, locks.LockError) as exc:
        raise EditError(f"the lock could not be written: {exc}; the GLB is as it was, your "
                        f"work is in {blend}") from None
    published = False
    try:
        _publish(staged, glb)
        published = True
    except OSError as exc:
        raise EditError(f"the GLB could not be written: {exc}; it is as it was, and your "
                        f"work is in {blend}") from None
    finally:
        # However the publish ended -- an error, a Ctrl-C -- a GLB that did not
        # go in takes its record back with it.
        if not published:
            lock.put(glb, before)
            lock.save()
    result.status = "verified"
    result.materials = locks.USER
    return result


def default_workdir(root: Path, glb: Path) -> Path:
    """A new directory of its own: two edits of one name in one second do not share it."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    parent = root / "out" / "meshkit"
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"edit-{glb.stem}-{stamp}-", dir=parent))
