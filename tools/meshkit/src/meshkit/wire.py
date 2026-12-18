"""``meshkit wire``: point a catalog entry's visual meshes at the GLBs ``convert`` wrote.

``convert`` writes each GLB beside its source mesh and leaves the description
alone, so nothing that reads the description loads them. ``wire`` makes that
last change, in the fork, for one catalog entry at a time:

* **Which references.** The entry is rendered as the launcher renders it, and
  xacro reports every file it read on the way, macros and YAML included. Only
  those files are looked at, and in them only a ``filename`` inside
  ``<visual>`` -- or, in YAML, a mesh path under a ``visual`` key -- whose file
  the rendered robot shows as a visual. Files of other variants, and every
  collision, are left as they are.
* **Only where the GLB is good.** Every file a reference can mean must have a
  GLB that the fork's ``meshkit.lock.json`` records -- convert records only
  what passed the gate -- still as recorded, and converted from the source as
  it is now. A reference whose ``${...}`` can mean several files is changed
  only if all of them qualify, since another variant renders the same text.
* **Only the extension.** ``.dae``, ``.stl`` and ``.obj`` are four bytes, as
  ``.glb`` is: nothing else in the file moves, line endings and encoding
  included.
* **Checked after.** Each file is replaced whole, and if one cannot be written
  the others are put back. Once written, each entry is rendered again: its
  collision meshes must be exactly what they were, or every file is put back.
  An entry that fails part-way leaves none of its changes to be written.

``--unwire`` is the reverse, back to the source each GLB's lock entry names.
Both are idempotent. Neither commits: the change is the fork's, for a branch
and a pull request there.

A reference wire cannot change is reported with the reason (README, *wire*).
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from meshkit import lock as locks
from meshkit.catalog import load as load_catalog
from meshkit.scan import (_BLOCK, _COMMENT, _FILENAME, MESH_SUFFIXES, XML_SUFFIXES,
                          YAML_SUFFIXES, Scanner, mesh_base, strip_file_uri)

GLB = ".glb"
_EXTENSION = re.compile(r"\.(dae|stl|obj|glb)$", re.IGNORECASE)


class WireError(RuntimeError):
    pass


@dataclass
class Reference:
    """A ``filename`` in a ``<visual>``, where it is and what became of it."""
    file: Path
    line: int
    raw: str
    new: str | None = None      # the reference after the change; None if left
    reason: str | None = None   # why it was left


@dataclass
class EntryReport:
    entry: str
    fork: str
    changed: list[Reference] = field(default_factory=list)
    done: list[Reference] = field(default_factory=list)       # wired (or unwired) already
    shared: list[Reference] = field(default_factory=list)     # changed for an earlier entry
    left: list[Reference] = field(default_factory=list)
    error: str | None = None
    # The rendered collision meshes, before: what the check after holds it to.
    collisions: list[str] = field(default_factory=list, repr=False)


def _key(path: Path) -> str:
    """A mesh with its extension taken off, as the filesystem compares names."""
    return os.path.normcase(str(path.with_suffix("")))


def _blank_comments(text: str) -> str:
    """Comments as spaces, newlines kept: every offset and line stays where it was."""
    return _COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


def _decode(data: bytes) -> tuple[str, str]:
    """The text and the codec that gives the same bytes back."""
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1"


def _inside(path: Path, directory: Path) -> bool:
    return path.resolve().is_relative_to(directory.resolve())


def _replace(path: Path, data: bytes) -> None:
    """``path`` replaced whole: written beside it, its mode copied, renamed over."""
    handle, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        shutil.copymode(path, name)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


class _Files:
    """The files being changed, as text, with what they were on disk."""

    def __init__(self):
        self.text: dict[Path, str] = {}
        self.codec: dict[Path, str] = {}
        self.original: dict[Path, bytes] = {}
        self.swapped: set[tuple[Path, int]] = set()     # (file, offset) changed this run

    def get(self, path: Path) -> str:
        if path not in self.text:
            data = path.read_bytes()
            self.original[path] = data
            self.text[path], self.codec[path] = _decode(data)
        return self.text[path]

    def replace(self, path: Path, start: int, end: int, new: str) -> None:
        text = self.text[path]
        assert len(new) == end - start, "only a same-length extension is swapped"
        self.text[path] = text[:start] + new + text[end:]
        self.swapped.add((path, start))

    def checkpoint(self) -> tuple[dict[Path, str], set[tuple[Path, int]]]:
        return dict(self.text), set(self.swapped)

    def rollback(self, point: tuple[dict[Path, str], set[tuple[Path, int]]]) -> None:
        """Back to a checkpoint: what an entry that failed part-way had changed."""
        text, swapped = point
        self.text.update(text)
        for path in set(self.text) - set(text):
            self.text[path] = _decode(self.original[path])[0]
        self.swapped = set(swapped)

    def changed(self) -> list[Path]:
        return [p for p in self.text
                if self.text[p].encode(self.codec[p]) != self.original[p]]

    def write(self) -> list[Path]:
        """Every changed file, each replaced whole. If one cannot be, those
        already written are put back, and it raises."""
        written: list[Path] = []
        for path in self.changed():
            try:
                _replace(path, self.text[path].encode(self.codec[path]))
            except OSError as exc:
                raise WireError(f"could not write {path}: {exc}; "
                                + self.restore(written)) from None
            written.append(path)
        return written

    def restore(self, paths: list[Path]) -> str:
        """Put ``paths`` back as they were read; what happened, as a clause."""
        failed = []
        for path in paths:
            try:
                _replace(path, self.original[path])
            except OSError as exc:
                failed.append(f"{path} ({exc})")
        if failed:
            return "these could NOT be put back: " + ", ".join(failed)
        return "every file written was put back" if paths else "nothing was written"


class _Checker:
    """Whether a source mesh has a GLB wire may point at, and why not; cached."""

    def __init__(self):
        from meshkit.convert import sha256, source_unchanged
        self._sha256 = sha256
        self._source_unchanged = source_unchanged
        self._seen: dict[Path, str | None] = {}

    def problem(self, source: Path, fork_root: Path) -> str | None:
        if source not in self._seen:
            self._seen[source] = self._problem(source, fork_root)
        return self._seen[source]

    def _problem(self, source: Path, fork_root: Path) -> str | None:
        glb = source.with_suffix(GLB)
        if not glb.is_file():
            return "no GLB: meshkit convert has not written one"
        try:
            found = locks.find(glb)
        except locks.LockError as exc:
            return f"its lock cannot be read: {exc}"
        if found is None:
            return (f"the GLB is not in {locks.LOCK_NAME}: meshkit did not write it, or it "
                    "failed the gate")
        lock, entry = found
        if not _inside(lock.path, fork_root):
            return f"the {locks.LOCK_NAME} that records it, {lock.path}, is not the fork's"
        if lock.source_of(entry).resolve() != source.resolve():
            return f"{locks.LOCK_NAME} records the GLB as converted from {entry['source']}"
        if self._sha256(glb) != entry["sha256"]:
            return "the GLB changed since it was recorded: meshkit verify it first"
        if not self._source_unchanged(source, entry["source_sha256"]):
            return "the source changed since it was converted: convert it again"
        return None


def _source_of(glb: Path) -> tuple[Path | None, str | None]:
    """The mesh a GLB was converted from, by its lock, or why it is not known."""
    try:
        found = locks.find(glb)
    except locks.LockError as exc:
        return None, f"its lock cannot be read: {exc}"
    if found is None:
        return None, f"the GLB is not in {locks.LOCK_NAME}, so its source is not known"
    lock, entry = found
    source = lock.source_of(entry)
    if not source.is_file():
        return None, f"its source {entry['source']} is gone"
    return source, None


def _rendered(scanner: Scanner, row: dict, includes: list[Path]) -> ET.Element:
    try:
        return ET.fromstring(scanner._render(row, includes))
    except Exception as exc:  # noqa: BLE001 - xacro raises its own types
        raise WireError(f"could not render: {type(exc).__name__}: {exc}") from None


def _meshes(scanner: Scanner, tree: ET.Element, role: str, source: Path,
            fork: str, base: Path | None = None) -> list[Path]:
    """The mesh files a rendered robot uses in ``role``, in order; a relative
    path read from ``base`` (``scan.mesh_base``)."""
    found = []
    for block in tree.iter(role):
        for mesh in block.iter("mesh"):
            name = mesh.get("filename")
            if not name:
                continue
            matches, _ = scanner.resolve(name, source, fork=fork, base=base)
            found.extend(matches or [Path(strip_file_uri(name))])
    return found


def _collisions(scanner: Scanner, row: dict, tree: ET.Element | None = None) -> list[str]:
    source = (scanner.root / row["path"]).resolve()
    if tree is None:
        tree = _rendered(scanner, row, [])
    return [os.path.normcase(str(p)) for p in
            _meshes(scanner, tree, "collision", source, row["fork"],
                    mesh_base(scanner.root, row))]


def _line(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1


class _Unreadable(ValueError):
    pass


def _visual_references(path: Path, text: str):
    """``(offset, text, packages, problem)`` for each visual mesh a file names.

    In URDF and xacro, a ``filename`` inside ``<visual>``. In YAML (Universal
    Robots names its meshes in ``visual_parameters.yaml``), a mesh path under a
    ``visual`` key and none named ``collision``, with its sibling ``package:``.

    A YAML anchor puts one scalar in several places, so it is given once, with
    the package of every visual it is in -- wire checks a GLB for each. One
    that is also in a collision, or anywhere not a visual, comes with the
    problem that rules it out: its text is the collision's too.
    """
    name = path.name.lower()
    if name.endswith(XML_SUFFIXES):
        blanked = _blank_comments(text)
        for block in _BLOCK.finditer(blanked):
            if block.group(1) == "visual":
                for found in _FILENAME.finditer(block.group(2)):
                    yield block.start(2) + found.start(2), found.group(2), (None,), None
    elif name.endswith(YAML_SUFFIXES):
        try:
            documents = list(yaml.compose_all(text, Loader=yaml.SafeLoader))
        except yaml.YAMLError as exc:
            raise _Unreadable(f"YAML that could not be read: {exc}") from None
        places: dict[int, tuple[str, list[str | None], list[bool]]] = {}
        for document in documents:
            for start, raw, package, visual in _yaml_meshes(document, text, (), None):
                _, packages, kinds = places.setdefault(start, (raw, [], []))
                packages.append(package)
                kinds.append(visual)
        for start, (raw, packages, kinds) in places.items():
            if not any(kinds):
                continue
            problem = None if all(kinds) else (
                "a YAML anchor puts this one value in a collision too, or elsewhere, so "
                "changing it would change that as well")
            yield (start, raw,
                   tuple(dict.fromkeys(p for p, v in zip(packages, kinds) if v)), problem)


_MERGE = "tag:yaml.org,2002:merge"
_OWN = object()


def _pairs(node: yaml.MappingNode, seen: frozenset[int]) -> list[tuple]:
    """A mapping's key-value nodes as YAML loads them: ``<<`` merges applied.

    The mapping's own keys win over merged ones, and of several merged maps the
    first listed wins -- PyYAML's rules. The nodes are the ones in the text, so
    a merged value keeps its offset.
    """
    pairs: dict = {}
    own = []
    for key, value in node.value:
        if key.tag != _MERGE:
            own.append((key, value))
            continue
        merged = value.value if isinstance(value, yaml.SequenceNode) else [value]
        for source in reversed(merged):      # assigned last, the first listed wins
            if isinstance(source, yaml.MappingNode) and id(source) not in seen:
                for k, v in _pairs(source, seen | {id(source)}):
                    pairs[_key_of(k)] = (k, v)
    for k, v in own:
        pairs[_key_of(k)] = (k, v)
    return list(pairs.values())


def _key_of(node) -> object:
    """A mapping key as PyYAML's dict holds it: ``true`` and ``"true"`` are two
    keys, and ``1`` and ``true`` one, as in Python.

    A key that does not load, or not to something hashable (a mapping, a tag
    only xacro knows, a date like 2026-13-45), is its own key -- it can never
    be overridden.
    """
    if isinstance(node, yaml.ScalarNode):
        try:
            loaded = yaml.constructor.SafeConstructor().construct_object(node)
            hash(loaded)
            return loaded
        except Exception:  # noqa: BLE001 - each constructor raises its own types
            pass
    return (_OWN, id(node))     # a loaded scalar is never a tuple


def _yaml_meshes(node, text: str, keys: tuple[str, ...], package: str | None,
                 seen: frozenset[int] = frozenset()):
    """``(offset, text, package, is_visual)`` for each mesh path in a YAML node."""
    if id(node) in seen:
        return      # an alias back into itself
    seen = seen | {id(node)}
    if isinstance(node, yaml.MappingNode):
        pairs = _pairs(node, seen)
        scalars = {_key_of(k): v for k, v in pairs}
        hint = scalars.get("package")
        hint = hint.value if isinstance(hint, yaml.ScalarNode) else package
        for key, value in pairs:
            yield from _yaml_meshes(value, text, keys + (str(key.value).lower(),), hint,
                                    seen)
    elif isinstance(node, yaml.SequenceNode):
        for item in node.value:
            yield from _yaml_meshes(item, text, keys, package, seen)
    elif isinstance(node, yaml.ScalarNode) and _EXTENSION.search(node.value.rstrip()):
        visual = any("visual" in k for k in keys) and not any("collision" in k for k in keys)
        # From the end: an anchored value's start mark is its anchor's (&name).
        end = node.end_mark.index - (1 if node.style in ("'", '"') else 0)
        start = end - len(node.value)
        # A scalar written with escapes or folded over lines is not where its
        # value can be changed in place; it is reported as not named.
        if text[start:start + len(node.value)] == node.value:
            yield start, node.value, package, visual


def _entry(scanner: Scanner, files: _Files, checker: _Checker, row: dict,
           undo: bool) -> EntryReport:
    root = scanner.root
    fork = row["fork"]
    fork_root = root / "src" / fork
    report = EntryReport(row["id"], fork)
    source = (root / row["path"]).resolve()
    includes: list[Path] = []
    tree = _rendered(scanner, row, includes)
    report.collisions = _collisions(scanner, row, tree)
    shown = {_key(p): p for p in _meshes(scanner, tree, "visual", source, fork,
                                         mesh_base(root, row))}
    covered: set[str] = set()

    for path in [source, *includes]:
        try:
            text = files.get(path)
            found = list(_visual_references(path, text))
        except _Unreadable as exc:
            report.left.append(Reference(path, 0, path.name, reason=str(exc)))
            continue
        for start, raw, hints, problem in found:
            ref = Reference(path, _line(text, start), raw)
            found_in: set[Path] = set()
            unresolved = []
            for hint in hints:
                meant, why = scanner.resolve(raw, path, package_hint=hint, fork=fork)
                found_in.update(meant)
                if not meant:
                    unresolved.append((hint, why))
            matches = sorted(found_in)
            used = {_key(m) for m in matches} & shown.keys()
            if not used:
                continue    # not what this entry shows: another variant's, or none
            covered |= used
            if problem is None and unresolved:
                # An anchor puts it in a package where it means no file: what
                # the change would do there cannot be checked.
                hint, why = unresolved[0]
                where = (f"package {hint}" if hint is not None
                         else "the YAML file's own package or folder")
                problem = (f"in {where}, where a YAML anchor puts it too, it "
                           f"means no file ({why or 'not a mesh meshkit converts'}), so "
                           "a GLB cannot be checked there")
            if problem is not None:
                ref.reason = problem
                report.left.append(ref)
                continue
            extension = _EXTENSION.search(raw.rstrip())
            if extension is None:
                ref.reason = ("its extension is decided by xacro (a variable); wire "
                              "changes only an extension written out")
                report.left.append(ref)
                continue
            if not _inside(path, fork_root):
                ref.reason = f"in a file outside the fork src/{fork}"
                report.left.append(ref)
                continue
            elsewhere = [m for m in matches if not _inside(m, fork_root)]
            if elsewhere:
                ref.reason = (f"it means {elsewhere[0]}, outside the fork src/{fork}: the "
                              "fork would point at a GLB it does not carry")
                report.left.append(ref)
                continue
            current = extension.group(0)
            offset = start + extension.start()
            if (path, offset) in files.swapped:
                report.shared.append(ref)
                continue
            if (current.lower() == GLB) != undo:
                report.done.append(ref)
                continue
            if undo:
                new, reason = _unwire_extension(matches)
            else:
                new, reason = GLB, _wire_problem(checker, matches, fork_root)
            if reason is not None:
                ref.reason = reason
                report.left.append(ref)
                continue
            files.replace(path, offset, offset + len(current), new)
            ref.new = raw[:extension.start()] + new + raw[extension.end():]
            report.changed.append(ref)

    for key in sorted(shown.keys() - covered):
        mesh = shown[key]
        try:
            where = mesh.resolve().relative_to(fork_root.resolve()).as_posix()
        except ValueError:
            where = str(mesh)
        report.left.append(Reference(
            mesh, 0, where,
            reason="no <visual> in the entry's files, nor a visual key in its YAML, names "
                   "it with its extension written out: it is built from macro parameters "
                   "or a property"))
    return report


def _wire_problem(checker: _Checker, matches: list[Path], fork_root: Path) -> str | None:
    problems = [(m, checker.problem(m, fork_root)) for m in matches]
    problems = [(m, p) for m, p in problems if p is not None]
    if not problems:
        return None
    mesh, problem = problems[0]
    more = f" (and {len(problems) - 1} more of the {len(matches)} files it can mean)" \
        if len(problems) > 1 else ""
    return f"{mesh.name}: {problem}{more}"


def _unwire_extension(glbs: list[Path]) -> tuple[str | None, str | None]:
    suffixes = set()
    for glb in glbs:
        source, problem = _source_of(glb)
        if problem is not None:
            return None, f"{glb.name}: {problem}"
        suffixes.add(source.suffix)
    if len(suffixes) != 1:
        return None, ("the GLBs it can mean were converted from different formats ("
                      + ", ".join(sorted(suffixes)) + ")")
    return suffixes.pop(), None


def rows(root: Path, *, entries: list[str] | None = None,
         forks: list[str] | None = None) -> list[dict]:
    """The catalog entries asked for, in the scanner's form."""
    catalog = load_catalog(root)
    known = {e["id"]: e for e in catalog}
    if entries:
        unknown = [e for e in entries if e not in known]
        if unknown:
            raise WireError("unknown catalog entry: " + ", ".join(unknown))
        chosen = [known[e] for e in dict.fromkeys(entries)]
    else:
        chosen = [e for e in catalog if e["submodule"] in set(forks or ())]
        missing = set(forks or ()) - {e["submodule"] for e in chosen}
        if missing:
            raise WireError("no catalog entry in: " + ", ".join(sorted(missing)))
    mjcf = [e["id"] for e in chosen if e["format"] == "mjcf"]
    if entries and mjcf:
        raise WireError("wire points URDF and xacro visuals at GLBs; MJCF entries are "
                        "not wired yet: " + ", ".join(mjcf))
    # A fork asked for whole: its MJCF entries have nothing wire can edit.
    chosen = [e for e in chosen if e["format"] != "mjcf"]
    if not chosen:
        raise WireError("no URDF or xacro entry in: " + ", ".join(sorted(set(forks or ()))))
    return [{"id": e["id"], "fork": e["submodule"], "type": e["format"],
             "path": e["entry"], "args": e["args"], "mesh_base": e.get("mesh_base")}
            for e in chosen]


def wire(root: Path, chosen: list[dict], *, undo: bool = False,
         dry_run: bool = False) -> list[EntryReport]:
    """Wire (or ``undo``) each entry's visuals; write unless ``dry_run``.

    Entries are taken in turn against the files as the earlier ones left them,
    so two that share a macro report its references once. If an entry renders
    differently afterwards in anything but its visuals, nothing is kept.
    """
    scanner = Scanner(root, (*MESH_SUFFIXES, GLB))
    scanner.index()
    files, checker = _Files(), _Checker()
    reports = []
    for row in chosen:
        point = files.checkpoint()
        try:
            reports.append(_entry(scanner, files, checker, row, undo))
        except (WireError, OSError) as exc:
            # Nothing of a failed entry is written: it would go unchecked.
            files.rollback(point)
            reports.append(EntryReport(row["id"], row["fork"], error=str(exc)))
    if dry_run or not files.changed():
        return reports

    written = files.write()
    for row, report in zip(chosen, reports):
        if report.error is not None:
            continue
        try:
            after = _collisions(scanner, row)
        except WireError as exc:
            raise WireError(f"{row['id']} no longer renders once changed ({exc}); "
                            + files.restore(written)) from None
        if after != report.collisions:
            raise WireError(f"{row['id']}'s collision meshes changed, which wire never "
                            "means to do -- a bug in it; " + files.restore(written))
    return reports


def changed_files(reports: list[EntryReport]) -> list[Path]:
    return sorted({ref.file for r in reports for ref in r.changed})
