#!/usr/bin/env python3
"""Does an entry's label agree with its flattened description? Warnings, never failures.

    label_check.py catalog.json <id> robot.urdf

Prints one line per disagreement between what catalog.json calls the entry
(its kind and category, #34) and the structure of its URDF, and exits 0
whatever it finds: the rules have honest exceptions, so a warning asks for a
look rather than refusing the entry. Exits 2 when it cannot read its inputs.

The rules, by label:

- an ``end_effector`` or ``hand``: no ``continuous`` joints (a wheel's), no
  more than 30 links, and one root;
- a ``quadruped``: four legs, counted as the limbs of at least three moving
  joints in a row (hip, thigh, knee), so a pan-tilt head is no leg, and a spine
  joint above two of them does not make them one;
- a ``mobile`` robot: wheels, as a ``continuous`` joint or one named for a wheel;
- an ``arm``: a serial chain of at least four moving joints, mimic joints left out.

What a label *should* be, nothing here can say: that is checked by hand when
the entry is added. Standard library only, as it runs in the ROS container.
"""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET

#: Joints that move: what a chain is counted in.
MOVING = ("revolute", "continuous", "prismatic")
#: Above this, an end effector or hand is more likely a robot labelled wrongly.
MOST_LINKS = 30
#: An arm's serial chain has at least this many moving joints.
ARM_JOINTS = 4
#: A quadruped's legs.
LEGS = 4
#: A leg's moving joints, at least: its hip's two and its knee. A pan-tilt
#: head's two (ANYmal D's inspection payload) are not a leg.
LEG_JOINTS = 3


class Structure:
    """The kinematic tree of a URDF, as the rules need it."""

    def __init__(self, root: ET.Element):
        self.links = {link.get("name") for link in root.findall("link")}
        self.joints = []
        for joint in root.findall("joint"):
            parent, child = joint.find("parent"), joint.find("child")
            if parent is None or child is None:
                continue
            self.joints.append({
                "name": joint.get("name") or "",
                "type": joint.get("type") or "",
                "parent": parent.get("link"),
                "child": child.get("link"),
                "mimic": joint.find("mimic") is not None,
            })
        self.below = {}
        for joint in self.joints:
            self.below.setdefault(joint["parent"], []).append(joint)
        children = {joint["child"] for joint in self.joints}
        self.roots = sorted(self.links - children)

    def moving(self, joint) -> bool:
        return joint["type"] in MOVING and not joint["mimic"]

    def paths(self):
        """Every root-to-leaf path, as its list of joints."""
        stack = [(root, []) for root in self.roots]
        seen = set()
        while stack:
            link, path = stack.pop()
            if link in seen:            # a malformed file's loop: walk it once
                continue
            seen.add(link)
            below = self.below.get(link, [])
            if not below:
                yield path
            for joint in below:
                stack.append((joint["child"], path + [joint]))

    def longest_chain(self) -> int:
        return max((sum(self.moving(j) for j in path) for path in self.paths()), default=0)

    def reach(self, joint, seen=frozenset()) -> int:
        """The most moving joints in a row from ``joint`` down, itself included."""
        if joint["child"] in seen:          # a malformed file's loop
            return 0
        seen = seen | {joint["child"]}
        below = self.below.get(joint["child"], [])
        return self.moving(joint) + max((self.reach(j, seen) for j in below), default=0)

    def limbs(self, at_least: int) -> int:
        """Limbs of at least ``at_least`` moving joints in a row.

        A limb is what hangs from a fork, counted once whatever its foot carries,
        unless it forks into two limbs or more itself: a spine or a front torso
        that carries two legs is those two legs, not one long one."""
        def count(joint, seen) -> int:
            if joint["child"] in seen:
                return 0
            seen = seen | {joint["child"]}
            inner = sum(count(j, seen) for j in self.below.get(joint["child"], []))
            if inner >= 2:
                return inner
            return 1 if self.reach(joint) >= at_least else 0

        return sum(count(joint, frozenset({root}))
                   for root in self.roots for joint in self.below.get(root, []))

    def wheels(self) -> bool:
        return any(joint["type"] == "continuous" or "wheel" in joint["name"].lower()
                   for joint in self.joints)


def warnings(urdf: ET.Element, kind: str, category: str | None) -> list[str]:
    """What disagrees between this label and this description."""
    tree = Structure(urdf)
    found = []
    if kind in ("end_effector", "hand"):
        a = "an" if kind[0] in "aeiou" else "a"
        spinning = [j["name"] for j in tree.joints if j["type"] == "continuous"]
        if spinning:
            found.append(f"{a} {kind} with continuous joints, as wheels have: "
                         f"{', '.join(spinning[:3])}")
        if len(tree.links) > MOST_LINKS:
            found.append(f"{a} {kind} with {len(tree.links)} links, more than {MOST_LINKS}")
        if len(tree.roots) != 1:
            found.append(f"{a} {kind} with {len(tree.roots)} roots, not one")
    if category == "quadruped":
        legs = tree.limbs(LEG_JOINTS)
        if legs != LEGS:
            found.append(f"a quadruped with {legs} legs")
    elif category == "mobile":
        if not tree.wheels():
            found.append("a mobile robot with no wheels: no continuous joint, "
                         "and none named for a wheel")
    elif category == "arm":
        chain = tree.longest_chain()
        if chain < ARM_JOINTS:
            found.append(f"an arm whose longest chain has {chain} moving joints, "
                         f"fewer than {ARM_JOINTS}")
    return found


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: label_check.py catalog.json <id> robot.urdf", file=sys.stderr)
        return 2
    index, wanted, urdf = argv
    try:
        with open(index, encoding="utf-8") as handle:
            entries = json.load(handle)["entries"]
        root = ET.parse(urdf).getroot()
    except (OSError, ValueError, KeyError, ET.ParseError) as exc:
        print(f"label_check: cannot read its inputs: {exc}", file=sys.stderr)
        return 2
    entry = next((e for e in entries if e.get("id") == wanted), None)
    if entry is None:
        print(f"label_check: no entry {wanted!r} in {index}", file=sys.stderr)
        return 2
    for line in warnings(root, entry.get("kind", "robot"), entry.get("category")):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
