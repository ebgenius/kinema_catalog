#!/usr/bin/env python3
"""The description as Gazebo gets it: a copy that spawns, stands and follows the sliders.

    gz_description.py robot.urdf robot_gz.urdf [--fix-base] [--controllers]

Writes a copy of a flattened URDF for Gazebo alone. The description itself,
and what RViz and Kinema read, is left as it is. The copy differs in three
ways, each only where needed.

**Mass (always).** When sdformat turns a URDF into SDF, it first lumps every
link on a fixed joint into its parent. It then drops any lumped body without
mass, and with it every link and joint below. A description with no
``<inertial>`` anywhere, such as ABB's IRB 4600 (#53), reaches Gazebo as a
model with no links. So each body that would arrive without mass gets a
default inertial, on the link that heads it. A body is a link together with
everything fixed to it; its head is the root or the child of a moving joint.
A body that has mass anywhere in it is left alone. A fixed joint that
``<gazebo>`` tells sdformat to keep (``preserveFixedJoint``,
``disableFixedJointLumping``) is not lumped, so its child heads a body of its
own. A root link named ``world`` is Gazebo's world, not a body, and a link
fixed to it heads a body, since sdformat never lumps into the world.

The default is for looking at the robot, not for simulating it: 1 kg, and the
inertia of a 0.25 m cube about its centre.

**A fixed base (``--fix-base``, for arms).** The root is fixed to the world
with a joint, so an arm stands where it is spawned instead of falling over.
A description whose root is already ``world`` is left as it is.

**Controllers (``--controllers``).** Each moving joint gets Gazebo's
JointPositionController, commanded by velocity, so it goes where it's told
whatever its mass. Each listens on Gazebo's default topic,
``/model/<model>/joint/<joint>/0/cmd_pos``. That is the same topic Gazebo's
own *Joint position controller* panel publishes on, and the one the launcher
bridges the Joint State Publisher's sliders to. Gazebo holds a joint to its
``<limit>``, so a controlled joint whose limit allows no effort or no speed,
such as ABB's ``effort="0"``, gets some of each; otherwise nothing could move
it and it would hang as gravity left it.

Prints what it changed on stdout, one line each: ``mass <link>``,
``fixed <root>``, ``joint <name>`` and ``limit <joint>``. Exits 2 when it cannot read its input.
Standard library only, as it runs in the ROS container.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET

MASS = 1.0
#: A solid 0.25 m cube's, about its centre: m * (a^2 + a^2) / 12.
INERTIA = round(MASS * 2 * 0.25**2 / 12, 6)
#: The <gazebo> flags that keep a fixed joint, and with it its child's body.
KEEPS_JOINT = ("preserveFixedJoint", "disableFixedJointLumping")
#: What --controllers gives a joint whose <limit> allows no effort (N m or N)
#: or no speed (rad/s or m/s): enough to move any default-mass link briskly.
EFFORT = 10000.0
VELOCITY = 2.0
#: Joints that move, and so get a controller.
MOVING = ("revolute", "continuous", "prismatic")
#: The joint --fix-base adds, from the world to the root.
WORLD_JOINT = "kinema_world_fixed"
CONTROLLER = ("gz-sim-joint-position-controller-system",
              "gz::sim::systems::JointPositionController")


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


def _joints(robot: ET.Element):
    """``(joint, type, parent, child)`` for every joint naming both its links."""
    for joint in robot.findall("joint"):
        parent, child = joint.find("parent"), joint.find("child")
        if parent is not None and child is not None:
            yield joint, joint.get("type"), parent.get("link"), child.get("link")


def roots(robot: ET.Element) -> list[str]:
    """Links that are no joint's child, in document order."""
    children = {child for _, _, _, child in _joints(robot)}
    return [link.get("name") for link in robot.findall("link")
            if link.get("name") not in children]


def massless_heads(robot: ET.Element) -> list[str]:
    """The links that head a body with no mass in it, in document order."""
    links = {link.get("name"): link for link in robot.findall("link")}
    kept = {
        gazebo.get("reference")
        for gazebo in robot.findall("gazebo")
        if gazebo.get("reference") and any(_true(gazebo.find(flag)) for flag in KEEPS_JOINT)
    }
    fixed_below: dict[str, list[str]] = {}
    heads = [name for name in roots(robot) if name != "world"]
    for joint, kind, parent, child in _joints(robot):
        # sdformat never lumps into ``world``: a link fixed to it is a body.
        if kind == "fixed" and joint.get("name") not in kept and parent != "world":
            fixed_below.setdefault(parent, []).append(child)
        else:
            heads.append(child)

    def body_has_mass(name: str, seen: set[str]) -> bool:
        if name in seen:
            return False
        seen.add(name)
        link = links.get(name)
        if link is not None and _has_mass(link):
            return True
        return any(body_has_mass(below, seen) for below in fixed_below.get(name, []))

    order = {name: i for i, name in enumerate(links)}
    candidates = sorted({h for h in heads if h in links}, key=order.get)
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


def fix_base(robot: ET.Element) -> list[str]:
    """Fix each root to the world; the roots fixed. None when ``world`` is the root."""
    tops = roots(robot)
    if "world" in tops:
        return []
    ET.SubElement(robot, "link", name="world")
    for number, top in enumerate(tops):
        joint = ET.SubElement(robot, "joint", name=WORLD_JOINT + (f"_{number}" if number else ""),
                              type="fixed")
        ET.SubElement(joint, "parent", link="world")
        ET.SubElement(joint, "child", link=top)
    return tops


def _positive(value: str | None) -> bool:
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def free_limits(joint: ET.Element) -> bool:
    """Give a joint whose ``<limit>`` allows no effort or no speed some of each.

    Gazebo holds a joint to its limits, so ``effort="0"`` (ABB's, #53) means no
    controller can move it, and it hangs as gravity leaves it. True if changed."""
    limit = joint.find("limit")
    if limit is None:
        return False
    changed = False
    if not _positive(limit.get("effort")):
        limit.set("effort", f"{EFFORT}")
        changed = True
    if not _positive(limit.get("velocity")):
        limit.set("velocity", f"{VELOCITY}")
        changed = True
    return changed


def add_controllers(robot: ET.Element) -> tuple[list[str], list[str]]:
    """A velocity-commanded position controller on each moving joint.

    Returns the joints controlled, and those whose limits were freed for it."""
    moving = [joint for joint, kind, _, _ in _joints(robot) if kind in MOVING]
    names = [joint.get("name") for joint in moving]
    freed = [joint.get("name") for joint in moving if free_limits(joint)]
    if names:
        gazebo = ET.SubElement(robot, "gazebo")
        for name in names:
            plugin = ET.SubElement(gazebo, "plugin", filename=CONTROLLER[0], name=CONTROLLER[1])
            ET.SubElement(plugin, "joint_name").text = name
            ET.SubElement(plugin, "use_velocity_commands").text = "true"
    return names, freed


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    flags = {a for a in argv[1:] if a.startswith("--")}
    if len(args) != 2 or flags - {"--fix-base", "--controllers"}:
        print("usage: gz_description.py robot.urdf robot_gz.urdf [--fix-base] [--controllers]",
              file=sys.stderr)
        return 2
    try:
        tree = ET.parse(args[0])
    except (OSError, ET.ParseError) as exc:
        print(f"gz_description: cannot read {args[0]}: {exc}", file=sys.stderr)
        return 2
    robot = tree.getroot()
    links = {link.get("name"): link for link in robot.findall("link")}
    said = []
    for name in massless_heads(robot):
        give_inertia(links[name])
        said.append(f"mass {name}")
    if "--fix-base" in flags:
        said += [f"fixed {name}" for name in fix_base(robot)]
    if "--controllers" in flags:
        controlled, freed = add_controllers(robot)
        said += [f"joint {name}" for name in controlled]
        said += [f"limit {name}" for name in freed]
    tree.write(args[1], encoding="utf-8", xml_declaration=True)
    for line in said:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
