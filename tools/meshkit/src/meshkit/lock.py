"""``meshkit.lock.json``: what meshkit wrote, so a GLB coloured by hand is never written over.

One lock per fork, at its root, beside the GLBs it describes (under ``--out``,
at the root's mirror there), so a fork carries its record with its GLBs. For
each GLB it holds:

* ``source`` and ``source_sha256``: the mesh it was converted from, relative
  to the lock, and that file's hash at the time;
* ``sha256``: the GLB as it was last written or verified;
* ``materials``: ``meshkit`` when the GLB is as meshkit wrote it, ``user`` once
  ``meshkit verify`` or ``meshkit edit`` has recorded a change of yours;
* what ``verify`` holds an edited GLB to: ``geometry`` (``external.glb_geometry``,
  its digest exact), ``normals``, ``smooth_angle`` and ``normal_deviation``.
  These are the conversion's, and stay so through every edit.

``convert`` reads it before writing anything: it never replaces a GLB whose
``materials`` is ``user``, nor one whose hash is no longer the recorded one --
a change not yet recorded, which may be yours -- with or without ``--force``.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

LOCK_NAME = "meshkit.lock.json"
SCHEMA = 1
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


class Lock:
    """One lock file, read whole and written whole."""

    def __init__(self, path: Path, entries: dict[str, dict] | None = None):
        self.path = path
        self.entries: dict[str, dict] = entries or {}
        self.dirty = False      # changed since read: for a caller that saves in batches

    @property
    def dir(self) -> Path:
        return self.path.parent

    @classmethod
    def load(cls, directory: Path) -> Lock:
        path = directory / LOCK_NAME
        if not path.is_file():
            return cls(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise LockError(f"{path}: not readable as JSON: {exc}") from None
        schema = data.get("schema") if isinstance(data, dict) else None
        if schema != SCHEMA:
            raise LockError(f"{path}: schema {schema!r}, meshkit reads {SCHEMA}")
        meshes = data.get("meshes")
        if not isinstance(meshes, dict):
            raise LockError(f"{path}: no 'meshes' table")
        return cls(path, meshes)

    def key(self, glb: Path) -> str:
        return _relative(glb, self.dir)

    def get(self, glb: Path) -> dict | None:
        return self.entries.get(self.key(glb))

    def put(self, glb: Path, entry: dict) -> None:
        self.entries[self.key(glb)] = entry

    def source_of(self, entry: dict) -> Path:
        return self.dir / entry["source"]

    def save(self) -> None:
        """Written whole beside itself, then renamed over: never half a lock."""
        text = json.dumps({"schema": SCHEMA, "meshes": dict(sorted(self.entries.items()))},
                          indent=2, sort_keys=True, allow_nan=False) + "\n"
        self.dir.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(prefix=f".{LOCK_NAME}.", suffix=".tmp", dir=self.dir)
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
            os.replace(name, self.path)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise


def find(glb: Path) -> tuple[Lock, dict] | None:
    """The nearest lock above ``glb`` that records it, and its entry; None if none does."""
    glb = glb.resolve()
    for directory in glb.parents:
        if (directory / LOCK_NAME).is_file():
            lock = Lock.load(directory)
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
