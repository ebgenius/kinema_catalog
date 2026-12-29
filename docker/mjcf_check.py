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


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: mjcf_check.py model.xml", file=sys.stderr)
        return 2
    try:
        import mujoco  # noqa: F401
    except ImportError:
        print("error: MuJoCo is not installed here", file=sys.stderr)
        return NO_MUJOCO
    # The launcher mounts the checkout, including meshkit's source. Only
    # the shared checker and MuJoCo are needed in this interpreter.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/meshkit/src"))
    from meshkit.mjcf_check import check

    problems, summary = check(Path(argv[1]))
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
