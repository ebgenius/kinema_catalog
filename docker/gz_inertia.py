#!/usr/bin/env python3
"""Give Gazebo a robot it won't drop: a default inertial where a description has none.

    gz_inertia.py robot.urdf robot_gz.urdf

When sdformat turns a URDF into SDF, it first lumps every link on a fixed
joint into its parent. Then it drops any lumped body without mass, and with
it every link and joint below. A description with no ``<inertial>`` anywhere,
such as ABB's IRB 4600 (#53), reaches Gazebo as a model with no links. RViz
draws the same description perfectly, because it never asks about mass.

This writes a copy for Gazebo alone. Each body that would arrive without mass
gets one default inertial, on the link that heads it. A body is a link
together with everything fixed to it, and its head is the root or the child
of a moving joint. The description itself, and what RViz and Kinema read,
stay as they are. A body that has mass anywhere in it is left alone, so a
description that is complete comes out unchanged.

A fixed joint that ``<gazebo>`` tells sdformat to keep (``preserveFixedJoint``,
``disableFixedJointLumping``) is not lumped, so its child is a body of its
own. A root link named ``world`` is Gazebo's world, not a body, and a link
fixed to it heads a body of its own, as sdformat never lumps into the world.

The default is for looking at the robot paused, as the launcher spawns it,
not for simulating it: 1 kg, and the inertia of a 0.25 m cube about its
centre. Press Play and it falls the way any unactuated robot does.

Prints the links it gave an inertial, one per line, on stderr. Exits 2 when
it cannot read its input. Standard library only, as it runs in the ROS
container.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET

MASS = 1.0
#: A solid 0.25 m cube's, about its centre: m * (a^2 + a^2) / 12.
INERTIA = round(MASS * 2 * 0.25**2 / 12, 6)
#: The <gazebo> flags that keep a fixed joint, and with it its child's body.
KEEPS_JOINT = ("preserveFixedJoint", "disableFixedJointLumping")


def _true(element: ET.Element | None) -> bool:
    return element is not None and (element.text or "").strip().lower() in ("true", "1")


def _has_mass(link: ET.Element) -> bool:
    mass = link.find("inertial/mass")
    if mass is None:
        return False
    try:
        return float(mass.get("value", "0")) > 0
    except ValueError:
        return False


def massless_heads(robot: ET.Element) -> list[str]:
    """The links that head a body with no mass in it, in document order."""
    links = {link.get("name"): link for link in robot.findall("link")}
    kept = {
        gazebo.get("reference")
        for gazebo in robot.findall("gazebo")
        if gazebo.get("reference") and any(_true(gazebo.find(flag)) for flag in KEEPS_JOINT)
    }
    fixed_below: dict[str, list[str]] = {}
    heads: list[str] = []
    children = set()
    for joint in robot.findall("joint"):
        parent = joint.find("parent")
        child = joint.find("child")
        if parent is None or child is None:
            continue
        parent_name, child_name = parent.get("link"), child.get("link")
        children.add(child_name)
        # sdformat never lumps into ``world``: a link fixed to it is a body.
        if (joint.get("type") == "fixed" and joint.get("name") not in kept
                and parent_name != "world"):
            fixed_below.setdefault(parent_name, []).append(child_name)
        else:
            heads.append(child_name)
    roots = [name for name in links if name not in children and name != "world"]

    def body_has_mass(name: str, seen: set[str]) -> bool:
        if name in seen:
            return False
        seen.add(name)
        link = links.get(name)
        if link is not None and _has_mass(link):
            return True
        return any(body_has_mass(below, seen) for below in fixed_below.get(name, []))

    order = {name: i for i, name in enumerate(links)}
    candidates = sorted(set(roots) | {h for h in heads if h in links}, key=order.get)
    return [name for name in candidates if not body_has_mass(name, set())]


def give_inertia(link: ET.Element) -> None:
    """Replace ``link``'s inertial, if any (a zero mass is none), with the default."""
    for old in link.findall("inertial"):
        link.remove(old)
    inertial = ET.SubElement(link, "inertial")
    ET.SubElement(inertial, "origin", xyz="0 0 0", rpy="0 0 0")
    ET.SubElement(inertial, "mass", value=f"{MASS}")
    ET.SubElement(inertial, "inertia", ixx=f"{INERTIA}", ixy="0", ixz="0",
                  iyy=f"{INERTIA}", iyz="0", izz=f"{INERTIA}")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    try:
        tree = ET.parse(argv[1])
    except (OSError, ET.ParseError) as exc:
        print(f"gz_inertia: cannot read {argv[1]}: {exc}", file=sys.stderr)
        return 2
    robot = tree.getroot()
    links = {link.get("name"): link for link in robot.findall("link")}
    for name in massless_heads(robot):
        give_inertia(links[name])
        print(name, file=sys.stderr)
    tree.write(argv[2], encoding="utf-8", xml_declaration=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
