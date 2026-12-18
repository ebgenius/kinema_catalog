# docker/ — the viewer container

Plumbing behind `./kinema_catalog.sh`. You normally don't run anything in here
directly; the launcher builds and drives it for you.

| File | Purpose |
| --- | --- |
| `Dockerfile` | Thin layer on `osrf/ros:<distro>-desktop-full` adding xacro, robot/joint state publishers, RViz and `ros_gz`, and MuJoCo (pinned, in a venv of its own at `/opt/mujoco`) for MJCF entries. |
| `entrypoint.sh` | Container-side orchestrator: builds the package index, flattens the description, launches RViz or Gazebo. |
| `catalog_rows.py` | Reads `../catalog.json` and prints one tab-separated line per entry, so neither shell script parses JSON. Standard library only; on the host it needs `python3`. |
| `mjcf_check.py` | Run by `--check` on an MJCF entry instead of flattening it, and by naming one: the model loaded by MuJoCo itself, the authority on what it reads (includes, attached models, default classes, every mesh and texture decoded), with a body in its world. Runs under `/opt/mujoco/bin/python3`; an image without MuJoCo fails the entry and says to rebuild: `--build`, or `--no-cache` when a build failed to install it (humble/iron, on Python 3.10, never have it). |
| `label_check.py` | Run by `--check` on every entry that flattens; an entry whose submodule isn't cloned is skipped. It warns when an entry's kind and category don't match its structure. |
| `gz_description.py` | Writes the copy of the description that Gazebo spawns: default masses, a fixed base for arms, joint controllers. See *What Gazebo gets* below. |
| `rviz_description.py` | Writes the copy of the description that RViz loads from Lyrical on: GLB meshes turned back upright. See *What RViz gets* below. |
| `gz_joint_relay.py` | Relays the Joint State Publisher's sliders to the joint controllers in Gazebo, and writes the `ros_gz_bridge` config for that. |
| `rviz/robot.rviz` | RViz layout (RobotModel + grid + TF). `__FIXED_FRAME__` is substituted per robot at launch. |

## How a description is made loadable without a colcon build

Descriptions refer to each other with `$(find some_pkg)` in xacro and
`package://some_pkg/meshes/x.dae` in URDF, both of which normally require a built
and sourced ROS workspace.

Instead, `entrypoint.sh` scans `/catalog/src` for every `package.xml` and builds a
**synthetic ament index** in `/tmp/kinema_index`: a symlink per package plus a
marker file in `resource_index/packages/`. Prepending that to `AMENT_PREFIX_PATH`
makes every description in the catalog resolvable instantly — no build step, no
wait. The same directory is added to `GZ_SIM_RESOURCE_PATH` so Gazebo resolves
`package://` mesh URIs too.

Consequence worth knowing: a description that depends on a package **not** in this
catalog fails at the xacro step. That is a missing dependency, not a bug in the
tooling, and the fix is to fork the repository that has it into the catalog: TurtleBot
4 needs `irobot_create_description`, which is why `create3_sim` is a submodule.

## What Gazebo gets

`-v gz` doesn't spawn from `robot_description`. It spawns from a copy that
`gz_description.py` writes for Gazebo alone. The description itself, and what Kinema
reads, stays as it is, and so does what RViz reads up to Kilted (from Lyrical on, RViz
gets a copy of its own: see *What RViz gets*). The copy differs in up to four ways, each only
where it's needed:

- **Mass.** When Gazebo turns a URDF into SDF, sdformat first merges each link on a
  fixed joint into its parent. A fixed joint that the description's `<gazebo>` tags
  keep (`preserveFixedJoint`, `disableFixedJointLumping`) is not merged, nor is a link
  fixed to a `world` root. sdformat then drops every merged body that has no mass,
  along with everything below it. RViz never asks about mass, so a description with
  no `<inertial>` looks fine there but arrives in Gazebo with links missing, or with
  none at all. ABB's IRB 4600 has no `<inertial>` anywhere and spawned as an empty
  model (#53). Each body that would arrive without mass gets 1 kg, with the inertia
  of a 0.25 m cube, on the link that heads it. That's enough to look at the robot and
  move it, not a model to simulate.
- **A fixed base, for arms.** An entry whose category is `arm` is fixed to the world
  at its root and spawned on the ground, so it stands where it is, not falls over.
  A description already rooted at `world` is left as it is. A link named `world`
  anywhere else is part of the robot, so it is renamed out of the way first.
- **Controllers.** Each moving joint gets Gazebo's JointPositionController, commanded
  by velocity, on Gazebo's default topic `/model/<id>/joint/<joint>/0/cmd_pos`.
  `gz_joint_relay.py` turns the Joint State Publisher's `/joint_states` into those
  commands through `ros_gz_bridge`, so the sliders move the robot in Gazebo as they
  do in RViz. Gazebo's own *Joint position controller* panel, in the plugin menu at
  the top right, publishes on the same topics.
- **Joint limits.** Gazebo holds a joint to its `<limit>`, so a controlled joint
  whose limit allows no effort or no speed gets some of each. ABB's joints say
  `effort="0"`, which would leave them hanging wherever gravity put them.

Gazebo's camera then moves to frame the robot from the front right and a little
above. Gazebo's own start view is 6 m back and 6 m up, where most robots are a speck.
`gz_description.py` works out the distance from the size of the robot's links at
their zero pose. The framing is close, so a robot spread wide can run past the edges;
the mouse wheel fixes that.

An arm starts with physics running, because it is fixed to the world and its joints
are held, so the sliders work at once. Anything else starts paused at 0.6 m, because
nothing fixes it to the world. Press Play and it drops, with its joints held where
the sliders put them. The launcher prints what it changed.

**Fortress** (`-d humble`, `-d iron`) names its plugins and tools differently. There
the copy gets mass and a fixed base, but no controllers, so:

- the sliders move only RViz's model, not Gazebo's;
- every robot starts paused, arms included, because nothing would hold an arm's joints;
- the camera keeps Gazebo's own start view.

`--check` runs the same copy through `gz sdf -p`, or `ign sdf -p` on Fortress. It
warns about any entry whose SDF still loses links, and ends with a list of the
entries that needed a default mass, which are the descriptions worth giving real
inertials.

## What RViz gets

On Humble to Kilted, RViz loads the description as it is. From Lyrical on, RViz's
mesh loader assumes every `.glb`, `.gltf` and `.vrm` is glTF's Y-up and turns it 90°
about X ([ros2/rviz#1482](https://github.com/ros2/rviz/pull/1482)). The catalog's
GLBs are Z-up, like the STLs they replace (`tools/meshkit/README.md`, *Axes*), so
there they would show lying on their side. `rviz_description.py` writes a copy for
RViz in which each such mesh is turned back. Its `<origin>` rotation is composed
with the inverse turn, and a non-uniform `scale` swaps its y and z, because RViz turns
the mesh before scaling and placing it. When it turns any, the launcher prints how many. `--check` writes the copy for each
entry that flattens, and warns about any it cannot write.
Gazebo, Kinema and `--export` get the description unchanged.

## ROS 2 / Gazebo pairings

The launcher defaults to the newest LTS. Older distros are one flag away
(`-d humble`), which matters for robots whose descriptions haven't been updated.

| ROS 2 distro | Gazebo | Notes |
| --- | --- | --- |
| `lyrical` | Jetty | LTS, May 2026, Ubuntu 26.04 — **default** |
| `rolling` | Jetty | development branch |
| `kilted` | Ionic | 2025 |
| `jazzy` | Harmonic | LTS, 2024 |
| `humble` | Fortress | LTS, 2022 — best for older descriptions |
| `iron` | Fortress | EOL |

Each distro gets its own image tag (`kinema-catalog:humble`, …), so switching
distros never rebuilds the one you were using.

## Adding a robot

The catalog is described in [`catalog/`](../catalog/), one YAML file per family. Add
an entry to the family's file (or start a new `catalog/<family>.yaml`), then rebuild
`catalog.json` and check the catalog:

```sh
uv run --project tools/meshkit meshkit index           # writes catalog.json, then reports any problem
uv run --project tools/meshkit meshkit index --check   # writes nothing; fails if catalog.json is stale
```

See [`catalog/README.md`](../catalog/README.md) for the fields. Then check that it
resolves:

```sh
./kinema_catalog.sh <id> --viewer none --export
```
