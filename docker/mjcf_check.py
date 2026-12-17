#!/usr/bin/env python3
"""--check for an MJCF entry: the model as MuJoCo would read it, without MuJoCo.

RViz and Gazebo read URDF, so an MJCF entry has no viewer path to check. What
--check can hold it to is what a URDF entry is held to by rendering: the model
reads whole. That is:

- every <include> is there, and none is included twice (beside the including
  file, or beside the model, as MuJoCo looks);
- every <mesh>, <texture>, <hfield> and <skin> file is there, under the
  compiler's meshdir, texturedir or assetdir, or beside the file that
  declares it (an included file's own folder, as Menagerie's MS-Human uses);
- every geom in the world that names a mesh names one the model defines (a
  <default> class may name one it never uses);
- the world has a body.

Prints a one-line summary and exits 0, or prints "error: ..." lines and exits 1.
Standard library only, like the launcher's other scripts.
"""

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

# Each asset with a file, and the compiler attribute naming its folder.
_FOLDERS = {"mesh": "meshdir", "skin": "meshdir", "texture": "texturedir",
            "hfield": "texturedir"}
# Set on each asset: the folder of the file that declared it.
_FROM = "{mjcf_check}from"


def tree(path: Path, main: Path, seen: set) -> ET.Element:
    """The model with every <include> put in place, as MuJoCo reads it."""
    root = ET.parse(path).getroot()
    seen.add(path.resolve())
    for tag in _FOLDERS:
        for asset in root.iter(tag):
            asset.set(_FROM, str(path.parent))

    def expand(element: ET.Element) -> None:
        for index, child in reversed(list(enumerate(element))):
            if child.tag == "include" and child.get("file"):
                name = child.get("file")
                target = next((p.resolve() for p in (path.parent / name, main / name)
                               if p.is_file()), None)
                if target is None:
                    raise ValueError(f"{path.name} includes {name}, which is not there")
                if target in seen:
                    raise ValueError(f"{name} is included twice")
                element.remove(child)
                for offset, grandchild in enumerate(list(tree(target, main, seen))):
                    element.insert(index + offset, grandchild)
            elif isinstance(child.tag, str):
                expand(child)

    expand(root)
    return root


def check(path: Path) -> tuple[list[str], str]:
    try:
        root = tree(path, path.parent, set())
    except (OSError, ValueError, ET.ParseError) as exc:
        return [str(exc)], ""
    if root.tag != "mujoco":
        return [f"{path.name} is not an MJCF model: its root is <{root.tag}>"], ""
    compiler = root.find("compiler")
    settings = compiler.attrib if compiler is not None else {}
    problems = []
    meshes = set()
    files = 0
    for tag, folder in _FOLDERS.items():
        base = path.parent / (settings.get(folder) or settings.get("assetdir") or "")
        for asset in root.iter(tag):
            if tag == "mesh":
                name = asset.get("name") or (Path(asset.get("file", "")).stem or None)
                if name:
                    meshes.add(name)
            name = asset.get("file")
            if not name:
                continue
            files += 1
            if not ((base / name).is_file() or (Path(asset.get(_FROM)) / name).is_file()):
                problems.append(f"<{tag} file=\"{name}\"> is not there: "
                                f"{(base / name).relative_to(path.parent).as_posix()}")
    worlds = list(root.iter("worldbody"))
    for geom in (g for world in worlds for g in world.iter("geom")):
        if geom.get("mesh") and geom.get("mesh") not in meshes:
            problems.append(f"a geom names mesh {geom.get('mesh')!r}, which the model "
                            "does not define")
    # MuJoCo merges every <worldbody>: an included file brings its own.
    bodies = sum(1 for world in worlds for _ in world.iter("body"))
    if not bodies:
        problems.append(f"{path.name} has no body in its world: nothing to import")
    return problems, f"{bodies} bodies, {files} asset files"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: mjcf_check.py model.xml", file=sys.stderr)
        return 2
    problems, summary = check(Path(argv[1]))
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
