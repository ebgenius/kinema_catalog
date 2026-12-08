"""docker/gz_description.py and gz_joint_relay.py: the description as Gazebo gets it (#53)."""

import importlib.util
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "docker" / "gz_description.py"

_spec = importlib.util.spec_from_file_location("gz_description", SCRIPT)
gz_description = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gz_description)

_relay_spec = importlib.util.spec_from_file_location(
    "gz_joint_relay", REPO / "docker" / "gz_joint_relay.py")
gz_joint_relay = importlib.util.module_from_spec(_relay_spec)
_relay_spec.loader.exec_module(gz_joint_relay)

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
    heads = gz_description.massless_heads(urdf(*ARM))
    assert heads == ["base_link"] + [f"link_{i}" for i in range(1, 7)]


def test_frames_fixed_to_a_body_are_not_given_mass_of_their_own():
    heads = gz_description.massless_heads(urdf(*ARM))
    assert not {"base", "flange", "tool0"} & set(heads)


def test_a_complete_description_is_left_alone():
    links = ["base_link", "base", "flange", "tool0"] + [f"link_{i}" for i in range(1, 7)]
    assert gz_description.massless_heads(urdf(*ARM, massive=links)) == []


def test_mass_anywhere_in_a_body_is_enough():
    # A mobile base's footprint has no mass; the base_link fixed below it does.
    robot = urdf(("footprint", "fixed", "base_footprint", "base_link"),
                 ("wheel", "continuous", "base_link", "wheel_link"),
                 massive=["base_link", "wheel_link"])
    assert gz_description.massless_heads(robot) == []


def test_a_world_root_is_not_a_body_but_a_link_fixed_to_it_is():
    robot = urdf(("anchor", "fixed", "world", "base"), ("j", "revolute", "base", "arm"),
                 massive=["arm"])
    assert gz_description.massless_heads(robot) == ["base"]


def test_a_fixed_joint_gazebo_keeps_heads_a_body():
    keep = "<gazebo reference='t'><preserveFixedJoint>true</preserveFixedJoint></gazebo>"
    robot = urdf(("t", "fixed", "base", "tool"), massive=["base"], extra=keep)
    assert gz_description.massless_heads(robot) == ["tool"]
    lumped = urdf(("t", "fixed", "base", "tool"), massive=["base"])
    assert gz_description.massless_heads(lumped) == []


def test_sdformat_s_yes_counts_as_keeping_the_joint():
    # A massless base kept apart from a massive tool still needs its own mass.
    keep = "<gazebo reference='t'><preserveFixedJoint>yes</preserveFixedJoint></gazebo>"
    robot = urdf(("t", "fixed", "base", "tool"), massive=["tool"], extra=keep)
    assert gz_description.massless_heads(robot) == ["base"]


def test_a_zero_mass_counts_as_none_and_is_replaced():
    robot = ET.fromstring(
        "<robot name='r'><link name='base'><inertial><mass value='0'/></inertial></link></robot>")
    assert gz_description.massless_heads(robot) == ["base"]
    gz_description.give_inertia(robot.find("link"))
    inertials = robot.findall("link/inertial")
    assert len(inertials) == 1
    assert float(inertials[0].find("mass").get("value")) == gz_description.MASS


def test_the_script_writes_the_copy_and_names_what_it_changed(tmp_path):
    source, copy = tmp_path / "robot.urdf", tmp_path / "robot_gz.urdf"
    ET.ElementTree(urdf(*ARM, massive=["base_link"])).write(source)
    before = source.read_bytes()
    done = subprocess.run([sys.executable, str(SCRIPT), str(source), str(copy)],
                          capture_output=True, text=True, check=True)
    lines = done.stdout.splitlines()
    eye, quaternion = gz_description.camera(urdf(*ARM, massive=["base_link"]))
    assert lines[0] == "camera " + " ".join(f"{v:g}" for v in eye + quaternion)
    assert lines[1:] == [f"mass link_{i}" for i in range(1, 7)]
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


# ------------------------------------------------------------- fixed base

def test_an_arm_is_fixed_to_the_world_at_its_root():
    robot = urdf(*ARM)
    assert gz_description.fix_base(robot) == ["base_link"]
    joint = robot.find(f"joint[@name='{gz_description.WORLD_JOINT}']")
    assert joint.get("type") == "fixed"
    assert (joint.find("parent").get("link"), joint.find("child").get("link"))         == ("world", "base_link")
    assert gz_description.roots(robot) == ["world"]


def test_a_world_link_below_the_root_is_renamed_and_the_root_still_fixed():
    keep = "<gazebo reference='world'><material>Gazebo/Red</material></gazebo>"
    robot = urdf(("j", "revolute", "base", "arm"), ("f", "fixed", "arm", "world"),
                 extra=keep)
    assert gz_description.fix_base(robot) == ["base"]
    worlds = robot.findall("link[@name='world']")
    assert len(worlds) == 1
    assert robot.find("joint[@name='f']/child").get("link") == "world_link"
    assert robot.find("gazebo").get("reference") == "world_link"
    anchor = robot.find(f"joint[@name='{gz_description.WORLD_JOINT}']")
    assert (anchor.find("parent").get("link"), anchor.find("child").get("link")) \
        == ("world", "base")
    assert gz_description.roots(robot) == ["world"]


def test_other_roots_are_fixed_to_an_existing_world_root():
    robot = urdf(("anchor", "fixed", "world", "base"), ("j", "revolute", "base", "arm"),
                 ("k", "revolute", "stand", "pole"))
    assert gz_description.fix_base(robot) == ["stand"]
    assert len(robot.findall("link[@name='world']")) == 1
    anchor = robot.find(f"joint[@name='{gz_description.WORLD_JOINT}']")
    assert (anchor.find("parent").get("link"), anchor.find("child").get("link")) \
        == ("world", "stand")
    assert gz_description.roots(robot) == ["world"]


def test_a_description_already_fixed_to_the_world_is_left_alone():
    robot = urdf(("anchor", "fixed", "world", "base"), ("j", "revolute", "base", "arm"))
    assert gz_description.fix_base(robot) == []
    assert len(robot.findall("link[@name='world']")) == 1


# ------------------------------------------------------------- controllers

def limited(robot: ET.Element, effort: str, velocity: str) -> ET.Element:
    for joint in robot.findall("joint"):
        if joint.get("type") != "fixed":
            ET.SubElement(joint, "limit", effort=effort, velocity=velocity, lower="-1", upper="1")
    return robot


def test_each_moving_joint_gets_a_velocity_commanded_controller():
    robot = urdf(*ARM)
    names, _ = gz_description.add_controllers(robot)
    assert names == [f"joint_{i}" for i in range(1, 7)]
    plugins = robot.findall("gazebo/plugin")
    assert [p.findtext("joint_name") for p in plugins] == names
    assert {p.get("filename") for p in plugins} == {gz_description.CONTROLLER[0]}
    assert {p.findtext("use_velocity_commands") for p in plugins} == {"true"}


def test_a_limit_with_no_effort_is_given_some_and_a_real_one_is_kept():
    # ABB's joints say effort="0": Gazebo then lets no controller move them.
    robot = limited(urdf(*ARM), effort="0", velocity="3.05")
    _, freed = gz_description.add_controllers(robot)
    assert freed == [f"joint_{i}" for i in range(1, 7)]
    limit = robot.find("joint[@name='joint_2']/limit")
    assert float(limit.get("effort")) == gz_description.EFFORT
    assert limit.get("velocity") == "3.05"

    real = limited(urdf(*ARM), effort="150", velocity="2")
    assert gz_description.add_controllers(real)[1] == []
    assert real.find("joint[@name='joint_2']/limit").get("effort") == "150"


def test_a_robot_with_no_moving_joint_gets_no_controller_block():
    robot = urdf(("t", "fixed", "base", "tool"))
    assert gz_description.add_controllers(robot) == ([], [])
    assert robot.find("gazebo") is None


def test_the_flags_are_reported_one_line_each(tmp_path):
    source, copy = tmp_path / "robot.urdf", tmp_path / "robot_gz.urdf"
    ET.ElementTree(limited(urdf(*ARM[:3]), effort="0", velocity="1")).write(source)
    done = subprocess.run([sys.executable, str(SCRIPT), str(source), str(copy),
                           "--fix-base", "--controllers"],
                          capture_output=True, text=True, check=True)
    assert done.stdout.splitlines()[0].startswith("camera ")
    assert done.stdout.splitlines()[1:] == [
        "mass base_link", "mass link_1", "mass link_2", "fixed base_link",
        "joint joint_1", "joint joint_2", "limit joint_1", "limit joint_2"]


def test_an_unknown_flag_is_refused(tmp_path):
    source, copy = tmp_path / "robot.urdf", tmp_path / "robot_gz.urdf"
    ET.ElementTree(urdf(*ARM)).write(source)
    ok = subprocess.run([sys.executable, str(SCRIPT), str(source), str(copy), "--fix-base"],
                        capture_output=True, text=True)
    assert ok.returncode == 0
    copy.unlink()
    done = subprocess.run([sys.executable, str(SCRIPT), str(source), str(copy), "--fixbase"],
                          capture_output=True, text=True)
    assert done.returncode == 2
    assert "usage" in done.stderr
    assert not copy.exists()


# ------------------------------------------------------------- the relay

def test_the_bridge_carries_each_numbered_topic_to_its_joint():
    import json
    config = json.loads(gz_joint_relay.bridge_config("irb4600", ["joint_1", "joint 2"]))
    assert [(c["ros_topic_name"], c["gz_topic_name"]) for c in config] == [
        ("/kinema_gz/cmd_pos_0", "/model/irb4600/joint/joint_1/0/cmd_pos"),
        ("/kinema_gz/cmd_pos_1", "/model/irb4600/joint/joint 2/0/cmd_pos"),
    ]
    assert {c["direction"] for c in config} == {"ROS_TO_GZ"}
    assert {(c["ros_type_name"], c["gz_type_name"]) for c in config}         == {("std_msgs/msg/Float64", "gz.msgs.Double")}


def test_only_a_position_that_changed_is_sent_again():
    last = {}
    assert gz_joint_relay.changed(last, ["a", "b"], [0.0, 1.0]) == {"a": 0.0, "b": 1.0}
    assert gz_joint_relay.changed(last, ["a", "b"], [0.0, 1.0]) == {}
    assert gz_joint_relay.changed(last, ["a", "b"], [0.5, 1.0]) == {"a": 0.5}


def test_a_joint_whose_bridge_is_not_listening_yet_is_sent_once_it_is():
    last, listening = {}, set()
    ready = listening.__contains__
    assert gz_joint_relay.changed(last, ["a"], [0.7], ready) == {}
    assert last == {}
    listening.add("a")
    # The same position, unmoved, now goes out: it was never recorded as sent.
    assert gz_joint_relay.changed(last, ["a"], [0.7], ready) == {"a": 0.7}
    assert gz_joint_relay.changed(last, ["a"], [0.7], ready) == {}


def test_a_joint_whose_bridge_drops_and_returns_is_sent_again():
    last, listening = {}, {"a"}
    ready = listening.__contains__
    assert gz_joint_relay.changed(last, ["a"], [0.7], ready) == {"a": 0.7}
    listening.discard("a")
    assert gz_joint_relay.changed(last, ["a"], [0.7], ready) == {}
    listening.add("a")
    assert gz_joint_relay.changed(last, ["a"], [0.7], ready) == {"a": 0.7}


# ------------------------------------------------------------- camera

def _forward(q):
    """The camera's +X axis, where Gazebo's camera looks, rotated by ``q``."""
    x, y, z, w = q
    return [1 - 2 * (y * y + z * z), 2 * (x * y + w * z), 2 * (x * z - w * y)]


def tall(height: float) -> ET.Element:
    robot = urdf(("j", "revolute", "base", "top"))
    ET.SubElement(robot.find("joint"), "origin", xyz=f"0 0 {height}", rpy="0 0 0")
    return robot


def test_link_origins_follow_the_joint_origins_at_zero():
    robot = urdf(("a", "revolute", "base", "l1"), ("b", "revolute", "l1", "l2"))
    joints = robot.findall("joint")
    ET.SubElement(joints[0], "origin", xyz="0 0 1", rpy="0 1.5707963 0")
    ET.SubElement(joints[1], "origin", xyz="0 0 1", rpy="0 0 0")
    origins = gz_description.link_origins(robot)
    assert origins["base"] == (0.0, 0.0, 0.0)
    assert origins["l1"] == (0.0, 0.0, 1.0)
    # l1 is pitched 90 degrees, so its +Z is the world's +X.
    assert [round(v, 6) for v in origins["l2"]] == [1.0, 0.0, 1.0]


def test_the_camera_looks_at_the_robot_from_the_front_right_and_above():
    eye, q = gz_description.camera(tall(2.0))
    assert eye[0] > 0 and eye[1] < 0 and eye[2] > 1.0
    centre_z = (0.0 + 2.0 + gz_description.CAMERA_MARGIN) / 2
    towards = [0 - eye[0], 0 - eye[1], centre_z - eye[2]]
    length = sum(v * v for v in towards) ** 0.5
    forward = _forward(q)
    assert sum(a * b / length for a, b in zip(forward, towards)) > 0.9999


def test_a_bigger_robot_is_seen_from_further_away():
    near, _ = gz_description.camera(tall(0.3))
    far, _ = gz_description.camera(tall(2.5))
    assert sum(v * v for v in far) > sum(v * v for v in near)


def test_the_camera_pose_is_reported_first(tmp_path):
    source, copy = tmp_path / "robot.urdf", tmp_path / "robot_gz.urdf"
    ET.ElementTree(tall(1.0)).write(source)
    done = subprocess.run([sys.executable, str(SCRIPT), str(source), str(copy)],
                          capture_output=True, text=True, check=True)
    first = done.stdout.splitlines()[0].split()
    eye, quaternion = gz_description.camera(tall(1.0))
    assert first[0] == "camera"
    assert [float(v) for v in first[1:]] == eye + quaternion
