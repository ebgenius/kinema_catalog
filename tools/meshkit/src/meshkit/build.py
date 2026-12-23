"""``meshkit build``: a family of the catalog as a release zip.

The ``-glb`` zip is a ROS 2 package, ``kinema_catalog_<family>``, for RViz,
Gazebo and the other ROS tools (#26). It holds:

- one flat URDF per entry, rendered with the entry's own arguments, in
  ``urdf/``; and the same with each glTF mesh turned back, in
  ``urdf/rviz_lyrical/``, for RViz from Lyrical on, which turns every glTF
  mesh as it loads it (ros2/rviz#1482; ``docker/rviz_description.py``);
- every file those URDFs name, as the fork has it: ``.glb`` visuals with
  their smoothing baked in, collision meshes as they were, the textures a
  mesh reads, the ros2_control YAML a plugin is given;
- the LICENSE files above each of those, up to its fork's root;
- the family's slice of ``catalog.json``.

Every file keeps its place in its fork, under a folder named for the fork
(``src/kuka_robot_descriptions/x`` is ``kuka_robot_descriptions/x``; one kept
beside the forks, under ``descriptions/``, is ``catalog/descriptions/x``), and
every reference to one becomes ``package://kinema_catalog_<family>/...``.

A flat URDF rendered here names files by this machine's absolute paths, and
those must never ship. A reference the package cannot carry refuses the build,
and no zip is written: a path outside the catalog, one under it that is not
there, a ``package://`` no fork has or several forks could mean, a file a mesh
reads that is missing or would not be reached from the mesh's copy. Built files
never go into git: the default output is ``dist/``, which git ignores.
"""

from __future__ import annotations

import copy
import html
import importlib.util
import json
import os
import posixpath
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote
from xml.sax.saxutils import escape

from meshkit.catalog import SCHEMA_VERSION, frame_problems
from meshkit.catalog import load as load_catalog
from meshkit.scan import Scanner, mesh_base, strip_file_uri

MESH_SUFFIXES = (".dae", ".stl", ".obj", ".glb", ".gltf")
# The formats a ROS package carries: an MJCF entry is for Kinema, and RViz and
# Gazebo cannot read it, so the -glb zip leaves it out.
ROS_FORMATS = ("urdf", "xacro")
PREFIX = "kinema_catalog_"
# A zip's entries carry this date, so that building the same tree twice
# gives the same bytes.
EPOCH = (1980, 1, 1, 0, 0, 0)
LICENCE_NAMES = re.compile(r"^(licen[cs]e|copying)([._-].*)?$", re.IGNORECASE)
_DRIVE = re.compile(r"^/?([A-Za-z]:[/\\].*)$")
_PACKAGE = re.compile(r"^package://([^/]+)/(.+)$")
# The last part of a path that names a file: a ROS topic or namespace
# (``/camera/depth/points``) or a device (``/dev/ttyUSB0``) has no suffix.
_SUFFIXED = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,5}$")
# What a package.xml's <version> takes (REP 149).
_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


class BuildError(RuntimeError):
    pass


def package_name(family: str) -> str:
    name = PREFIX + family
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise BuildError(f"family {family!r} does not make a ROS package name: {name}")
    return name


def check_version(version: str) -> str:
    if not _VERSION.fullmatch(version):
        raise BuildError(f"version {version!r} is not MAJOR.MINOR.PATCH, which "
                         "package.xml needs")
    return version


@dataclass
class _Package:
    root: Path                       # the catalog's root
    name: str
    scanner: Scanner
    # A file of the catalog -> where it goes in the package.
    files: dict[Path, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    def place(self, path: Path, who: str) -> str | None:
        """``path``'s place in the package, recorded to be copied; None, with a
        problem recorded, for a file outside the catalog."""
        path = path.resolve()
        if path in self.files:
            return self.files[path]
        if not path.is_relative_to(self.root):
            self.problems.append(f"{who}: {path} is outside the catalog, and the package "
                                 "cannot carry it")
            return None
        where = _where(path, self.root)
        self.files[path] = where
        mesh = path.relative_to(self.root).as_posix()
        try:
            companions = _companions(path)
        except _Unreadable as exc:
            self.problems.append(f"{mesh} {exc}, so the files it reads are not known")
            companions = []
        for written, companion in companions:
            self._companion(mesh, where, written, companion)
        return where

    def _companion(self, mesh: str, where: str, written: str, companion: Path) -> None:
        """A file a mesh reads, carried so that the mesh's copy still finds it."""
        who = f"{mesh} reads {written!r}"
        if _absolute(written):
            self.problems.append(f"{who}: an absolute path, which no copy of the mesh "
                                 "can reach")
            return
        if not companion.is_file():
            self.problems.append(f"{who}, which is not there")
            return
        placed = self.place(companion, who)
        if placed is None:
            return
        reached = posixpath.normpath(posixpath.join(posixpath.dirname(where),
                                                    written.replace("\\", "/")))
        if reached != placed:
            self.problems.append(f"{who}: its copy is {placed}, which the mesh's copy, "
                                 f"{where}, would not reach")

    def uri(self, path: Path, who: str) -> str | None:
        where = self.place(path, who)
        return None if where is None else f"package://{self.name}/{where}"


def _fork_of(path: Path, root: Path) -> str | None:
    """The fork ``path`` is in, if it is in one: under ``src/<fork>/``."""
    src = root / "src"
    if path.is_relative_to(src) and len(path.relative_to(src).parts) > 1:
        return path.relative_to(src).parts[0]
    return None


def _where(path: Path, root: Path) -> str:
    """A catalog file's place in the package: under its fork's folder, or
    under ``catalog/`` for one beside the forks (``src/x`` itself included,
    so that nothing lands at the package's top beside its package.xml)."""
    if _fork_of(path, root):
        return path.relative_to(root / "src").as_posix()
    return "catalog/" + path.relative_to(root).as_posix()


# The options a texture map statement of an MTL may take, and how many values
# each: what is left after them is the file's name, which may have spaces.
_MAP_OPTIONS = {"-blendu": 1, "-blendv": 1, "-bm": 1, "-boost": 1, "-cc": 1, "-clamp": 1,
                "-imfchan": 1, "-mm": 2, "-o": 3, "-s": 3, "-t": 3, "-texres": 1,
                "-type": 1}


def _map_file(line: str) -> str | None:
    """The file an MTL map statement (``map_Kd -s 1 1 1 skin one.png``) names."""
    words = line.split()[1:]
    while words and words[0].lower() in _MAP_OPTIONS:
        most = _MAP_OPTIONS[words.pop(0).lower()]
        taken = 0
        # -o, -s and -t take one to three numbers.
        while words and taken < most and (most != 3 or _number(words[0]) or taken == 0):
            words.pop(0)
            taken += 1
    return " ".join(words) or None


def _number(word: str) -> bool:
    try:
        float(word)
    except ValueError:
        return False
    return True


class _Unreadable(Exception):
    """A mesh whose companions cannot be read: it is not carried whole."""


# The formats that name other files. Everything else (.stl, .png, a .bin) is
# carried as it is, and not read here.
_NAMING = (".dae", ".obj", ".mtl", ".gltf", ".glb")


def _companions(path: Path) -> list[tuple[str, Path]]:
    """The files a mesh reads beside itself, each as the mesh writes it
    (decoded) and as a path: a DAE's images, an OBJ's material libraries and
    their maps, a glTF's (or a ``.glb``'s) external buffers and images.
    Raises ``_Unreadable`` for a mesh that cannot be read for them."""
    suffix = path.suffix.lower()
    if suffix not in _NAMING:
        return []
    try:
        if suffix == ".glb":
            names = _gltf_names(_glb_json(path))
        else:
            text = path.read_text(encoding="utf-8", errors="replace")
            names = _named_in(suffix, text, path.parent)
    except OSError as exc:
        raise _Unreadable(f"cannot be read: {exc}") from None
    found = []
    for name in names:
        if not isinstance(name, str) or not name.strip() or name.strip().startswith("data:"):
            continue
        name = strip_file_uri(name.strip())
        if "://" in name:
            continue
        if suffix in (".dae", ".gltf", ".glb"):     # URIs, which may be percent-encoded
            name = unquote(name)
        candidate = Path(name) if _absolute(name) else path.parent / name
        found.append((name, candidate))
    return found


def _uncommented(line: str) -> str:
    """An OBJ or MTL line without its ``#`` comment."""
    return line.split("#", 1)[0].strip()


def _named_in(suffix: str, text: str, folder: Path) -> list:
    if suffix == ".dae":
        # An <image>'s <init_from> is a file (in COLLADA 1.5, inside a <ref>); a
        # <surface>'s names an <image> by its id. The text is XML character
        # data: a CDATA section, or entities such as &amp;.
        names = []
        for image in re.findall(r"<image\b.*?</image>", text, re.DOTALL):
            for value in re.findall(r"<init_from>(.*?)</init_from>", image, re.DOTALL):
                value = re.sub(r"</?ref>", "", value).strip()
                cdata = re.fullmatch(r"<!\[CDATA\[(.*)\]\]>", value, re.DOTALL)
                names.append(cdata.group(1) if cdata else html.unescape(value))
        return names
    if suffix == ".obj":
        # One mtllib line may name several libraries, space-separated; but a
        # line that is one file's name, spaces and all, is that file.
        names = []
        for line in re.findall(r"^\s*mtllib\s+(.+?)\s*$", text, re.MULTILINE):
            line = _uncommented(line)
            names += [line] if (folder / line).is_file() else line.split()
        return names
    if suffix == ".mtl":
        lines = [_uncommented(line) for line in text.splitlines()]
        return [_map_file(line) for line in lines
                if line.lower().startswith(("map_", "bump", "disp", "decal", "norm"))
                and len(line.split()) > 1]
    try:
        document = json.loads(text)
    except (ValueError, RecursionError) as exc:     # RecursionError: nested too deep
        raise _Unreadable(f"is not JSON: {exc}") from None
    return _gltf_names(document)


def _glb_json(path: Path):
    """A ``.glb``'s JSON chunk, read without the binary that follows it."""
    with path.open("rb") as handle:
        head = handle.read(20)
        if len(head) < 20 or head[:4] != b"glTF" or head[16:20] != b"JSON":
            raise _Unreadable("is not a GLB with a JSON chunk")
        chunk = handle.read(int.from_bytes(head[12:16], "little"))
    try:
        return json.loads(chunk)
    except (ValueError, RecursionError) as exc:     # RecursionError: nested too deep
        raise _Unreadable(f"has a JSON chunk that is not JSON: {exc}") from None


def _gltf_names(document) -> list:
    if not isinstance(document, dict):
        raise _Unreadable("is not a glTF document")
    names = []
    for key in ("buffers", "images"):
        items = document.get(key, [])
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            raise _Unreadable(f"has {key} that are not a list of objects")
        names += [item.get("uri") for item in items if "uri" in item]
    return names


def _absolute(name: str) -> bool:
    """``name`` is an absolute path, on any system: ``/x``, ``\\x`` or ``C:/x``."""
    return name.startswith(("/", "\\")) or bool(re.match(r"[A-Za-z]:", name))


def _local_path(text: str, root: Path, *, a_file: bool = False) -> Path | None:
    """The file of this machine ``text`` names, if it names one: a ``file://``
    URI or a drive path; an absolute path under the catalog, or that is a file,
    or whose last part has a file's suffix. ``/camera/points`` and
    ``/dev/ttyUSB0`` are a topic and a device, not files. With ``a_file``, the
    value is known to name a file, and any absolute path does."""
    text = text.strip()
    uri = text.startswith("file://")
    text = strip_file_uri(text)
    drive = _DRIVE.match(text)
    if drive:
        text = drive.group(1)
    elif not text.startswith("/"):
        return None
    path = Path(text)
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError):
        return Path(text)
    if (uri or drive or a_file or resolved.is_relative_to(root) or resolved.is_file()
            or _SUFFIXED.search(path.name)):
        return resolved
    return None


def _rewrite(package: _Package, entry: dict, tree: ET.Element) -> None:
    """Every file reference in the rendered robot, pointed into the package."""
    scanner, root = package.scanner, package.root
    source = (root / entry["entry"]).resolve()
    row = {"path": entry["entry"], "mesh_base": entry.get("mesh_base")}
    base = mesh_base(root, row)
    where = entry["id"]
    meshes = set()
    for mesh in tree.iter("mesh"):
        name = mesh.get("filename")
        if not name:
            continue
        meshes.add(id(mesh))
        matches, reason = scanner.resolve(name, source, fork=entry["submodule"], base=base)
        if len(matches) == 1:
            uri = package.uri(matches[0], f"{where}: mesh {name!r}")
            if uri is not None:
                mesh.set("filename", uri)
        else:
            package.problems.append(
                f"{where}: mesh {name!r} " + (f"is ambiguous ({len(matches)} files)"
                                              if matches else f"not found: {reason}"))
    # Anything else that names a file: a plugin's <parameters>, a Gazebo
    # material script's <uri>, a plugin parameter's value.
    for element in tree.iter():
        values = [(k, v) for k, v in element.attrib.items()
                  if not (id(element) in meshes and k == "filename")]
        for key, value in values:
            new = _mapped(package, entry, value)
            if new is not None:
                element.set(key, new)
        if element.text and element.text.strip():
            new = _mapped(package, entry, element.text,
                          a_file=element.tag == "parameters")
            if new is not None:
                element.text = new


def _mapped(package: _Package, entry: dict, value: str, *,
            a_file: bool = False) -> str | None:
    """``value`` pointed into the package, or None to leave it as it is.
    ``a_file``: the value is known to name a file (a ros2_control
    ``<parameters>``), so a relative path is one too, read from the entry's
    folder."""
    where = entry["id"]
    stripped = value.strip()
    named = _PACKAGE.match(stripped)
    if named:
        return _package_file(package, entry, named.group(1), named.group(2), stripped)
    path = _local_path(stripped, package.root, a_file=a_file)
    if path is None and a_file and "://" not in stripped:
        path = (package.root / entry["entry"]).parent.joinpath(stripped).resolve()
    if path is None:
        return None
    if path.is_relative_to(package.root) and path.is_file():
        return package.uri(path, f"{where}: {stripped}")
    package.problems.append(f"{where}: {stripped} is a path on this machine that the "
                            "package cannot carry")
    return None


def _package_file(package: _Package, entry: dict, name: str, rest: str,
                  written: str) -> str | None:
    """A ``package://`` reference that is not a mesh's, pointed into the package:
    to the entry's own fork's package of that name if it has the file, as the
    scanner prefers for a mesh, else to the one package of that name that has it."""
    where = entry["id"]
    found = package.scanner.packages.get(name)
    if not found:
        package.problems.append(f"{where}: {written} names {name}, which no fork of "
                                "the catalog has")
        return None
    own = [p for p in found if p.fork == entry["submodule"]]
    # As written, and only if no package has that, percent-decoded.
    spellings = list(dict.fromkeys((rest, unquote(rest))))
    for group in (own, found):
        for spelling in spellings:
            targets = sorted({(p.root / spelling).resolve() for p in group}, key=str)
            targets = [t for t in targets if t.is_file()]
            if len(targets) == 1:
                return package.uri(targets[0], f"{where}: {written}")
            if len(targets) > 1:
                package.problems.append(
                    f"{where}: {written} could be {len(targets)} files, in "
                    + ", ".join(sorted({p.fork for p in group})))
                return None
    package.problems.append(f"{where}: {written} is not a file in the catalog")
    return None


def _licences(root: Path, paths, problems: list[str]) -> dict[str, Path]:
    """The LICENSE files above each of ``paths``, up to its fork's root (or the
    catalog's own, for a file kept beside the forks): each place in the
    package -> the file whose bytes go there. Kept by place, so two LICENSEs
    that are one file (a link to another) are both carried. One that is a link
    to a file outside the catalog, or to nothing, is a problem: it is not the
    catalog's to carry, or there is nothing to carry.

    ``paths`` are resolved, so the walk goes up real folders, not through a
    link; one outside the catalog is a problem, and not walked."""
    found: dict[str, Path] = {}
    for path in paths:
        if not path.is_relative_to(root):
            problems.append(f"{path} is outside the catalog, so its licence is not known")
            continue
        fork = _fork_of(path, root)
        top = root / "src" / fork if fork else root
        folder = path.parent
        while True:
            try:
                items = sorted(folder.iterdir())
            except OSError as exc:
                problems.append(f"{folder} cannot be read for its LICENSE: {exc}")
                break
            for item in items:
                if not LICENCE_NAMES.match(item.name):
                    continue
                rel = _where(item, root)
                if item.is_symlink() and not item.exists():
                    problems.append(f"{rel}: links to {os.readlink(item)}, which is not there")
                    continue
                if not item.is_file():
                    continue
                target = item.resolve()
                if not target.is_relative_to(root):
                    problems.append(f"{rel}: links to {target}, outside the catalog")
                    continue
                found[rel] = target
            if folder == top or folder == root or folder == folder.parent:
                break
            folder = folder.parent
    return found


def _unturn(root: Path):
    """``docker/rviz_description.py``'s ``unturn``: the launcher's own, so a
    zip and the launcher turn a mesh back the same way."""
    path = root / "docker" / "rviz_description.py"
    spec = importlib.util.spec_from_file_location("rviz_description", path)
    if spec is None or spec.loader is None:
        raise BuildError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        return module.unturn
    except Exception as exc:  # noqa: BLE001 - whatever stops it loading
        raise BuildError(f"cannot load {path}: {type(exc).__name__}: {exc}") from None


def _package_xml(name: str, family: str, version: str, licences: list[str]) -> str:
    lines = [
        '<?xml version="1.0"?>',
        '<package format="3">',
        f"  <name>{escape(name)}</name>",
        f"  <version>{escape(check_version(version))}</version>",
        f"  <description>The {escape(family)} robots of kinema_catalog: flat URDFs with "
        "glTF visuals.</description>",
        '  <maintainer email="kinema_catalog@users.noreply.github.com">'
        "kinema_catalog</maintainer>",
        *(f"  <license>{escape(licence)}</license>" for licence in licences),
        "  <buildtool_depend>ament_cmake</buildtool_depend>",
        "  <export>",
        "    <build_type>ament_cmake</build_type>",
        "  </export>",
        "</package>",
        "",
    ]
    return "\n".join(lines)


def _cmake_quoted(text: str) -> str:
    """One CMake argument, whatever is in it: a space or a ``;`` does not
    split a quoted argument, and ``\\``, ``"`` and ``$`` are escaped. A folder
    is given as ``./name``, so that one named like a keyword (``DESTINATION``)
    is not read as it."""
    return '"' + re.sub(r'([\\"$])', r"\\\1", text) + '"'


def _cmakelists(name: str, folders: list[str]) -> str:
    return "\n".join([
        "cmake_minimum_required(VERSION 3.10)",
        f"project({name} NONE)",
        "find_package(ament_cmake REQUIRED)",
        f"install(DIRECTORY {' '.join(_cmake_quoted('./' + f) for f in folders)} "
        "DESTINATION share/${PROJECT_NAME})",
        "install(FILES catalog.json DESTINATION share/${PROJECT_NAME})",
        "ament_package()",
        "",
    ])


def _readme(name: str, family: str, entries: list[dict], parameters: bool) -> str:
    lines = [
        f"# {name}",
        "",
        f"The {family} robots of [kinema_catalog](https://github.com/ebgenius/kinema_catalog), "
        "as a ROS 2 package: one flat URDF per robot under `urdf/`, every file they name "
        "beside them, kept where its fork keeps it, and the LICENSE files that cover them.",
        "",
        "```bash",
        "colcon build --packages-select " + name,
        "source install/setup.bash",
        f"ros2 run robot_state_publisher robot_state_publisher --ros-args -p "
        f"robot_description:=\"$(cat install/{name}/share/{name}/urdf/{entries[0]['id']}.urdf)\"",
        "```",
        "",
        "Use `urdf/rviz_lyrical/` instead in RViz from Lyrical on: it turns every glTF "
        "mesh 90 degrees as it loads it (ros2/rviz#1482), and those copies are turned "
        "back. Gazebo, and RViz on Jazzy and Kilted, read `urdf/` as it is.",
        "",
        "| Robot | URDF | Licence |",
        "|---|---|---|",
        *(f"| {e['name']} | `urdf/{e['id']}.urdf` | {e['licence']} |" for e in entries),
        "",
        "`catalog.json` is the catalog's own record of these robots, as its schema has it: "
        "`entry` and `mesh_base` are paths in kinema_catalog, at the commit each fork is "
        "pinned to. A robot's URDF here is `urdf/<id>.urdf`.",
        "",
    ]
    if parameters:
        lines += [
            "A ros2_control `<parameters>` file is named by `package://` like everything "
            "else, and `gz_ros2_control` reads that element as a plain path. To run "
            "the controllers in Gazebo, give it the installed file instead: "
            f"`$(ros2 pkg prefix {name})/share/{name}/...`.",
            "",
        ]
    return "\n".join(lines)


@dataclass
class Assembled:
    """A family's robots, every reference pointed into its ROS package."""
    root: Path
    name: str                        # the package's
    entries: list[dict]
    left_out: list[str]              # ids of the entries a ROS package cannot carry
    files: dict[str, Path]           # place in the package -> the file that goes there
    licences: dict[str, Path]        # the LICENSE files, the same way
    urdfs: dict[str, bytes]          # place in the package -> the flat URDF
    parameters: bool                 # a URDF names a ros2_control <parameters> file

    def catalog_json(self) -> bytes:
        """The entries' slice of ``catalog.json``, in the catalog's own shape, so
        that its schema and loader read it."""
        return (json.dumps({"schema_version": SCHEMA_VERSION, "entries": self.entries},
                           indent=2, ensure_ascii=False) + "\n").encode()


def assemble(root: Path, family: str, scanner: Scanner | None = None) -> Assembled:
    """``family``'s robots rendered and rewritten, with every file they name; refused
    if any entry cannot be carried whole."""
    root = root.resolve()
    name = package_name(family)
    everything = [e for e in load_catalog(root) if e["family"] == family]
    if not everything:
        raise BuildError(f"no catalog entry in family {family!r}")
    entries = [e for e in everything if e["format"] in ROS_FORMATS]
    left_out = [e["id"] for e in everything if e["format"] not in ROS_FORMATS]
    if not entries:
        raise BuildError(f"{family}: no URDF or xacro entry, so no ROS package to build")
    if scanner is None:
        scanner = Scanner(root, suffixes=MESH_SUFFIXES)
        scanner.index()
    package = _Package(root, name, scanner)
    urdfs: dict[str, bytes] = {}
    unturn = _unturn(root)
    parameters = False
    for entry in entries:
        row = {"id": entry["id"], "fork": entry["submodule"], "type": entry["format"],
               "path": entry["entry"], "args": entry["args"],
               "mesh_base": entry.get("mesh_base")}
        try:
            tree = ET.fromstring(scanner._render(row))
        except Exception as exc:  # noqa: BLE001 - xacro raises its own types
            package.problems.append(f"{entry['id']}: could not render: "
                                    f"{type(exc).__name__}: {exc}")
            continue
        # A frame that names no link would mount a tool nowhere (#27).
        package.problems += frame_problems(entry, tree)
        _rewrite(package, entry, tree)
        parameters = parameters or any(True for _ in tree.iter("parameters"))
        turned = copy.deepcopy(tree)
        try:
            for link in turned.iter("link"):     # as rviz_description.py's main does
                for element in [*link.findall("visual"), *link.findall("collision")]:
                    unturn(element)
        except Exception as exc:  # noqa: BLE001 - a bad <origin>, say
            package.problems.append(f"{entry['id']}: cannot turn its glTF meshes back for "
                                    f"RViz: {type(exc).__name__}: {exc}")
            continue
        for where, robot in ((f"urdf/{entry['id']}.urdf", tree),
                             (f"urdf/rviz_lyrical/{entry['id']}.urdf", turned)):
            ET.indent(robot)
            urdfs[where] = (b'<?xml version="1.0"?>\n'
                            + ET.tostring(robot, encoding="utf-8") + b"\n")
    # Above each entry's own file too: a robot of primitives names no file.
    covered = [*package.files, *((root / e["entry"]).resolve() for e in entries)]
    licences = _licences(root, covered, package.problems)
    if package.problems:
        problems = list(dict.fromkeys(package.problems))
        raise BuildError(f"{family}: not built, {len(problems)} problem(s):\n  "
                         + "\n  ".join(problems))
    return Assembled(root, name, entries, left_out,
                     {where: path for path, where in package.files.items()},
                     licences, urdfs, parameters)


def build_glb(root: Path, family: str, out: Path, *, version: str = "0.0.0",
              scanner: Scanner | None = None, progress=print) -> Path:
    """``<out>/<family>-glb.zip``; refused, with nothing written, if any entry
    cannot be carried whole."""
    check_version(version)
    built = assemble(root, family, scanner)
    name, entries = built.name, built.entries
    files = {**built.licences, **built.files}
    licences = sorted({e["licence"] for e in entries if e.get("licence")})
    folders = sorted({"urdf", *(w.split("/", 1)[0] for w in files)})
    generated = {
        "package.xml": _package_xml(name, family, version, licences).encode(),
        "CMakeLists.txt": _cmakelists(name, folders).encode(),
        "README.md": _readme(name, family, entries, built.parameters).encode(),
        "catalog.json": built.catalog_json(),
        **built.urdfs,
    }
    target = out / f"{family}-glb.zip"
    write_zip(target, name, generated, files)
    progress(f"{target}: {len(entries)} robots, {len(files)} files{left_out_note(built)}")
    return target


def left_out_note(built: Assembled) -> str:
    return f"; left out, not URDF: {', '.join(built.left_out)}" if built.left_out else ""


def write_zip(target: Path, folder: str, generated: dict[str, bytes],
              files: dict[str, Path]) -> None:
    """``target``, holding ``folder/`` with what was generated and the files given,
    each at its place. Written beside the target and moved over it whole: a failed
    build leaves the last good zip, not half of one."""
    out, partial = target.parent, None
    try:
        out.mkdir(parents=True, exist_ok=True)
        handle, partial = tempfile.mkstemp(prefix=f".{target.stem}-", suffix=".zip", dir=out)
        os.close(handle)
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as archive:
            for where, data in sorted(generated.items()):
                _add(archive, f"{folder}/{where}", data)
            for where, path in sorted(files.items()):
                _add(archive, f"{folder}/{where}", path.read_bytes())
        os.replace(partial, target)
    except OSError as exc:
        raise BuildError(f"{target.stem}: not built, cannot write {target}: {exc}") from None
    finally:
        if partial and os.path.exists(partial):
            os.remove(partial)


def _add(archive: zipfile.ZipFile, name: str, data: bytes) -> None:
    info = zipfile.ZipInfo(name, EPOCH)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    archive.writestr(info, data)


def families(root: Path) -> list[str]:
    """The families with a ROS package to build: one URDF or xacro entry at least."""
    return sorted({e["family"] for e in load_catalog(root) if e["format"] in ROS_FORMATS})
