"""``meshkit.lock.json``: what meshkit wrote, so a GLB coloured by hand is never written over.

One lock per fork, at its root, beside the GLBs it describes (under ``--out``,
at the root's mirror there), so a fork carries its record with its GLBs. For
each GLB it holds:

* ``source`` and ``source_sha256``: the mesh it was converted from, relative
  to the lock, and that file's hash at the time, with CRLF folded to LF so it
  is the same on every checkout (``convert.source_sha256``; a lock from before
  that holds the hash of a CRLF checkout, which still counts);
* ``sha256``: the GLB as it was last written or verified;
* ``materials``: ``meshkit`` when the GLB is as meshkit wrote it, ``user`` once
  ``meshkit verify`` or ``meshkit edit`` has recorded a change of yours;
* what ``verify`` holds an edited GLB to: ``geometry`` (``external.glb_geometry``,
  its digest exact), ``normals``, ``smooth_angle`` and ``normal_deviation``.
  These are the conversion's, and stay so through every edit;
* ``weighted_normals``, only on a GLB ``verify --weighted-normals`` recorded: the
  angle of the shading it has instead of the conversion's (``external.smoothing_error``,
  weighting "area"), which every later ``verify`` holds it to.

``convert`` reads it before writing anything: it never replaces a GLB whose
``materials`` is ``user``, nor one whose hash is no longer the recorded one --
a change not yet recorded, which may be yours -- with or without ``--force``.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

LOCK_NAME = "meshkit.lock.json"
# 2: GLBs written Z-up. A lock of schema 1 records Y-up GLBs, which no
# description should point at; refused, so none of them is kept or verified.
SCHEMA = 2
MESHKIT, USER = "meshkit", "user"


class LockError(ValueError):
    pass


def lock_dir(root: Path, source: Path, output: Path, out_dir: Path | None) -> Path:
    """The directory whose lock records ``output``: its fork's root, else its own.

    A fork is a directory under ``root/src``; under ``out_dir`` its mirror. A
    source outside every fork (``--file`` elsewhere) has its lock beside the GLB.
    """
    try:
        relative = source.resolve().relative_to((root / "src").resolve())
    except ValueError:
        return output.parent
    if len(relative.parts) < 2:
        return output.parent
    fork_root = root / "src" / relative.parts[0]
    return fork_root if out_dir is None else out_dir / fork_root.relative_to(root)


def _relative(path: Path, base: Path) -> str:
    """``path`` relative to ``base``, with forward slashes; absolute across drives."""
    try:
        return Path(os.path.relpath(path.resolve(), base.resolve())).as_posix()
    except ValueError:   # another drive, on Windows
        return path.resolve().as_posix()


# What every entry must hold, and of what type: a caller reads these unguarded,
# and an entry it cannot read must not pass for one that lets it replace a GLB.
REQUIRED = {"source": str, "source_sha256": str, "sha256": str, "materials": str,
            "geometry": dict}


def _entry_problem(key, entry) -> str | None:
    if not isinstance(key, str) or not key:
        return f"a mesh key {key!r} is not a path"
    if not isinstance(entry, dict):
        return f"{key}: not a table"
    for name, kind in REQUIRED.items():
        if not isinstance(entry.get(name), kind):
            return f"{key}: {name} is {entry.get(name)!r}, not a {kind.__name__}"
    if entry["materials"] not in (MESHKIT, USER):
        return f"{key}: materials is {entry['materials']!r}, not {MESHKIT!r} or {USER!r}"
    if not isinstance(entry["geometry"].get("digest"), str):
        return f"{key}: geometry has no digest"
    # Read as numbers by verify; None is read as "not measured", and fails there.
    deviation = entry.get("normal_deviation")
    if deviation is not None and not (isinstance(deviation, list)
                                      and all(map(_finite, deviation))):
        return f"{key}: normal_deviation is {deviation!r}, not a list of numbers"
    for name in ("smooth_angle", "weighted_normals"):
        angle = entry.get(name)
        if angle is not None and not _finite(angle):
            return f"{key}: {name} is {angle!r}, not a number"
    return None


def _finite(value) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:   # a JSON integer past any float: 10**400
        return False


# Seconds to wait for another meshkit to finish writing a lock.
WAIT = 30.0


@contextmanager
def _writing(path: Path, wait: float | None = None):
    """Hold ``<lock>.writing`` -- made only if absent, by any process -- for one
    read, merge and replace. Two saves that overlap would otherwise each read
    the file before the other replaced it, and the second would drop the
    first's entries."""
    wait = WAIT if wait is None else wait
    marker = path.with_name(path.name + ".writing")
    deadline = time.monotonic() + wait
    while True:
        try:
            handle = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            if time.monotonic() > deadline:
                raise LockError(f"{path}: another meshkit has been writing it for {wait:g} s, "
                                f"or one stopped part-way; if none is running, delete "
                                f"{marker}") from None
            time.sleep(0.05)
    try:
        os.close(handle)
        yield
    finally:
        os.unlink(marker)


class Lock:
    """One lock file, read whole; on saving, the entries put here go over the file's."""

    def __init__(self, path: Path, entries: dict[str, dict] | None = None):
        self.path = path
        self.entries: dict[str, dict] = entries or {}
        self._put: set[str] = set()     # keys this object changed, which save() writes
        self._on_disk: set[str] = set(self.entries)     # as last read or written

    @property
    def dirty(self) -> bool:
        """Changed since read or saved: for a caller that saves in batches."""
        return bool(self._put)

    @property
    def pending(self) -> frozenset[str]:
        """The keys put since the last save: what a failed save leaves unrecorded."""
        return frozenset(self._put)

    def had_entry(self, key: str) -> bool:
        """Whether the file held ``key`` when last read or written."""
        return key in self._on_disk

    @property
    def dir(self) -> Path:
        return self.path.parent

    @classmethod
    def load(cls, directory: Path) -> Lock:
        path = directory / LOCK_NAME
        if not os.path.lexists(path):
            return cls(path)
        # Anything else at that name -- a directory, a broken link -- is not
        # "no lock": read as one, every GLB it may record could be replaced.
        if not path.is_file():
            raise LockError(f"{path}: not a regular file")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise LockError(f"{path}: not readable as JSON: {exc}") from None
        schema = data.get("schema") if isinstance(data, dict) else None
        if schema == 1:
            # Nothing can be converted under it, and once it is gone nothing
            # records which GLBs were coloured: so note those first.
            raise LockError(f"{path}: schema 1, from before meshkit wrote GLBs Z-up: the GLBs "
                            f"it records are Y-up. Note the ones it marks \"materials\": "
                            f"\"user\" -- yours, coloured -- then delete this lock, run "
                            f"meshkit convert --force, and colour those again")
        if schema != SCHEMA:
            raise LockError(f"{path}: schema {schema!r}, meshkit reads {SCHEMA}")
        meshes = data.get("meshes")
        if not isinstance(meshes, dict):
            raise LockError(f"{path}: no 'meshes' table")
        for key, entry in meshes.items():
            problem = _entry_problem(key, entry)
            if problem:
                raise LockError(f"{path}: {problem}")
        return cls(path, meshes)

    def key(self, glb: Path) -> str:
        return _relative(glb, self.dir)

    def get(self, glb: Path) -> dict | None:
        return self.entries.get(self.key(glb))

    def put(self, glb: Path, entry: dict) -> None:
        key = self.key(glb)
        self.entries[key] = entry
        self._put.add(key)

    def source_of(self, entry: dict) -> Path:
        return self.dir / entry["source"]

    def save(self) -> None:
        """The file as it is now, with this object's entries over it.

        Read again first, so an entry another ``verify`` or ``edit`` recorded
        since this one was read -- during a long Blender run, say -- is kept,
        not written back to what it was. The read, merge and replace hold
        ``_writing``, so a save that overlaps waits for this one. Written whole
        beside itself, then renamed over: never half a lock.
        """
        self.dir.mkdir(parents=True, exist_ok=True)
        with _writing(self.path):
            current = Lock.load(self.dir).entries
            current.update({key: self.entries[key] for key in self._put})
            text = json.dumps({"schema": SCHEMA, "meshes": dict(sorted(current.items()))},
                              indent=2, sort_keys=True, allow_nan=False) + "\n"
            handle, name = tempfile.mkstemp(prefix=f".{LOCK_NAME}.", suffix=".tmp",
                                            dir=self.dir)
            try:
                with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(text)
                os.replace(name, self.path)
            except BaseException:
                Path(name).unlink(missing_ok=True)
                raise
        self.entries = current
        self._on_disk = set(current)
        self._put.clear()


def find(glb: Path) -> tuple[Lock, dict] | None:
    """The nearest lock above ``glb`` that records it, and its entry; None if none does."""
    glb = glb.resolve()
    for directory in glb.parents:
        if os.path.lexists(directory / LOCK_NAME):
            lock = Lock.load(directory)     # raises for one that is not a readable lock
            entry = lock.get(glb)
            if entry is not None:
                return lock, entry
    return None


def entry(*, source: Path, lock: Lock, source_sha256: str, sha256: str, normals: str,
          smooth_angle: float | None, geometry: dict, normal_deviation: list[float] | None,
          meshkit: str) -> dict:
    """A freshly converted GLB's record: as meshkit wrote it."""
    return {
        "source": _relative(source, lock.dir),
        "source_sha256": source_sha256,
        "sha256": sha256,
        "materials": MESHKIT,
        "normals": normals,
        "smooth_angle": smooth_angle,
        "geometry": geometry,
        "normal_deviation": normal_deviation,
        "meshkit": meshkit,
    }
