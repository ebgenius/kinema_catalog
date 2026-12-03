"""docker/label_check.py: an entry's label against its description's structure (#34)."""

import importlib.util
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "docker" / "label_check.py"

_spec = importlib.util.spec_from_file_location("label_check", SCRIPT)
label_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(label_check)


def urdf(*joints, links=()) -> ET.Element:
    """A robot from ``(name, type, parent, child)`` joints, with a ``mimic``
    when the type ends in ``+mimic``; its links are the ones the joints name."""
    names = list(links)
    body = []
    for name, kind, parent, child in joints:
        mimic = kind.endswith("+mimic")
        kind = kind.removesuffix("+mimic")
        names += [n for n in (parent, child) if n not in names]
        body.append(f'<joint name="{name}" type="{kind}"><parent link="{parent}"/>'
                    f'<child link="{child}"/>'
                    + ('<mimic joint="j1"/>' if mimic else "") + "</joint>")
    text = "<robot name='r'>" + "".join(f'<link name="{n}"/>' for n in names) \
        + "".join(body) + "</robot>"
    return ET.fromstring(text)


def chain(prefix, start, types):
    """Joints in a row from ``start``: one per type."""
    joints, parent = [], start
    for number, kind in enumerate(types, 1):
        child = f"{prefix}{number}"
        joints.append((f"{prefix}j{number}", kind, parent, child))
        parent = child
    return joints


def legs(count, base="trunk"):
    joints = [("mount", "fixed", "base", base), ("imu", "fixed", base, "imu_link")]
    for leg in range(count):
        joints += chain(f"leg{leg}_", base, ["revolute"] * 3 + ["fixed"])
    return urdf(*joints)


# ------------------------------------------------------------- by label

def test_a_quadruped_with_four_legs_passes_and_with_three_does_not():
    assert label_check.warnings(legs(4), "robot", "quadruped") == []
    assert label_check.warnings(legs(3), "robot", "quadruped") == ["a quadruped with 3 legs"]


def test_a_pan_tilt_head_is_not_a_leg():
    """ANYmal D carries an inspection payload that pans and tilts: two joints, a
    head's, where a leg has three."""
    robot = legs(4)
    for joint in chain("head", "trunk", ["revolute", "revolute"]):
        robot.append(ET.fromstring(
            f'<joint name="{joint[0]}" type="{joint[1]}"><parent link="{joint[2]}"/>'
            f'<child link="{joint[3]}"/></joint>'))
        robot.append(ET.fromstring(f'<link name="{joint[3]}"/>'))
    assert label_check.warnings(robot, "robot", "quadruped") == []


def test_a_wheeled_quadruped_still_has_four_legs():
    """b2w: a wheel at the end of each leg is that leg's, not a leg of its own."""
    joints = [("mount", "fixed", "base", "trunk")]
    for leg in range(4):
        joints += chain(f"leg{leg}_", "trunk", ["revolute"] * 3 + ["continuous"])
    assert label_check.warnings(urdf(*joints), "robot", "quadruped") == []


def test_a_spine_does_not_merge_the_legs_it_carries():
    """A joint above the hips -- a spine, with the front legs on a torso of their
    own -- is not the start of one leg with four feet."""
    joints = [("mount", "fixed", "base", "rear")]
    joints += chain("spine", "rear", ["revolute"])
    for leg in range(2):
        joints += chain(f"front{leg}_", "spine1", ["revolute"] * 3)
        joints += chain(f"rear{leg}_", "rear", ["revolute"] * 3)
    assert label_check.warnings(urdf(*joints), "robot", "quadruped") == []


def test_a_spine_carrying_every_leg_is_still_four_legs():
    joints = [("mount", "fixed", "base", "pelvis")] + chain("spine", "pelvis", ["revolute"])
    for leg in range(4):
        joints += chain(f"leg{leg}_", "spine1", ["revolute"] * 3)
    assert label_check.warnings(urdf(*joints), "robot", "quadruped") == []


def test_a_foot_that_forks_is_still_one_leg():
    """Toes that move, or a foot with sensor frames, end the leg; they are not
    legs of their own, nor do they hide the leg above them."""
    joints = [("mount", "fixed", "base", "trunk")]
    for leg in range(4):
        joints += chain(f"leg{leg}_", "trunk", ["revolute"] * 3)
        foot = f"leg{leg}_3"
        joints += [(f"leg{leg}_toe_a", "revolute", foot, f"leg{leg}_ta"),
                   (f"leg{leg}_toe_b", "revolute", foot, f"leg{leg}_tb"),
                   (f"leg{leg}_contact", "fixed", foot, f"leg{leg}_c")]
    assert label_check.warnings(urdf(*joints), "robot", "quadruped") == []


def test_a_mobile_robot_needs_wheels():
    spinning = urdf(("left", "continuous", "base", "wl"), ("right", "continuous", "base", "wr"))
    named = urdf(("left_wheel_joint", "revolute", "base", "wl"))
    neither = urdf(("lidar", "fixed", "base", "laser"))
    assert label_check.warnings(spinning, "robot", "mobile") == []
    assert label_check.warnings(named, "robot", "mobile") == []
    assert label_check.warnings(neither, "robot", "mobile") == [
        "a mobile robot with no wheels: no continuous joint, and none named for a wheel"]


def test_an_arm_needs_four_moving_joints_in_a_row():
    six = urdf(*chain("a", "base", ["fixed"] + ["revolute"] * 6))
    scara = urdf(*chain("a", "base", ["revolute", "revolute", "prismatic", "revolute"]))
    three = urdf(*chain("a", "base", ["revolute"] * 3 + ["fixed"]))
    assert label_check.warnings(six, "robot", "arm") == []
    assert label_check.warnings(scara, "robot", "arm") == []
    assert label_check.warnings(three, "robot", "arm") == [
        "an arm whose longest chain has 3 moving joints, fewer than 4"]


def test_an_arms_mimic_joints_are_not_counted():
    """A palletizer's linkage follows its axes; it adds none."""
    linked = urdf(*chain("a", "base", ["revolute"] * 3 + ["revolute+mimic"] * 2))
    assert label_check.warnings(linked, "robot", "arm") == [
        "an arm whose longest chain has 3 moving joints, fewer than 4"]


def test_an_end_effector_is_small_rooted_once_and_without_wheels():
    gripper = urdf(("left", "prismatic", "body", "fl"), ("right", "prismatic", "body", "fr"))
    assert label_check.warnings(gripper, "end_effector", None) == []
    wheeled = urdf(("left", "continuous", "body", "wl"))
    assert label_check.warnings(wheeled, "end_effector", None) == [
        "an end_effector with continuous joints, as wheels have: left"]
    two = urdf(("a", "fixed", "body", "x"), links=("stray",))
    assert label_check.warnings(two, "hand", None) == ["a hand with 2 roots, not one"]
    big = urdf(*chain("f", "palm", ["revolute"] * 31))
    assert label_check.warnings(big, "hand", None) == ["a hand with 32 links, more than 30"]


@pytest.mark.parametrize("category", ["dual_arm", "mobile_manipulator", "humanoid"])
def test_labels_without_a_rule_are_not_judged(category):
    assert label_check.warnings(legs(1), "robot", category) == []


# ------------------------------------------------------------- the script

def run(tmp_path, entry, robot: ET.Element, wanted="x"):
    index = tmp_path / "catalog.json"
    index.write_text(json.dumps({"entries": [{"id": "x", **entry}]}), encoding="utf-8")
    path = tmp_path / "robot.urdf"
    path.write_bytes(ET.tostring(robot))
    return subprocess.run([sys.executable, "-I", str(SCRIPT), str(index), wanted, str(path)],
                          capture_output=True, text=True, check=False)


def test_the_script_prints_its_warnings_and_exits_0(tmp_path):
    result = run(tmp_path, {"kind": "robot", "category": "quadruped"}, legs(3))
    assert (result.returncode, result.stdout) == (0, "a quadruped with 3 legs\n")
    result = run(tmp_path, {"kind": "robot", "category": "quadruped"}, legs(4))
    assert (result.returncode, result.stdout) == (0, "")


def test_the_script_says_when_it_cannot_check(tmp_path):
    """Exit 2, so the container's --check says "label not checked" rather than
    reading silence as agreement."""
    result = run(tmp_path, {"kind": "robot", "category": "arm"}, legs(4), wanted="nope")
    assert result.returncode == 2 and "no entry 'nope'" in result.stderr
    (tmp_path / "robot.urdf").write_text("<robot", encoding="utf-8")
    result = subprocess.run([sys.executable, "-I", str(SCRIPT), str(tmp_path / "catalog.json"),
                             "x", str(tmp_path / "robot.urdf")], capture_output=True, text=True,
                            check=False)
    assert result.returncode == 2 and "cannot read" in result.stderr
