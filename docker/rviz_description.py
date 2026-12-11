#!/usr/bin/env python3
"""The description as RViz gets it, on a distro whose RViz turns every glTF mesh.

    rviz_description.py robot.urdf robot_rviz.urdf

The catalog's GLBs are Z-up: they hold the link frame's own coordinates, as an
STL does (tools/meshkit/README.md, *Axes*). RViz on Jazzy and Kilted reads them
that way. From Lyrical on, RViz's mesh loader (ros2/rviz#1482) assumes every
``.glb``, ``.gltf`` and ``.vrm`` is glTF's Y-up and turns it 90 degrees about X
on load, ``(x, y, z) -> (x, -z, y)``, so a Z-up GLB shows lying on its side.

This writes a copy of a flattened URDF in which each mesh RViz will turn is
turned back. The turn happens in the mesh's own coordinates, under the
``scale`` and the ``<origin>``, so the copy composes the origin's rotation with
the inverse turn, ``R' = R * Rx(-90)``, and swaps a mesh's y and z scale, so
that ``R' * S' * Rx(90) = R * S``. Only the RViz path reads the copy: the
description itself, and what Gazebo and Kinema read, are left as they are.
The launcher runs this only where RViz turns GLBs; Jazzy and Kilted get the
description unchanged.

RViz decides by the file name's extension, case-sensitively, and so does this.
It prints the number of meshes it turned back. Exits 2 when it cannot read its
input. Standard library only, as it runs in the ROS container.
"""

from __future__ import annotations

import math
import sys
import xml.etree.ElementTree as ET

#: The extensions RViz's assimp loader turns, compared as it does: case-sensitively.
TURNED = (".glb", ".gltf", ".vrm")

Matrix = list[list[float]]


def turned_by_rviz(filename: str) -> bool:
    return filename.endswith(TURNED)


def rpy_matrix(roll: float, pitch: float, yaw: float) -> Matrix:
    """URDF's rpy: fixed-axis X, then Y, then Z, ``Rz(yaw) Ry(pitch) Rx(roll)``."""
    cr, sr = math.cos(roll), math.sin(roll)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cy, sy = math.cos(yaw), math.sin(yaw)
    return [[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
            [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
            [-sp, cp * sr, cp * cr]]


def matrix_rpy(m: Matrix) -> tuple[float, float, float]:
    """The rpy of a rotation matrix. At pitch +-90 degrees, roll and yaw turn
    about the same axis, and all of it is given to roll."""
    if abs(m[2][0]) >= 1.0 - 1e-12:
        pitch = -math.copysign(math.pi / 2, m[2][0])
        return math.atan2(-m[1][2], m[1][1]), pitch, 0.0
    return (math.atan2(m[2][1], m[2][2]),
            math.asin(-m[2][0]),
            math.atan2(m[1][0], m[0][0]))


def _times(a: Matrix, b: Matrix) -> Matrix:
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


#: The inverse of RViz's turn: Rx(-90 degrees).
UNTURN = [[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]]


def _floats(text: str | None, default: list[float]) -> list[float]:
    values = (text or "").split()
    return [float(v) for v in values] if len(values) == 3 else default


def _number(value: float) -> str:
    value = round(value, 12)
    return f"{0.0 if value == 0 else value:.12g}"


def unturn(element: ET.Element) -> int:
    """Turns back each mesh RViz will turn, in a ``<visual>`` or ``<collision>``.
    Returns how many."""
    count = 0
    for mesh in element.findall("geometry/mesh"):
        if not turned_by_rviz(mesh.get("filename", "")):
            continue
        origin = element.find("origin")
        if origin is None:
            origin = ET.Element("origin", xyz="0 0 0", rpy="0 0 0")
            element.insert(0, origin)
        rotation = _times(rpy_matrix(*_floats(origin.get("rpy"), [0.0, 0.0, 0.0])), UNTURN)
        origin.set("rpy", " ".join(_number(v) for v in matrix_rpy(rotation)))
        scale = mesh.get("scale")
        if scale is not None:
            sx, sy, sz = _floats(scale, [1.0, 1.0, 1.0])
            mesh.set("scale", " ".join(_number(v) for v in (sx, sz, sy)))
        count += 1
    return count


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: rviz_description.py robot.urdf robot_rviz.urdf", file=sys.stderr)
        return 2
    try:
        tree = ET.parse(argv[1])
    except (OSError, ET.ParseError) as exc:
        print(f"rviz_description: cannot read {argv[1]}: {exc}", file=sys.stderr)
        return 2
    count = 0
    for link in tree.getroot().iter("link"):
        for element in [*link.findall("visual"), *link.findall("collision")]:
            count += unturn(element)
    tree.write(argv[2], encoding="utf-8", xml_declaration=True)
    print(count)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
