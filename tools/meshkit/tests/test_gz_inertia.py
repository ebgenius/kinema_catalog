"""docker/gz_inertia.py: a default inertial where Gazebo would drop a massless body (#53)."""

import importlib.util
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "docker" / "gz_inertia.py"

_spec = importlib.util.spec_from_file_location("gz_inertia", SCRIPT)
gz_inertia = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gz_inertia)

MASS = ('<inertial><mass value="2"/>'
        '<inertia ixx="0.1" ixy="0" ixz="0" iyy="0.1" iyz="0" izz="0.1"/></inertial>')


def urdf(*joints, massive=(), extra="") -> ET.Element:
    """A robot from ``(name, type, parent, child)`` joints. The links in
    ``massive`` have an inertial; the others have none."""
    names = []
    for _, _, parent, child in joints:
        names += [n for n in (parent, child) if n not in names]
    links = "".join(f'<link name="{n}">{MASS if n in massive else ""}</link>' for n in names)
    body = "".join(f'<joint name="{name}" type="{kind}"><parent link="{parent}"/>'
                   f'<child link="{child}"/></joint>'
                   for name, kind, parent, child in joints)
    return ET.fromstring(f"<robot name='r'>{links}{body}{extra}</robot>")


ARM = [("base_link-base", "fixed", "base_link", "base")] + [
    (f"joint_{i}", "revolute", f"link_{i - 1}" if i > 1 else "base_link", f"link_{i}")
    for i in range(1, 7)
] + [("joint_6-flange", "fixed", "link_6", "flange"), ("link_6-tool0", "fixed", "flange", "tool0")]


def test_an_arm_with_no_inertial_gets_one_per_moving_body():
    # ABB's IRB 4600: Gazebo dropped base_link, and everything with it.
    heads = gz_inertia.massless_heads(urdf(*ARM))
    assert heads == ["base_link"] + [f"link_{i}" for i in range(1, 7)]


def test_frames_fixed_to_a_body_are_not_given_mass_of_their_own():
    heads = gz_inertia.massless_heads(urdf(*ARM))
    assert not {"base", "flange", "tool0"} & set(heads)


def test_a_complete_description_is_left_alone():
    links = ["base_link", "base", "flange", "tool0"] + [f"link_{i}" for i in range(1, 7)]
    assert gz_inertia.massless_heads(urdf(*ARM, massive=links)) == []


def test_mass_anywhere_in_a_body_is_enough():
    # A mobile base's footprint has no mass; the base_link fixed below it does.
    robot = urdf(("footprint", "fixed", "base_footprint", "base_link"),
                 ("wheel", "continuous", "base_link", "wheel_link"),
                 massive=["base_link", "wheel_link"])
    assert gz_inertia.massless_heads(robot) == []


def test_a_world_root_is_not_a_body_but_a_link_fixed_to_it_is():
    robot = urdf(("anchor", "fixed", "world", "base"), ("j", "revolute", "base", "arm"),
                 massive=["arm"])
    assert gz_inertia.massless_heads(robot) == ["base"]


def test_a_fixed_joint_gazebo_keeps_heads_a_body():
    keep = "<gazebo reference='t'><preserveFixedJoint>true</preserveFixedJoint></gazebo>"
    robot = urdf(("t", "fixed", "base", "tool"), massive=["base"], extra=keep)
    assert gz_inertia.massless_heads(robot) == ["tool"]
    lumped = urdf(("t", "fixed", "base", "tool"), massive=["base"])
    assert gz_inertia.massless_heads(lumped) == []


def test_a_zero_mass_counts_as_none_and_is_replaced():
    robot = ET.fromstring(
        "<robot name='r'><link name='base'><inertial><mass value='0'/></inertial></link></robot>")
    assert gz_inertia.massless_heads(robot) == ["base"]
    gz_inertia.give_inertia(robot.find("link"))
    inertials = robot.findall("link/inertial")
    assert len(inertials) == 1
    assert float(inertials[0].find("mass").get("value")) == gz_inertia.MASS


def test_the_script_writes_the_copy_and_names_what_it_changed(tmp_path):
    source, copy = tmp_path / "robot.urdf", tmp_path / "robot_gz.urdf"
    ET.ElementTree(urdf(*ARM, massive=["base_link"])).write(source)
    before = source.read_bytes()
    done = subprocess.run([sys.executable, str(SCRIPT), str(source), str(copy)],
                          capture_output=True, text=True, check=True)
    assert done.stderr.split() == [f"link_{i}" for i in range(1, 7)]
    written = ET.parse(copy).getroot()
    with_mass = {link.get("name") for link in written.findall("link")
                 if link.find("inertial") is not None}
    assert with_mass == {"base_link"} | {f"link_{i}" for i in range(1, 7)}
    # The base keeps its own inertial, untouched.
    assert written.find("link[@name='base_link']/inertial/mass").get("value") == "2"
    # The description itself, what RViz and Kinema read, is not touched.
    assert source.read_bytes() == before


def test_unreadable_input_exits_2(tmp_path):
    bad = tmp_path / "bad.urdf"
    bad.write_text("<robot>")
    done = subprocess.run([sys.executable, str(SCRIPT), str(bad), str(tmp_path / "out.urdf")],
                          capture_output=True, text=True)
    assert done.returncode == 2
