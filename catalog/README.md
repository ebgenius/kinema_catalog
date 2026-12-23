# catalog/: the index, as written by hand

One YAML file per **family**: a maker's range, which is usually one fork (`franka`,
`universal_robots`, `unitree`). `meshkit index` builds `../catalog.json` from these
files, and that file is what everything reads: the launcher, meshkit, and Kinema. Edit
the YAML, never `catalog.json`.

```yaml
family: universal_robots          # must match the file name
maker: Universal Robots
entries:
  - id: ur5e                      # unique across the catalog; the launcher's argument
    name: Universal Robots UR5e
    category: arm                 # a robot's; see "What an entry is" below
    submodule: Universal_Robots_ROS2_Description   # directory under src/
    entry: src/Universal_Robots_ROS2_Description/urdf/ur.urdf.xacro
    args:                         # xacro arguments; quote anything YAML reads as a number
      ur_type: ur5e
      name: ur5e
    licence: BSD-3-Clause         # SPDX; LicenseRef-* for terms SPDX doesn't list
```

| Field | Required | Meaning |
| --- | --- | --- |
| `id` | yes | Lowercase letters, digits and `_`, starting with a letter. Unique across every family. |
| `name` | yes | Human-readable name. |
| `category` | a robot's | Which robot; on every `robot`, and on nothing else. See below. |
| `submodule` | yes | The fork under `src/` that holds the description. The launcher clones it on demand. |
| `entry` | yes | The file to open, relative to the repository root, ending in `.xacro`, `.urdf`, or `.xml` for an MJCF model; the format follows from the suffix. Usually inside the submodule; otherwise a wrapper kept in this repository under `descriptions/` (see the Clearpath platforms). |
| `licence` | yes | The description's licence, as an SPDX expression. |
| `licence_note` | no | What the licence restricts, where it restricts anything (the UR20's and UR30's meshes). |
| `args` | no | xacro arguments, passed as `name:=value`. Values are strings, without whitespace. Not on an MJCF entry. |
| `mesh_base` | no | For a URDF that names meshes by relative path: the directory they resolve against, relative to the repository root. Not on an MJCF entry: MuJoCo finds its files itself, under `<compiler meshdir>` or the like when the model gives one, else beside the file that names them. |
| `joint_limits` | no | A MoveIt joint limits file, `.yaml` or `.yml`, relative to the repository root and usually in the fork. Only where its accelerations are real: see "Joint limits" below. Not on an MJCF entry. |
| `kind` | no | How the entry is used; `robot` by default. See below. |
| `tags` | no | What `kind` and `category` leave out, from the list below. |
| `flange_link` | no | A robot's: the link a tool mounts on. See "Mount frames" below. |
| `mount_link` | no | An `end_effector`'s or a `hand`'s: the link that sits on a robot's flange. |
| `tcp_link` | no | An `end_effector`'s or a `hand`'s: its tool centre point, below `mount_link`. |

In `catalog.json` every entry is complete: `family`, `maker` and `format` are filled
in, and optional fields have their defaults (`kind: robot`, `tags: []`, `args: {}`,
`mesh_base: null`). `category` is there for a robot and absent for anything else.
[`../catalog.schema.json`](../catalog.schema.json) describes the file; it is schema
version 2.

### An MJCF entry

An entry whose file ends in `.xml` is a MuJoCo model, `format: mjcf`, for Kinema. It
takes no `args` or `mesh_base`: MuJoCo reads the model as it is. Where a robot has a ROS
description too, keep both entries, with the same `name` and an id ending in `_mjcf`
(`ur5e` and `ur5e_mjcf`): a reader tells them apart by `format`. Give the robot's file,
not Menagerie's `scene.xml`, which only adds a floor and lights around it. The licence is
the model's own: Menagerie keeps one `LICENSE` per model folder.

The launcher can't open one (RViz and Gazebo read URDF), and the `-glb` zip, a ROS
package, leaves it out. `--check` holds it to loading in MuJoCo instead. Adding `mjcf` did not
change `schema_version`: a reader that doesn't know a format leaves that entry out, so an
older Kinema keeps reading the rest of the catalog.

## What an entry is

**`kind`** says how it is used:

| `kind` | |
| --- | --- |
| `robot` | Stands on its own. The default. |
| `end_effector` | Mounts on a robot's flange: a gripper, a suction cup, a tool. |
| `hand` | Mounts on a flange, with fingers. |
| `base` | A platform an arm mounts on. |
| `scene` | Not a machine: a cell, a table, a fixture. |

**`category`** says which robot. A `robot` must have one, and nothing else may:

| `category` | |
| --- | --- |
| `arm` | One arm. |
| `dual_arm` | Two arms on one body, a humanoid's upper body included: `h2a`, `r1_a5`, `r1_a7`. |
| `mobile` | A wheeled or tracked base. |
| `mobile_manipulator` | A mobile base or a legged robot carrying an arm: `aliengo_z1`, `spot_arm`. |
| `quadruped` | Four legs. |
| `humanoid` | A humanoid, on legs or on wheels. |

**`tags`** carry the rest, from a fixed list, so a misspelt one fails the check
rather than going missing from a filter. To add one, add it to `TAGS` in
`tools/meshkit/src/meshkit/catalog.py` and here. The schema doesn't list them: a
reader takes any tag, so a new one needs no new schema version.

| Tag | |
| --- | --- |
| `wheeled` | Moves on wheels: every wheeled `mobile` base, and a wheeled quadruped (`b2w`) or humanoid. |
| `tracked` | Moves on tracks. |
| `biped` | Walks on two legs. |
| `drone` | Flies. |
| `gripper` | An end effector that grips. |
| `parallel` | A gripper whose fingers close in parallel. |
| `vacuum` | Holds by suction. |
| `dexterous` | A hand with independently moving fingers. |

### What Kinema's filter tags read

Kinema's catalog picker filters by its own tags. Each one maps to a field of
`catalog.json` here, so a reader filters on this file without a table of its
own. The mapping is the contract, not a promise of entries: nothing carries `drone` yet,
so that filter lists nothing.

| Kinema tag | In `catalog.json` |
| --- | --- |
| `arm` | `category: arm` |
| `dual_arm` | `category: dual_arm` |
| `end_effector` | `kind: end_effector` or `kind: hand` |
| `humanoid` | `category: humanoid` |
| `quadruped` | `category: quadruped` |
| `biped` | the `biped` tag |
| `mobile_manipulator` | `category: mobile_manipulator` |
| `wheeled` | the `wheeled` tag |
| `drone` | the `drone` tag |

### Mount frames

Arms and tools are separate entries: load an arm, then a tool, and attach one to the
other. An arm whose tool comes off is best listed bare, as the Franka arms are,
and the tool on its own (`franka_hand`); there is no entry per arm-and-tool pair. The
Aliengo's Z1 and Comau's RACER-3 RoboLab and rail COBOT are bare too: their tools are
`z1_gripper`, `robolab_vacuum_gripper` and `comau_rivet_gun`.

What lets Kinema put a gripper on an arm in one click (#27, kinema#114): each names a
link of the entry's own description, as rendered with its `args`.

| Field | On | The link |
| --- | --- | --- |
| `flange_link` | a `robot` | The face a tool mounts on: its origin on that face, its z axis out of the flange. That is `tool0`'s convention (REP-199), so `tool0` where the description has one. FANUC's own descriptions have none: their `fanuc_flange` is the same frame, while their `flange` points x out. |
| `mount_link` | an `end_effector` or `hand` | Its own root, the face that sits on the flange: `flange_link` and `mount_link` are made one frame, so its z axis points towards the tool's working end. Unitree's grippers and hands reach out along x or y, so their fork gives each a mount link as a new root. Robotiq's description roots the gripper in a `world` link; its `mount_link` is the gripper's base below that. |
| `tcp_link` | an `end_effector` or `hand` | Its tool centre point, a link below `mount_link`, z out of the tool. Only where the description has one. |

Where the description has no `tool0`, `flange_link` is whichever link meets the
convention: Franka's `<robot>_link8`, Doosan's `link_6`, xArm's `link_eef`, the iiwa's `lbr_link_ee`, Kinova's
`end_effector_link`, Comau's `ee_link` or `link_6`. A value goes in only once the
rendered description, at its zero pose, bears it out: the link's z axis lies along
the last wrist joint's axis and points away from the wrist, and the wrist's own mesh
stops at the link's xy plane (a central spigot aside).

Where the mesh and the maker's dimension drawing disagree on where the flange is, the
drawing wins, so a tool sits where it does on the real robot. FANUC's M-810s and
R-1000iA/80F keep their `fanuc_flange`, though the wrist mesh runs 15-17 mm past it: a tool
looks sunk in by that much. The NJ 220's mesh ends 3 mm short of its `tool0`. One exception:
Comau draws the NJ4 110 with a 53 mm ring on the wrist, which the mesh lacks; its `tool0`
is on the mesh's face, or a tool would float off the model.

A tool's mounting plane is the maker's own too. The Dex1-1's is the one Unitree puts on the
G1's wrist: a ring on its back reaches 4.9 mm past it, into the wrist there, and into a flat
flange elsewhere. The ChangingTek grippers come on their adapter plate, whose rim reaches
6.4 mm past the plane, round a 63 mm robot flange.

A gripper's TCP is the maker's own, less any coupling its figure counts in: Robotiq gives
174 mm for the 2F-85, which is 163 mm from the gripper's own back. Without a maker's figure
it is on the axis, where the modelled fingers end when closed. Two jaws move along its y axis, as in
Franka's and Robotiq's descriptions. SCHUNK's grippers take fingers made for the job, so
their TCP is right only for the fingers in the model. The EGP's model has no fingers, so its
TCP is at the end of the bare jaws. fiveages' grippers keep the `eef` fiveages gave them:
29 mm inside the closed fingertips on the AG2F120S, 13 mm on the OmniPicker.

Each is optional, and absent where the catalog doesn't say yet. They apply to arms,
grippers and hands only: a humanoid, or a quadruped or mobile base with no arm, takes none. Left out
so far, each with an issue of its own on #27 unless it says otherwise:

- an arm whose last link is its own gripper or handle, for good: the entry keeps it, and
  takes no tool, since the model has no bare face to put one on. The SO-100 and SO-101 (the
  wrist is the fixed jaw), the SO-101 leader (a handle and trigger), the OpenMANIPULATOR-X,
  the Interbotix arms, the Gen3 lite (its wrist runs 32.5 mm into the gripper) and Spot's arm;
- Unitree's R1 arm (`r1_7a`), with no issue: its last joint turns across the hand, not along it,
  and nothing says which face a tool goes on;
- an arm entry with two flanges, since `flange_link` names one, and the MJCF UR5e (below):
  all in #137;
- a multi-finger hand's TCP link, by choice: its centre point depends on the grasp, and it
  mounts without one.

`build` checks each one named against the rendered description, and refuses the family
if one names no link, or a TCP is not below its mounting link. An MJCF entry takes none
yet: they name URDF links.

### Joint limits

A URDF holds each joint's position, velocity and effort limits, but no acceleration limit;
MoveIt keeps those in a `joint_limits.yaml`. `joint_limits` names that file where the maker
publishes one with real accelerations. Set it by hand, after reading the file: many hold a
placeholder, which would pass for the maker's figure once loaded.

So far KUKA's KR, iiCO and iiSY arms have one. KUKA works its accelerations out from the
worst-case time each joint takes to reach full speed. Left out after reading:

| Fork | Why |
| --- | --- |
| `abb_ros2` | One file, for the IRB 1200: 5 for every joint, marked "should be updated to actual values" |
| `interbotix_ros_manipulators`, `open_manipulator`, `xarm_ros2` | 5 or 10 for every arm joint, or none |
| `clearpath_common` | 1, 5 or 10 for nearly every joint |
| `doosan-robot2` | The values look like velocity limits |
| `ros2_kortex` | 8.6 for most joints, with no source given |
| `Universal_Robots_ROS2_Description`, `MyCo-ROS2` | No accelerations |
| `franka_description`, the LBR iiwa and Med | No accelerations, and not MoveIt's layout |

## Rebuilding and checking

```sh
uv run --project tools/meshkit meshkit index           # rebuild catalog.json, then report problems
uv run --project tools/meshkit meshkit index --check   # fail if catalog.json is stale, or anything below
```

The check, which the tests also run, wants:

- `catalog.json` to match these files;
- an entry for every submodule in `.gitmodules`;
- every entry's submodule to be in `.gitmodules`, and its paths inside that
  submodule;
- every `entry`, `mesh_base` and `joint_limits` to exist. For a submodule that isn't cloned, only
  paths outside `src/` can be checked;
- every `kind`, `category` and tag to be in its list, a `category` on every robot,
  and none on anything else.

`./kinema_catalog.sh --check` then flattens every entry in a ROS container, and
compares each label with the flattened description's structure
([`../docker/label_check.py`](../docker/label_check.py)). A disagreement is a
warning, not a failure, because the rules have honest exceptions:

- an `end_effector` or `hand` has no `continuous` joints (a wheel's), no more than
  30 links, and one root;
- a `quadruped` has four legs;
- a `mobile` robot has wheels: a `continuous` joint, or one named for a wheel;
- an `arm` has a serial chain of at least four moving joints, not counting mimic
  joints.

Neither check can tell whether a label is the *right* one. That is checked by hand
in the pull request that adds the entry.
