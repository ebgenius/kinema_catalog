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
those must never ship: a path that cannot be mapped into the package -- one
outside the catalog, or one under it that is not there -- refuses the build,
and no zip is written. Built files never go into git: the default output is
``dist/``, which git ignores.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from meshkit.catalog import load as load_catalog
from meshkit.scan import Scanner, mesh_base, strip_file_uri

MESH_SUFFIXES = (".dae", ".stl", ".obj", ".glb", ".gltf")
PREFIX = "kinema_catalog_"
# A zip's entries carry this date, so that building the same tree twice
# gives the same bytes.
EPOCH = (1980, 1, 1, 0, 0, 0)
LICENCE_NAMES = re.compile(r"^(licen[cs]e|copying)([._-].*)?$", re.IGNORECASE)
_DRIVE = re.compile(r"^/?([A-Za-z]:[/\\].*)$")
_PACKAGE = re.compile(r"^package://([^/]+)/(.+)$")


class BuildError(RuntimeError):
    pass


def package_name(family: str) -> str:
    name = PREFIX + family
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise BuildError(f"family {family!r} does not make a ROS package name: {name}")
    return name


@dataclass
class _Package:
    root: Path                       # the catalog's root
    name: str
    scanner: Scanner
    # A file of the catalog -> where it goes in the package.
    files: dict[Path, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    def place(self, path: Path) -> str:
        """``path``'s place in the package, recorded to be copied."""
        path = path.resolve()
        if path not in self.files:
            src = self.root / "src"
            if path.is_relative_to(src):
                where = path.relative_to(src).as_posix()
            else:
                where = "catalog/" + path.relative_to(self.root).as_posix()
            self.files[path] = where
            for companion in _companions(path):
                if companion.is_file() and companion.resolve().is_relative_to(self.root):
                    self.place(companion)
        return self.files[path]

    def uri(self, path: Path) -> str:
        return f"package://{self.name}/{self.place(path)}"


def _companions(path: Path) -> list[Path]:
    """The files a mesh reads beside itself: a DAE's images, an OBJ's
    material library and its maps, a glTF's buffers and images. A ``.glb``
    carries its own."""
    suffix = path.suffix.lower()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    names: list[str] = []
    if suffix == ".dae":
        names = re.findall(r"<init_from>\s*([^<]+?)\s*</init_from>", text)
    elif suffix == ".obj":
        names = re.findall(r"^\s*mtllib\s+(.+?)\s*$", text, re.MULTILINE)
    elif suffix == ".mtl":
        names = [line.split()[-1] for line in text.splitlines()
                 if line.strip().lower().startswith(("map_", "bump", "disp", "decal", "norm"))
                 and len(line.split()) > 1]
    elif suffix == ".gltf":
        try:
            document = json.loads(text)
        except ValueError:
            return []
        names = [item.get("uri", "") for key in ("buffers", "images")
                 for item in document.get(key, [])]
    found = []
    for name in names:
        name = strip_file_uri(name.strip())
        if not name or name.startswith("data:") or "://" in name:
            continue
        candidate = Path(name) if Path(name).is_absolute() else path.parent / name
        found.append(candidate)
    return found


def _local_path(text: str, root: Path) -> Path | None:
    """The file of this machine ``text`` names, if it names one: an absolute
    path (``file://`` or not) that exists, or that is under the catalog."""
    text = strip_file_uri(text.strip())
    drive = _DRIVE.match(text)
    if drive:
        text = drive.group(1)
    elif not text.startswith("/"):
        return None
    path = Path(text)
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError):
        return None
    if resolved.is_relative_to(root) or drive or resolved.is_file():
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
            mesh.set("filename", package.uri(matches[0]))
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
            new = _mapped(package, where, value)
            if new is not None:
                element.set(key, new)
        if element.text and element.text.strip():
            new = _mapped(package, where, element.text)
            if new is not None:
                element.text = new


def _mapped(package: _Package, where: str, value: str) -> str | None:
    """``value`` pointed into the package, or None to leave it as it is."""
    stripped = value.strip()
    named = _PACKAGE.match(stripped)
    if named:
        found = package.scanner.packages.get(named.group(1))
        if not found:
            return None              # a package of ROS itself, resolved where it runs
        target = (found[0].root / named.group(2)).resolve()
        if target.is_file():
            return package.uri(target)
        package.problems.append(f"{where}: {stripped} is not a file in the catalog")
        return None
    path = _local_path(stripped, package.root)
    if path is None:
        return None
    if path.is_relative_to(package.root) and path.is_file():
        return package.uri(path)
    package.problems.append(f"{where}: {stripped} is a path on this machine that the "
                            "package cannot carry")
    return None


def _licences(root: Path, paths) -> dict[Path, str]:
    """The LICENSE files above each of ``paths``, up to its fork's root (or the
    catalog's own, for a file kept beside the forks)."""
    found: dict[Path, str] = {}
    src = root / "src"
    for path in paths:
        top = (src / path.relative_to(src).parts[0]) if path.is_relative_to(src) else root
        folder = path.parent
        while True:
            for item in sorted(folder.iterdir()):
                if item.is_file() and LICENCE_NAMES.match(item.name):
                    rel = (item.relative_to(src).as_posix() if item.is_relative_to(src)
                           else "catalog/" + item.relative_to(root).as_posix())
                    found[item.resolve()] = rel
            if folder == top or folder == folder.parent:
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
    spec.loader.exec_module(module)
    return module.unturn


def _package_xml(name: str, family: str, version: str, licences: list[str]) -> str:
    lines = [
        '<?xml version="1.0"?>',
        '<package format="3">',
        f"  <name>{name}</name>",
        f"  <version>{version}</version>",
        f"  <description>The {family} robots of kinema_catalog: flat URDFs with "
        "glTF visuals.</description>",
        '  <maintainer email="kinema_catalog@users.noreply.github.com">'
        "kinema_catalog</maintainer>",
        *(f"  <license>{licence}</license>" for licence in licences),
        "  <buildtool_depend>ament_cmake</buildtool_depend>",
        "  <export>",
        "    <build_type>ament_cmake</build_type>",
        "  </export>",
        "</package>",
        "",
    ]
    return "\n".join(lines)


def _cmakelists(name: str, folders: list[str]) -> str:
    return "\n".join([
        "cmake_minimum_required(VERSION 3.10)",
        f"project({name} NONE)",
        "find_package(ament_cmake REQUIRED)",
        f"install(DIRECTORY {' '.join(folders)} DESTINATION share/${{PROJECT_NAME}})",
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


def build_glb(root: Path, family: str, out: Path, *, version: str = "0.0.0",
              scanner: Scanner | None = None, progress=print) -> Path:
    """``<out>/<family>-glb.zip``; refused, with nothing written, if any entry
    cannot be carried whole."""
    root = root.resolve()
    name = package_name(family)
    entries = [e for e in load_catalog(root) if e["family"] == family]
    if not entries:
        raise BuildError(f"no catalog entry in family {family!r}")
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
        if entry["format"] not in ("urdf", "xacro"):
            package.problems.append(f"{entry['id']}: {entry['format']} is not a URDF")
            continue
        try:
            tree = ET.fromstring(scanner._render(row))
        except Exception as exc:  # noqa: BLE001 - xacro raises its own types
            package.problems.append(f"{entry['id']}: could not render: "
                                    f"{type(exc).__name__}: {exc}")
            continue
        _rewrite(package, entry, tree)
        parameters = parameters or any(True for _ in tree.iter("parameters"))
        turned = copy.deepcopy(tree)
        for link in turned.iter("link"):     # as rviz_description.py's main does
            for element in [*link.findall("visual"), *link.findall("collision")]:
                unturn(element)
        for where, robot in ((f"urdf/{entry['id']}.urdf", tree),
                             (f"urdf/rviz_lyrical/{entry['id']}.urdf", turned)):
            ET.indent(robot)
            urdfs[where] = (b'<?xml version="1.0"?>\n'
                            + ET.tostring(robot, encoding="utf-8") + b"\n")
    if package.problems:
        raise BuildError(f"{family}: not built, {len(package.problems)} problem(s):\n  "
                         + "\n  ".join(package.problems))
    files = dict(package.files)
    # Above each entry's own file too: a robot of primitives names no file.
    covered = [*files, *((root / e["entry"]).resolve() for e in entries)]
    files.update({p: w for p, w in _licences(root, covered).items() if p not in files})
    licences = sorted({e["licence"] for e in entries if e.get("licence")})
    folders = sorted({"urdf", *(w.split("/", 1)[0] for w in files.values())})
    generated = {
        "package.xml": _package_xml(name, family, version, licences).encode(),
        "CMakeLists.txt": _cmakelists(name, folders).encode(),
        "README.md": _readme(name, family, entries, parameters).encode(),
        "catalog.json": (json.dumps({"entries": entries}, indent=2, ensure_ascii=False)
                         + "\n").encode(),
        **urdfs,
    }
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{family}-glb.zip"
    # Written beside the target and moved over it whole: a failed build
    # leaves the last good zip, not half of one.
    handle, partial = tempfile.mkstemp(prefix=f".{family}-glb-", suffix=".zip", dir=out)
    os.close(handle)
    try:
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as archive:
            for where, data in sorted(generated.items()):
                _add(archive, f"{name}/{where}", data)
            for path, where in sorted(files.items(), key=lambda item: item[1]):
                _add(archive, f"{name}/{where}", path.read_bytes())
        os.replace(partial, target)
    finally:
        if os.path.exists(partial):
            os.remove(partial)
    progress(f"{target}: {len(entries)} robots, {len(files)} files")
    return target


def _add(archive: zipfile.ZipFile, name: str, data: bytes) -> None:
    info = zipfile.ZipInfo(name, EPOCH)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    archive.writestr(info, data)


def families(root: Path) -> list[str]:
    return sorted({e["family"] for e in load_catalog(root)})
