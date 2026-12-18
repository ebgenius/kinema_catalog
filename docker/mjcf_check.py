#!/usr/bin/env python3
"""--check for an MJCF entry: the model loaded by MuJoCo itself.

RViz and Gazebo read URDF, so an MJCF entry has no viewer path to check. What
--check holds it to instead is that MuJoCo loads it: MuJoCo is the authority on
what a model reads (includes, attached models, <compiler> sections, default
classes, strippath, every mesh, texture and height field, each decoded), so
the check asks it rather than imitating its rules. A model that loads must also
have a body in its world: a keyframe or actuator file loads, and is no robot.

The image carries MuJoCo in a venv of its own (Dockerfile); run this with that
venv's python. Prints a one-line summary and exits 0; or prints "error: ..."
lines and exits 1; or exits 3 when MuJoCo is not installed (an image built
before it was added, or on humble/iron), which --check reports as a failure.
"""

import sys
from pathlib import Path

NO_MUJOCO = 3


def check(path: Path) -> tuple[list[str], str]:
    import mujoco

    try:
        # Absolute: MuJoCo reads an included file's assets beside it, and that
        # lookup goes wrong when it is given a path relative to elsewhere. Not
        # resolved: a symlinked entry reads its files from where the link is.
        model = mujoco.MjModel.from_xml_path(str(path.absolute()))
    except Exception as exc:  # noqa: BLE001 - MuJoCo raises ValueError, among others
        lines = [line.strip() for line in str(exc).splitlines() if line.strip()]
        return [line.removeprefix("Error: ") for line in lines] or [type(exc).__name__], ""
    bodies = model.nbody - 1        # body 0 is the world
    if not bodies:
        return [f"{path.name} has no body in its world: nothing to import"], ""
    return [], (f"{bodies} bodies, {model.nmesh} meshes, {model.ntex} textures; "
                f"MuJoCo {mujoco.__version__}")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: mjcf_check.py model.xml", file=sys.stderr)
        return 2
    try:
        import mujoco  # noqa: F401
    except ImportError:
        print("error: MuJoCo is not installed here", file=sys.stderr)
        return NO_MUJOCO
    problems, summary = check(Path(argv[1]))
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
