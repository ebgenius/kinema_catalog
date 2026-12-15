"""Provenance of the vendored COLLADA importer.

``blender_side/kinema_io/`` holds kinema's ``src/kinema/io/dae.py`` and the
``resolve.py`` it imports from, at a pinned commit, unchanged. They are
vendored rather than depended on because kinema is never pip-installed
(``package = false``), and importing kinema as a package would run
``kinema/__init__.py``, which registers the whole add-on. The two files only
need ``bpy``, ``mathutils``, ``collada`` and each other, so inside Blender
they are loaded by path as a package of their own (``job.load_importer``).

Converting through kinema's own importer is the point: a GLB made here should
look like the robot kinema imports. So a fix to the importer goes to kinema
first, and the file is then re-vendored from the commit that has it. Anything
else changing the file is drift, and ``meshkit convert`` refuses to run on it.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

REPOSITORY = "https://github.com/ebgenius/kinema"
UPSTREAM_PATH = "src/kinema/io/dae.py"
# The merge of ebgenius/kinema#189: a texture diffuse wired to Base Color, with
# its image loaded from beside the file (#45). It brings kinema#187 too: a mesh
# a robot description points at is read without a turn for its <up_axis>, as
# RViz and Gazebo read it (``apply_up_axis=False``), and kinema#176, one
# material per finish. Before them the pin was kinema#126's fac9fcae5e.
COMMIT = "72d37497e635d732ac001bdcddbccc84e5be3636"

_FOLDER = Path(__file__).parent / "blender_side" / "kinema_io"
# Each file at COMMIT, its path upstream and its sha256 with line endings
# normalised to LF, so that a CRLF checkout on Windows does not read as drift.
FILES = {
    _FOLDER / "dae.py": (
        "src/kinema/io/dae.py",
        "1469ab7ef6791330684646577948ebd845fcc81de01cd59da1555808e1232823"),
    _FOLDER / "resolve.py": (
        "src/kinema/io/resolve.py",
        "26883259550ecf42934d4b613b084e3b89389b92dada5fb5160bcc32fb88e7a5"),
}
#: The importer itself; the job loads it, and it imports ``resolve.py`` beside it.
VENDORED_FILE = _FOLDER / "dae.py"


def normalised_sha256(path: Path) -> str:
    """sha256 of a text file with CRLF folded to LF."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def importer_provenance() -> dict:
    """What the report records about the importer that produced a GLB."""
    files = {upstream: normalised_sha256(path) for path, (upstream, _) in FILES.items()}
    return {
        "repository": REPOSITORY,
        "path": UPSTREAM_PATH,
        "commit": COMMIT,
        "sha256": files[UPSTREAM_PATH],
        "files": files,
        "matches_pinned": all(files[upstream] == pinned for upstream, pinned in FILES.values()),
    }
