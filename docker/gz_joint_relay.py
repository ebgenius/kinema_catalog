#!/usr/bin/env python3
"""Make the Joint State Publisher's sliders move the robot in Gazebo.

    gz_joint_relay.py bridge <model> <joint>...   # ros_gz_bridge config, on stdout
    gz_joint_relay.py run <joint>...              # the relay node

The sliders publish ``/joint_states``, which RViz follows through
robot_state_publisher. Gazebo never reads it. ``gz_description.py
--controllers`` gives each moving joint a position controller listening on
``/model/<model>/joint/<joint>/0/cmd_pos``. This connects the two:

- ``run`` subscribes to ``/joint_states`` and republishes each controlled
  joint's position as a ``std_msgs/Float64`` on ``/kinema_gz/cmd_pos_<n>``,
  where ``<n>`` is the joint's place in the list. It is numbered rather than
  named, because a joint name need not be a valid ROS topic token.
- ``bridge`` prints the ros_gz_bridge config that carries each of those to its
  joint's Gazebo topic, one way, ROS to Gazebo.

Only a position that changes is sent again, so Gazebo's own *Joint position
controller* panel, which publishes on the same Gazebo topics, isn't overridden
while the sliders are left alone.
"""

from __future__ import annotations

import json
import sys

ROS_TOPIC = "/kinema_gz/cmd_pos_{}"
GZ_TOPIC = "/model/{}/joint/{}/0/cmd_pos"


def bridge_config(model: str, joints: list[str]) -> str:
    """The ros_gz_bridge YAML: a list of mappings, which JSON is a subset of."""
    return json.dumps([
        {
            "ros_topic_name": ROS_TOPIC.format(number),
            "gz_topic_name": GZ_TOPIC.format(model, joint),
            "ros_type_name": "std_msgs/msg/Float64",
            "gz_type_name": "gz.msgs.Double",
            "direction": "ROS_TO_GZ",
        }
        for number, joint in enumerate(joints)
    ], indent=1)


def changed(last: dict[str, float], names, positions, ready=lambda name: True) -> dict[str, float]:
    """The positions in a JointState that differ from ``last``, which it updates.

    A joint that isn't ``ready`` -- its bridge not listening, yet or any
    more -- is not returned, and what was sent for it is forgotten, so its
    position goes out once the bridge is (back) there even if the sliders
    have not moved since."""
    out = {}
    for name, position in zip(names, positions):
        if not ready(name):
            last.pop(name, None)
            continue
        if last.get(name) != position:
            last[name] = position
            out[name] = position
    return out


def run(joints: list[str]) -> int:
    import rclpy
    from rclpy.node import Node
    from sensor_msgs.msg import JointState
    from std_msgs.msg import Float64

    rclpy.init()
    node = Node("kinema_gz_joint_relay")
    publishers = {joint: node.create_publisher(Float64, ROS_TOPIC.format(number), 10)
                  for number, joint in enumerate(joints)}
    last: dict[str, float] = {}

    def ready(name: str) -> bool:
        """Controlled, and the bridge has subscribed to its topic."""
        return name in publishers and publishers[name].get_subscription_count() > 0

    def relay(message: JointState) -> None:
        for name, position in changed(last, message.name, message.position, ready).items():
            publishers[name].publish(Float64(data=float(position)))

    node.create_subscription(JointState, "/joint_states", relay, 10)
    from rclpy.executors import ExternalShutdownException

    # Stopped with the viewer: an interrupt, or a shutdown from outside. Any
    # other failure is raised, into /tmp/gz_relay.log, not swallowed.
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    return 0


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[1] == "bridge":
        print(bridge_config(argv[2], argv[3:]))
        return 0
    if len(argv) >= 2 and argv[1] == "run":
        return run(argv[2:])
    print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
