"""Which .dae files in the catalog are visual meshes, and which are not.

A mesh's role comes from where it is *referenced*, never from where it sits on
disk: only a third of the catalog's .dae files live under a ``visual/``
directory (Unitree keeps visuals in ``dae/``), so a path rule would convert
collision meshes and miss most visuals.

It works in two passes. The first reads the description sources statically --
no xacro, no ROS -- and maps every mesh reference to the files it can mean:

* URDF and xacro: ``<mesh filename="...">`` inside ``<visual>`` or
  ``<collision>``. xacro expressions (``${name}``, ``$(arg robot)``) vary per
  invocation, so each becomes a wildcard, and one reference can stand for many
  files -- ``.../${robot_type}/visual/${name}.dae`` covers every Franka arm's
  visuals at once, which is exactly the set wanted.
* YAML: Universal Robots names its meshes in config (``visual_parameters.yaml``)
  rather than in xacro; a ``.dae`` string under a ``visual`` key counts as a
  visual reference, resolved against a sibling ``package:`` key.

A reference that is all variable -- ``filename="${mesh}"`` -- would match every
file in sight, so it is reported as unresolved instead of being allowed to
claim anything. An unresolved visual reference means a mesh is not converted;
it never means the wrong one is.

* MJCF: a ``<mujoco>`` model, read by MuJoCo itself (``MjSpec``, parsed but not
  compiled, so a missing mesh is reported here rather than refused). MJCF has
  no ``<visual>``: a geom's role is its ``group``, after its default class is
  applied -- groups 3 to 5 hold collision geometry, by MuJoCo Menagerie's
  convention, and anything else is drawn, which is the rule Kinema's MJCF
  reader follows; a geom that collides (``contype`` or ``conaffinity``) is
  collision geometry too. A mesh's file is its ``<compiler meshdir>`` (or
  ``assetdir``) under the model's folder, as MuJoCo resolves it. A file another
  model includes is read through that model, not on its own: alone it lacks
  the compiler and default classes it is written against. A model another
  attaches is complete, and is read on its own too: the attaching one may take
  only a part of it, or none. MJCF is
  read in the forks the catalog takes MJCF entries from: in a fork it reads as
  URDF (unitree_ros, doosan-robot2), an MJCF file is simulation material whose
  geoms, often all in group 0, must not decide which meshes are visual.

Static reading has a ceiling: xArm builds every mesh path from macro
parameters (``${mesh_path}/${mesh_filename}.${mesh_suffix}``) whose values only
exist at the call site. So the second pass *renders* the robots in
``catalog.json`` -- xacro evaluated with xacrodoc, the engine kinema uses,
no ROS required -- and the rendered URDFs contribute exact references. (For
xArm they settle it the other way: its default ``mesh_suffix`` is ``stl``, so
its .dae files are not what the robot shows.) The two passes are unioned; the
static one still covers variants the manifest does not list.
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from meshkit.catalog import CatalogError, load as load_catalog

MESH_SUFFIX = ".dae"
# What `convert` takes: COLLADA, and since step 6 the formats with no shading of
# their own (STL) or only what an exporter happened to write (OBJ).
MESH_SUFFIXES = (".dae", ".stl", ".obj")
XML_SUFFIXES = (".urdf", ".xacro")
MJCF_SUFFIX = ".xml"
# MuJoCo Menagerie's convention for collision geometry, and the groups Kinema's
# MJCF reader puts in a link's collisions; every other geom it draws.
COLLISION_GROUPS = (3, 4, 5)
YAML_SUFFIXES = (".yaml", ".yml")
SKIP_DIRS = {".git", "build", "install", "log", "__pycache__", "node_modules"}

ROLES = ("visual", "collision", "other")

# ${...} and $(arg ...), $(env ...), $(eval ...) -- anything decided at xacro time.
# $(find pkg) is handled separately, because it can be resolved.
_VAR = re.compile(r"\$\{[^}]*\}|\$\((?!find\s)[^)]*\)")
_FIND = re.compile(r"\$\(find\s+([^)\s]+)\s*\)")
_BLOCK = re.compile(r"<(visual|collision)\b[^>]*?(?<!/)>(.*?)</\1\s*>", re.S)
_FILENAME = re.compile(r"""\bfilename\s*=\s*(["'])(.*?)\1""", re.S)
_PROPERTY = re.compile(
    r"""<xacro:property\s+[^>]*?name\s*=\s*(["'])(?P<name>[^"']+)\1[^>]*?"""
    r"""value\s*=\s*(["'])(?P<value>[^"']*)\3""", re.S)
_LONE_VAR = re.compile(r"^\$\{\s*([A-Za-z_][\w.]*)\s*\}$")
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_UP_AXIS = re.compile(rb"<up_axis>\s*([A-Z_]+)\s*</up_axis>")
_WIN_DRIVE = re.compile(r"^/?([A-Za-z]:[\\/].*)$")
_BARE_DRIVE = re.compile(r"^/?([A-Za-z]):(?![\\/])")
_UNDEFINED_ARG = re.compile(r"Undefined substitution argument (\w+)")
# What may come before an XML file's first element, and where each one ends.
_PROLOGUE = (("<?", "?>"), ("<!--", "-->"), ("<!DOCTYPE", ">"))


def strip_file_uri(text: str) -> str:
    """The path in a ``file://`` reference, or the text unchanged.

    On Windows, xacrodoc renders ``file:///$(find pkg)/m.dae`` as
    ``file://C:Users\\...``: the separator after the drive is lost, and
    ``C:Users`` reads as relative to the current folder on C:, not as the
    absolute path it was. A drive with no separator after it is given one back.
    """
    if not text.startswith("file://"):
        return text
    return _BARE_DRIVE.sub(r"\1:/", text[len("file://"):], count=1)


class _TolerantLoader(yaml.SafeLoader):
    """SafeLoader that reads unknown tags as plain values instead of failing.

    Universal Robots' configs use xacro's own YAML tags (``yaw: !degrees 180``).
    ``safe_load`` rejects the whole document over one of them, and the mesh
    paths in it were lost with it -- which is how UR came out with zero visuals.
    """


def _construct_any(loader: yaml.SafeLoader, _suffix: str, node: yaml.Node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_mapping(node)


_TolerantLoader.add_multi_constructor("!", _construct_any)


@dataclass(frozen=True)
class Package:
    name: str
    root: Path
    fork: str


@dataclass
class MeshRef:
    source: Path
    line: int
    raw: str
    role: str
    matches: list[Path] = field(default_factory=list)
    problem: str | None = None
    via: str = "static"   # or "rendered:<robot id>"
    # The fork the reference is read in. For a rendered robot that is its
    # catalog entry's submodule, even when the entry point is a wrapper kept
    # outside src/ (descriptions/clearpath/).
    fork: str = ""


@dataclass
class MeshFile:
    path: Path
    fork: str
    up_axis: str | None
    roles: set[str] = field(default_factory=set)

    @property
    def is_visual(self) -> bool:
        return "visual" in self.roles

    @property
    def is_collision(self) -> bool:
        return "collision" in self.roles


@dataclass
class Inventory:
    root: Path
    packages: dict[str, list[Package]]
    meshes: dict[Path, MeshFile]
    refs: list[MeshRef]

    def forks(self) -> list[str]:
        """Forks holding a .dae, or referencing one.

        A fork whose .dae references all fail -- a package the catalog does not
        carry, a robot that does not render -- can hold no .dae at all, and its
        unresolved references are exactly what ``scan`` must report.
        """
        names = {mesh.fork for mesh in self.meshes.values()}
        names.update(ref.fork for ref in self.refs)
        return sorted(names)

    def in_fork(self, fork: str | None) -> list[MeshFile]:
        items = self.meshes.values()
        if fork is not None:
            items = [m for m in items if m.fork == fork]
        return sorted(items, key=lambda m: m.path)

    def visual(self, fork: str | None = None) -> list[MeshFile]:
        return [m for m in self.in_fork(fork) if m.is_visual]

    def unresolved(self, fork: str | None = None) -> list[MeshRef]:
        refs = [r for r in self.refs if r.problem is not None]
        if fork is not None:
            refs = [r for r in refs if r.fork == fork]
        return refs

    def fork_of(self, path: Path) -> str:
        return fork_of(self.root, path)


# --------------------------------------------------------------------- helpers

def fork_of(root: Path, path: Path) -> str:
    """The submodule a path belongs to: the first component under ``src/``."""
    rel = path.resolve().relative_to((root / "src").resolve())
    return rel.parts[0]


def _walk(base: Path):
    """Files under base, skipping VCS and build trees."""
    stack = [base]
    while stack:
        current = stack.pop()
        try:
            entries = list(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir():
                if entry.name not in SKIP_DIRS:
                    stack.append(entry)
            else:
                yield entry


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _blank_comments(text: str) -> str:
    """Remove XML comments but keep their newlines, so line numbers stay true."""
    return _COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def _line_of(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1


def _up_axis(path: Path) -> str | None:
    try:
        with path.open("rb") as handle:
            head = handle.read(16384)
    except OSError:
        return None
    match = _UP_AXIS.search(head)
    return match.group(1).decode() if match else None


def _is_mjcf(path: Path) -> bool:
    """True when the file's first element is ``<mujoco>``. The whole file is
    read: a licence comment can put that element anywhere."""
    try:
        text = _read_text(path)
    except OSError:
        return False
    return _first_element_is(text.lstrip("\ufeff"), "mujoco")


def _first_element_is(text: str, tag: str) -> bool:
    """True when the first element is ``tag``: past the declaration, comments
    and a doctype, each skipped to its own end, so the walk is linear (a
    pattern whose ``.*?`` could run past one comment's end into the next
    backtracked exponentially over a header of many)."""
    position = 0
    while True:
        while position < len(text) and text[position].isspace():
            position += 1
        for opening, closing in _PROLOGUE:
            if text.startswith(opening, position):
                end = text.find(closing, position + len(opening))
                if end < 0:
                    return False
                position = end + len(closing)
                break
        else:
            opened = "<" + tag
            after = position + len(opened)
            return text.startswith(opened, position) and (
                after == len(text) or text[after].isspace() or text[after] in "/>")


def mjcf_geom_roles(group: int, contype: int, conaffinity: int) -> set[str]:
    """A geom's roles, from its group and whether it collides (module docstring)."""
    in_collision_group = group in COLLISION_GROUPS
    roles = set() if in_collision_group else {"visual"}
    if in_collision_group or contype or conaffinity:
        roles.add("collision")
    return roles


def _mjcf_mesh_file(spec, mesh, folder: Path | None = None) -> Path:
    """Where MuJoCo reads a ``<mesh file>``: its compiler's meshdir (assetdir
    sets it) under its model's folder -- ``folder`` for an attached model's
    mesh, which carries its own compiler -- unless the name is absolute, as
    MuJoCo makes the meshes of an included file. ``strippath`` keeps only the
    name: the main model's, for an attached model's mesh too, as MuJoCo 4.2
    applies it (a compiler of its own carries none)."""
    name = mesh.file.replace("\\", "/")
    if spec.strippath:
        name = name.rsplit("/", 1)[-1]
    if name.startswith("/") or _WIN_DRIVE.match(name):
        return Path(name).resolve()
    return ((folder or Path(spec.modelfiledir)) / mesh.compiler.meshdir / name).resolve()


# An ``&`` that starts none of the references MuJoCo's parser decodes -- a
# numeric one, or one of XML's five named ones: XML refuses it, or an entity
# it does not define (``&D;``), and MuJoCo takes it as itself.
_BARE_AMP = re.compile(r"&(?!#[0-9]+;|#x[0-9A-Fa-f]+;|(?:amp|lt|gt|quot|apos);)")


def _mjcf_elements(path: Path) -> list | None:
    """Every element of an MJCF file, parsed as XML: its attributes decoded
    (``&amp;``), its comments gone.

    MuJoCo's parser is more lenient than XML: it takes an unescaped ``&``, and
    does not look up a declared encoding. A file refused for either is read
    again as MuJoCo would, as UTF-8 text with each bare ``&`` taken as itself,
    so what it includes and attaches is still found. None for a file that
    still does not parse: ``scan_mjcf_models`` hands it to MuJoCo, which reads
    it or says why not."""
    import xml.etree.ElementTree as ET

    try:
        return list(ET.parse(path).getroot().iter())
    except OSError:
        return None
    except (ET.ParseError, LookupError, ValueError):
        pass                    # LookupError: an encoding Python does not know
    try:
        return list(ET.fromstring(_BARE_AMP.sub("&amp;", _read_text(path))).iter())
    except (ET.ParseError, ValueError, OSError):
        return None


def _mjcf_references(path: Path, main: Path, seen: set[Path]) -> list[tuple[str, Path]]:
    """Each (``include`` or ``model``, file) ``path`` names, through its
    includes, found where MuJoCo 4.2 looks: an include beside the main model,
    else beside the file naming it; an attached model only beside the file
    naming it. One found nowhere is left out: MuJoCo then refuses the model
    that names it, and that read reports it."""
    found: list[tuple[str, Path]] = []
    for element in _mjcf_elements(path) or []:
        name = element.get("file")
        if element.tag not in ("include", "model") or not name:
            continue
        places = ((main.parent / name, path.parent / name) if element.tag == "include"
                  else (path.parent / name,))
        target = next((c.resolve() for c in places if c.is_file()), None)
        if target is None or target in seen:
            continue
        seen.add(target)
        found.append((element.tag, target))
        if element.tag == "include":
            found.extend(_mjcf_references(target, main, seen))
    return found


def _mesh_name(mesh) -> str:
    return mesh.name or Path(mesh.file.replace("\\", "/")).stem


def _attachments(path: Path) -> list[tuple[str, Path]]:
    """(prefix, model file) of each ``<attach>`` in ``path`` and its includes.
    One model attached twice is here twice, once per prefix."""
    files = [path.resolve()] + [target for tag, target in
                                _mjcf_references(path, path, {path.resolve()}) if tag == "include"]
    models: dict[str, Path] = {}
    attaches: list[tuple[str, str]] = []
    for file in files:
        for element in _mjcf_elements(file) or []:
            if element.tag == "model" and element.get("name") and element.get("file"):
                child = file.parent / element.get("file")    # beside the file naming it
                if child.is_file():
                    models[element.get("name")] = child.resolve()
            elif element.tag == "attach" and element.get("model"):
                attaches.append((element.get("prefix", ""), element.get("model")))
    return [(prefix, models[name]) for prefix, name in attaches if name in models]


def _attached_meshes(path: Path, chain: frozenset[Path] = frozenset()
                     ) -> list[tuple[str, str, str, Path]]:
    """(meshdir, file, name, folder) of each mesh of a model ``path`` attaches,
    its own attachments' too: MuJoCo reads an attached model's meshes from that
    model's folder, which the spec drops. The name is the one MuJoCo gives it
    attached, the ``<attach>`` prefix before its own. An attached model MuJoCo
    cannot read is not here: it refuses the attaching model too (checked with
    4.2), and that read reports it."""
    import mujoco

    chain = chain | {path.resolve()}
    meshes: list[tuple[str, str, str, Path]] = []
    for prefix, child in _attachments(path):
        if child in chain:
            continue            # attached within itself: MuJoCo refuses that
        try:
            spec = mujoco.MjSpec.from_file(str(child))
        except Exception:  # noqa: BLE001 - see above
            continue
        meshes.extend((mesh.compiler.meshdir, mesh.file, prefix + _mesh_name(mesh),
                       Path(spec.modelfiledir).resolve())
                      for mesh in spec.meshes
                      if mesh.file and mesh.compiler is spec.compiler)
        meshes.extend((meshdir, file, prefix + name, folder)      # outer prefix first
                      for meshdir, file, name, folder in _attached_meshes(child, chain))
    return meshes


def _attached_folder(mesh, attached: list[tuple[str, str, str, Path]]
                     ) -> tuple[Path | None, str | None]:
    """The folder an attached mesh is read from, or why it cannot be told:
    matched by meshdir, file and its attached name, so two models alike in
    meshdir and file are told apart by their prefixes."""
    name = _mesh_name(mesh)
    folders = sorted({folder for meshdir, file, attached_name, folder in attached
                      if (meshdir, file, attached_name) == (mesh.compiler.meshdir, mesh.file, name)})
    if len(folders) == 1:
        return folders[0], None
    if not folders:
        return None, "attached, but from no model file found"
    return None, "attached, and in more than one model: " + ", ".join(map(str, folders))


def _is_too_broad(relative: str) -> bool:
    """True when nothing but variables and the extension pins a reference down."""
    segments = [s for s in relative.split("/") if s]
    if not segments:
        return True
    literal_dirs = [s for s in segments[:-1] if not _VAR.search(s)]
    stem_literal = not _VAR.search(segments[-1])
    return not literal_dirs and not stem_literal


def _to_regex(relative: str) -> re.Pattern[str]:
    parts: list[str] = []
    position = 0
    for match in _VAR.finditer(relative):
        parts.append(re.escape(relative[position:match.start()]))
        parts.append(".*")
        position = match.end()
    parts.append(re.escape(relative[position:]))
    return re.compile("".join(parts), re.IGNORECASE)


# ---------------------------------------------------------------------- scanner

class Scanner:
    def __init__(self, root: Path, suffixes: tuple[str, ...] = (MESH_SUFFIX,)):
        self.root = root.resolve()
        # The mesh formats this scan is about. References to any other format
        # are not its concern, as a .stl reference was not when only .dae was.
        self.suffixes = tuple(s.lower() for s in suffixes)
        self.kind = self.suffixes[0] if len(self.suffixes) == 1 else "mesh"
        self.src = self.root / "src"
        self.packages: dict[str, list[Package]] = {}
        self.meshes: dict[Path, MeshFile] = {}
        self.refs: list[MeshRef] = []
        self._files_by_fork: dict[str, list[Path]] = {}
        # base directory -> [(mesh, path relative to base)], built once per base.
        # Without it every reference re-walked every mesh in the catalog.
        self._under: dict[Path, list[tuple[Path, str]]] = {}
        self._by_root: dict[Path, Package] | None = None
        # MJCF files a static read covered: each model, and the files it
        # includes, which MuJoCo reads under their own <compiler> either way.
        # Not one it attaches -- the attaching model may take a part of it, or
        # declare it and attach none. The rendered pass reads none of these
        # again, or its every reference would be listed twice.
        self._mjcf_read: set[Path] = set()
        # Each exact-file reference recorded, by (file, role) when it found
        # the file: two reads that find it -- a model and one it attaches,
        # read on its own too -- list it once. Reads that differ (another
        # strippath) find other files, and keep both. One that found none is
        # keyed by its source as well, so two models missing it are both named.
        self._files_recorded: set[tuple[Path, str, Path | None]] = set()

    # -- indexing

    def index(self) -> None:
        for fork_dir in sorted(p for p in self.src.iterdir() if p.is_dir()):
            files = list(_walk(fork_dir))
            self._files_by_fork[fork_dir.name] = files
            for path in files:
                if path.name == "package.xml":
                    name = self._package_name(path)
                    if name:
                        self.packages.setdefault(name, []).append(
                            Package(name, path.parent.resolve(), fork_dir.name))
                elif path.suffix.lower() in self.suffixes:
                    resolved = path.resolve()
                    up = _up_axis(path) if path.suffix.lower() == MESH_SUFFIX else None
                    self.meshes[resolved] = MeshFile(resolved, fork_dir.name, up)

    @staticmethod
    def _package_name(path: Path) -> str | None:
        match = re.search(r"<name>\s*([^<\s]+)\s*</name>", _read_text(path))
        return match.group(1) if match else None

    def _packages_named(self, name: str, fork: str) -> list[Package]:
        candidates = self.packages.get(name, [])
        same_fork = [p for p in candidates if p.fork == fork]
        return same_fork or candidates

    def _packages_in(self, fork: str) -> list[Package]:
        return [p for group in self.packages.values() for p in group if p.fork == fork]

    def _owning_package(self, path: Path) -> Package | None:
        """The innermost package containing ``path``: a walk up its parents.

        A dict lookup per ancestor. Testing every package with ``relative_to``
        cost two ``realpath`` calls each, and was most of a scan's time.
        """
        if self._by_root is None:
            self._by_root = {p.root: p for group in self.packages.values() for p in group}
        for parent in path.resolve().parents:
            if parent in self._by_root:
                return self._by_root[parent]
        return None

    # -- resolution

    def _meshes_under(self, base: Path) -> list[tuple[Path, str]]:
        cached = self._under.get(base)
        if cached is None:
            cached = [(m.path, m.path.relative_to(base).as_posix())
                      for m in self.meshes.values() if m.path.is_relative_to(base)]
            self._under[base] = cached
        return cached

    def resolve(self, raw: str, source: Path, *, package_hint: str | None = None,
                fork: str | None = None, base: Path | None = None
                ) -> tuple[list[Path], str | None]:
        """Files a reference can mean, or the reason it cannot be pinned down.

        ``fork`` is the submodule the reference is read in; by default the one
        ``source`` sits in. ``base``: the folder a relative path is read from,
        if not ``source``'s -- for a rendered robot, its ``mesh_base``
        (``mesh_base``), as the launcher reads it whichever file declared it.
        """
        text = raw.strip()
        fork = fork or fork_of(self.root, source)
        bases: list[Path]
        relative: str

        text = strip_file_uri(text)

        # The literal text after the last variable decides the format. A variable
        # stem with a literal extension -- ${name}.stl -- is plainly not a .dae;
        # only a variable *extension* (x.${suffix}) leaves it open. Decided before
        # any package lookup: a missing package matters only for a .dae.
        last = _FIND.sub("", text).replace("\\", "/").rsplit("/", 1)[-1]
        tail = _VAR.split(last)[-1]
        if "." in tail and not tail.lower().endswith(self.suffixes):
            return [], None
        if not _VAR.search(last) and not last.lower().endswith(self.suffixes):
            return [], None  # not a format this scan covers -- not its concern

        if text.startswith("package://"):
            package_part, _, relative = text[len("package://"):].partition("/")
            if _VAR.search(package_part):
                bases = [p.root for p in self._packages_in(fork)]
            else:
                found = self._packages_named(package_part, fork)
                if not found:
                    return [], f"package '{package_part}' is not in the catalog"
                bases = [p.root for p in found]
        elif (find := _FIND.match(text)) is not None:
            package_part = find.group(1)
            relative = text[find.end():].lstrip("/")
            if _VAR.search(package_part):
                bases = [p.root for p in self._packages_in(fork)]
            else:
                found = self._packages_named(package_part, fork)
                if not found:
                    return [], f"package '{package_part}' is not in the catalog"
                bases = [p.root for p in found]
        elif package_hint and not _VAR.search(package_hint):
            found = self._packages_named(package_hint, fork)
            if not found:
                return [], f"package '{package_hint}' is not in the catalog"
            bases, relative = [p.root for p in found], text.lstrip("/")
        elif (text.startswith("/") or _WIN_DRIVE.match(text)) and not _VAR.search(text):
            # What xacrodoc emits once it has resolved package:// -- an exact file.
            # file:///C:/x arrives here as /C:/x; drop the slash before the drive.
            drive = _WIN_DRIVE.match(text)
            candidate = Path(drive.group(1) if drive else text).resolve()
            if candidate in self.meshes:
                return [candidate], None
            if candidate.suffix.lower() not in self.suffixes:
                return [], None
            if candidate.is_relative_to(self.root):
                return [], f"no such {self.kind} file"
            return [], "absolute path outside the catalog"
        elif text.startswith("/") or _WIN_DRIVE.match(text):
            return [], "absolute path outside any package"
        else:
            # Relative to the file that names it, or to ``base`` (#76): each
            # leading ../ climbs a folder from there. The owning package's
            # root is tried too, for a path written from it, but not for one
            # that climbs: ../ from a package root leaves the package.
            relative = text.replace("\\", "/")
            base = (base or source.parent).resolve()
            climbed = False
            while relative.startswith(("./", "../")):
                if relative.startswith("../"):
                    base, climbed = base.parent, True
                relative = relative.split("/", 1)[1]
            bases = [base]
            owner = self._owning_package(source)
            if not climbed and owner is not None and owner.root not in bases:
                bases.append(owner.root)

        relative = relative.replace("\\", "/")
        if _is_too_broad(relative):
            return [], "reference is all variables; it would match every mesh"

        pattern = _to_regex(relative)
        matches: set[Path] = set()
        for base in bases:
            for mesh_path, rel in self._meshes_under(base):
                if pattern.fullmatch(rel):
                    matches.add(mesh_path)
        if not matches:
            return [], f"no {self.kind} file matches"
        return sorted(matches), None

    def _record(self, source: Path, line: int, raw: str, role: str,
                package_hint: str | None = None, via: str = "static",
                fork: str | None = None, base: Path | None = None) -> None:
        fork = fork or fork_of(self.root, source)
        matches, problem = self.resolve(raw, source, package_hint=package_hint, fork=fork,
                                        base=base)
        if not matches and problem is None:
            return  # a non-.dae reference
        self.refs.append(MeshRef(source, line, raw, role, matches, problem, via, fork))
        for path in matches:
            self.meshes[path].roles.add(role)

    # -- sources

    def scan_xml(self, path: Path) -> None:
        text = _blank_comments(_read_text(path))
        properties = {m.group("name"): m.group("value") for m in _PROPERTY.finditer(text)}
        covered: list[tuple[int, int]] = []

        def expand(raw: str) -> str:
            # One level of indirection: filename="${mesh}" with the property
            # defined in the same file. Deeper chains stay variables.
            for _ in range(3):
                lone = _LONE_VAR.match(raw.strip())
                if not lone or lone.group(1) not in properties:
                    break
                raw = properties[lone.group(1)]
            return raw

        for block in _BLOCK.finditer(text):
            covered.append(block.span())
            role = block.group(1)
            for name in _FILENAME.finditer(block.group(2)):
                position = block.start(2) + name.start()
                self._record(path, _line_of(text, position), expand(name.group(2)), role)

        for name in _FILENAME.finditer(text):
            if any(start <= name.start() < end for start, end in covered):
                continue
            self._record(path, _line_of(text, name.start()), expand(name.group(2)), "other")

    def scan_yaml(self, path: Path) -> None:
        text = _read_text(path)
        if not any(suffix in text.lower() for suffix in self.suffixes):
            return
        try:
            documents = list(yaml.load_all(text, Loader=_TolerantLoader))
        except yaml.YAMLError:
            self.refs.append(MeshRef(path, 1, "", "other", [],
                                     f"YAML mentions {self.kind} but could not be parsed",
                                     fork=fork_of(self.root, path)))
            return

        def walk(node, keys: tuple[str, ...], parent: dict | None) -> None:
            if isinstance(node, dict):
                for key, value in node.items():
                    walk(value, keys + (str(key),), node)
            elif isinstance(node, list):
                for item in node:
                    walk(item, keys, parent)
            elif isinstance(node, str) and node.strip().lower().endswith(self.suffixes):
                lowered = [k.lower() for k in keys]
                role = ("visual" if any("visual" in k for k in lowered)
                        else "collision" if any("collision" in k for k in lowered)
                        else "other")
                hint = parent.get("package") if isinstance(parent, dict) else None
                line = next((i + 1 for i, row in enumerate(text.splitlines())
                             if node.strip() in row), 1)
                self._record(path, line, node, role,
                             package_hint=str(hint) if hint else None)

        for document in documents:
            walk(document, (), None)

    def scan_mjcf(self, path: Path, *, via: str = "static", fork: str | None = None) -> bool:
        """An MJCF model's mesh references, each with its geoms' roles; False
        when MuJoCo cannot read it, which is recorded as a problem.

        A mesh no geom draws or collides with (one a geom only fits a shape
        to, or none uses) is still loaded by MuJoCo: it is "other".
        """
        import mujoco

        fork = fork or fork_of(self.root, path)
        if via == "static":
            self._mjcf_read.add(path.resolve())
        try:
            spec = mujoco.MjSpec.from_file(str(path.absolute()))
        except Exception as exc:  # noqa: BLE001 - MuJoCo raises ValueError, among others
            reason = next((line.strip().removeprefix("Error: ")
                           for line in str(exc).splitlines() if line.strip()), type(exc).__name__)
            self.refs.append(MeshRef(path.resolve(), 1, "", "other", [],
                                     f"MuJoCo cannot read it: {reason}", via, fork))
            return False
        if via == "static":
            self._mjcf_read.update(target for tag, target in
                                   _mjcf_references(path, path, {path.resolve()})
                                   if tag == "include")
        roles: dict[str, set[str]] = {}
        for geom in spec.geoms:
            if geom.type == mujoco.mjtGeom.mjGEOM_MESH and geom.meshname:
                roles.setdefault(geom.meshname, set()).update(
                    mjcf_geom_roles(geom.group, geom.contype, geom.conaffinity))
        attached: list[tuple[str, str, str, Path]] | None = None
        for mesh in spec.meshes:
            if not mesh.file:
                continue        # vertices written in the model itself
            mesh_roles = sorted(roles.get(_mesh_name(mesh)) or {"other"})
            folder = None
            if mesh.compiler is not spec.compiler:      # an attached model's
                if attached is None:
                    attached = _attached_meshes(path)
                folder, problem = _attached_folder(mesh, attached)
                if problem is not None:
                    # Never the attaching model's folder instead: a file of
                    # the same name there would be claimed for it.
                    if Path(mesh.file).suffix.lower() in self.suffixes:
                        self.refs.extend(MeshRef(path.resolve(), 0, mesh.file, role, [],
                                                 problem, via, fork) for role in mesh_roles)
                    continue
            target = _mjcf_mesh_file(spec, mesh, folder)
            for role in mesh_roles:
                self._record_file(path.resolve(), mesh.file, target, role, via, fork,
                                  attached=folder is not None)
        return True

    def _record_file(self, source: Path, raw: str, path: Path, role: str, via: str,
                     fork: str, *, attached: bool = False) -> None:
        """A reference to one exact file, as MJCF names its meshes. One an
        ``attached`` model makes that names no file is left to that model's
        own read, which reports it."""
        if path.suffix.lower() not in self.suffixes:
            return              # not a format this scan covers
        if path in self.meshes:
            matches, problem = [path], None
        elif path.is_relative_to(self.root):
            matches, problem = [], f"no such {self.kind} file"
        else:
            matches, problem = [], "absolute path outside the catalog"
        if problem is not None and attached:
            return
        # A file found is listed once; a reference that names none is listed
        # for each file it is in, so that every source of a miss is named.
        key = (path, role, None if problem is None else source)
        if key in self._files_recorded:
            return              # found by another read already: its roles are in
        self._files_recorded.add(key)
        self.refs.append(MeshRef(source, 0, raw, role, matches, problem, via, fork))
        for match in matches:
            self.meshes[match].roles.add(role)

    def scan_mjcf_models(self, paths: list[Path]) -> None:
        """Each model among ``paths`` (module docstring): a file no other
        includes, with a ``<worldbody>`` of its own or in a file it includes
        -- a scene may hold nothing but includes. A model another attaches is
        read on its own as well: the attaching one may take a part of it, or
        declare it and attach nothing, and reads it under its own strippath."""
        # Found as MuJoCo finds them, from each file as the main model.
        references = {path.resolve(): _mjcf_references(path, path, {path.resolve()})
                      for path in paths}

        def readable(path: Path) -> bool:
            # One that does not parse cannot be told a model or not: MuJoCo
            # reads it, and says what is wrong, rather than it going unseen.
            read = [path] + [target for tag, target in references[path] if tag == "include"]
            return any(elements is None or any(e.tag == "worldbody" for e in elements)
                       for elements in map(_mjcf_elements, read))

        includes = {path: [target for tag, target in found if tag == "include"]
                    for path, found in references.items()}
        candidates = [path.resolve() for path in paths if readable(path.resolve())]
        # Only a file that is read covers what it includes: one never read (no
        # world anywhere in it) takes nothing from the others.
        taken = {target for path in candidates for target in includes[path]}
        pending = [path for path in candidates if path not in taken]
        while pending:
            path = pending.pop(0)
            if path in self._mjcf_read or self.scan_mjcf(path):
                continue
            # MuJoCo could not read it, so what it includes went unread: each
            # file of those that is a model of its own is read as one.
            pending += [target for target in includes[path]
                        if target in references and target not in self._mjcf_read
                        and target not in pending and readable(target)]

    # -- rendered manifest robots

    def _manifest_rows(self):
        # A catalog.json that is missing or cannot be read raises rather than
        # yielding nothing: skipped, its robots' rendered references would
        # vanish without a word and their meshes read as unreferenced.
        for entry in load_catalog(self.root):
            yield {"id": entry["id"], "fork": entry["submodule"], "type": entry["format"],
                   "path": entry["entry"], "args": entry["args"],
                   "mesh_base": entry.get("mesh_base")}

    def _render(self, row: dict, includes: list[Path] | None = None) -> str:
        """The robot's URDF, with xacro evaluated.

        The package map comes from this scanner's own index, preferring the
        robot's own submodule when two forks ship a package of the same name.
        xacrodoc's package cache is module-global, so it is reset first -- a
        previous robot's packages must not stay resolvable in the next render.
        ``includes`` receives the files read besides the entry point
        (``render_xacro``); a plain URDF reads none.
        """
        path = self.root / row["path"]
        if row["type"] != "xacro":
            return _read_text(path)

        mapping: dict[str, str] = {}
        for name, group in self.packages.items():
            same_fork = [p for p in group if p.fork == row["fork"]]
            mapping[name] = str((same_fork or group)[0].root)
        return render_xacro(path, row["args"], mapping, includes=includes)

    def scan_rendered(self) -> None:
        import xml.etree.ElementTree as ET

        for row in self._manifest_rows():
            source = (self.root / row["path"]).resolve()
            via = f"rendered:{row['id']}"
            if row["type"] == "mjcf":
                # Nothing to render: read as MuJoCo reads it, unless a static
                # read covered the file, as a model or through a scene that
                # includes it. One a model attaches is read: what both reads
                # find is listed once (_record_file). No fork guard is
                # needed: an MJCF entry's fork is, by that entry, one the static
                # pass reads MJCF in.
                if source not in self._mjcf_read:
                    self.scan_mjcf(source, via=via, fork=row["fork"])
                continue
            try:
                tree = ET.fromstring(self._render(row))
            except Exception as exc:  # noqa: BLE001 - one robot must not stop the scan
                self.refs.append(MeshRef(source, 1, "", "other", [],
                                         f"could not render: {type(exc).__name__}: {exc}", via,
                                         row["fork"]))
                continue
            for role in ("visual", "collision"):
                for block in tree.iter(role):
                    for mesh in block.iter("mesh"):
                        filename = mesh.get("filename")
                        if filename:
                            self._record(source, 0, filename, role, via=via, fork=row["fork"],
                                         base=mesh_base(self.root, row))

    def run(self, *, render: bool = True) -> Inventory:
        self.index()
        mjcf: dict[str, list[Path]] = {}
        for fork, files in self._files_by_fork.items():
            for path in files:
                name = path.name.lower()
                if name.endswith(XML_SUFFIXES):
                    self.scan_xml(path)
                elif name.endswith(YAML_SUFFIXES):
                    self.scan_yaml(path)
                elif name.endswith(MJCF_SUFFIX) and _is_mjcf(path):
                    mjcf.setdefault(fork, []).append(path)
        if mjcf:
            # Only now is the index needed: without MJCF, the static pass reads none.
            try:
                mjcf_forks = {e["submodule"] for e in load_catalog(self.root)
                              if e["format"] == "mjcf"}
            except (CatalogError, OSError, ValueError) as exc:     # ValueError: not UTF-8
                if render:
                    raise           # the rendered pass needs it, and says so
                # Static alone needs no index: say which files went unread.
                for fork, paths in sorted(mjcf.items()):
                    self.refs.extend(MeshRef(path.resolve(), 1, "", "other", [],
                                             f"MJCF not read: {exc}", "static", fork)
                                     for path in paths)
                mjcf_forks = set()
            for fork in sorted(mjcf.keys() & mjcf_forks):
                self.scan_mjcf_models(mjcf[fork])
        if render:
            self.scan_rendered()
        return Inventory(self.root, self.packages, self.meshes, self.refs)


def mesh_base(root: Path, row: dict) -> Path:
    """The folder a rendered robot's relative mesh paths are read from: its
    catalog ``mesh_base``, else its entry point's folder -- what the launcher
    rewrites them against, whichever file declared them."""
    if row.get("mesh_base"):
        return (root / row["mesh_base"]).resolve()
    return (root / row["path"]).resolve().parent


def render_xacro(path: Path, args: dict[str, str], mapping: dict[str, str], *,
                 includes: list[Path] | None = None) -> str:
    """A xacro file as URDF, evaluated by xacrodoc with ``mapping`` as its packages.

    xacrodoc's package cache is module-global, so it is reset first: one
    robot's packages must not stay resolvable in the next render. Relative
    includes (a file beside the entry point) resolve against the working
    directory, the way a launch file started from the package would. Some
    robots read an argument without declaring it (unitree's DEBUG): their
    launch files pass it, so an undeclared argument is retried as "false".

    ``includes``, when given, receives every file the render read besides
    ``path`` -- xacro includes and YAML alike -- once each, resolved.
    """
    import xacro
    from xacrodoc import XacroDoc, packages

    packages.reset()
    packages.update_package_cache(dict(mapping))
    args = dict(args)
    # Absolute before the change of directory, or a relative path would be
    # looked for again beneath the robot's own folder.
    path = Path(path).absolute()
    with contextlib.chdir(path.parent):
        for _ in range(8):
            # Module-global too, and appended to on every pass of every render.
            xacro.all_includes.clear()
            try:
                doc = XacroDoc.from_file(str(path), resolve_packages=True, subargs=args)
                text = doc.to_urdf_string()
                if includes is not None:
                    includes.extend(dict.fromkeys(Path(name).resolve()
                                                  for name in xacro.all_includes))
                return text
            except Exception as exc:  # noqa: BLE001 - xacro raises its own types
                missing = _UNDEFINED_ARG.search(str(exc))
                if missing is None or missing.group(1) in args:
                    raise
                args[missing.group(1)] = "false"
    raise RuntimeError("too many undeclared xacro arguments")


def scan(root: Path, *, render: bool = True,
         suffixes: tuple[str, ...] = (MESH_SUFFIX,)) -> Inventory:
    """Scan every submodule under ``root/src``; ``render`` adds the manifest robots.

    ``suffixes`` are the mesh formats to inventory: .dae by default, as
    ``scan`` has always reported; ``convert`` passes every format it takes.
    """
    return Scanner(root, suffixes).run(render=render)
