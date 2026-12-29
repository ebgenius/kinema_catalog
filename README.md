# kinema_catalog

Companion catalog to [kinema](https://github.com/ebgenius/kinema), the Blender add-on for
real robotic animations in Blender.

This repo collects **forks of popular public ROS 2 robot description packages** (URDF/Xacro,
meshes, configs), and of MuJoCo models (MJCF) for Kinema, as submodules, so they can be
worked on with three goals:

1. **Improve the descriptions** — fix joint limits, inertias, collision geometry, naming.
2. **Modernise the meshes** — migrate away from `.dae` (COLLADA) toward better long-term
   formats, with cleaner materials and sane scale/orientation.
3. **Guarantee kinema compatibility** — every description here should import into Blender
   through kinema and animate correctly.

Each entry under `src/` is a fork owned by [@ebgenius](https://github.com/ebgenius), tracked
as a git submodule pinned to a commit, so upstream history stays intact and changes can be
proposed back upstream.

## Setup

Install these in order. You only need the first steps to view robots; converting
meshes to GLB needs all of them. Nothing here needs a local ROS install.

| Step | What it's for | Check, and where to run it |
| --- | --- | --- |
| 1. **WSL 2** with an Ubuntu distro (Windows only): `wsl --install -d Ubuntu` | runs the launcher; WSLg gives RViz and Gazebo a display | `wsl -l -v` in PowerShell shows the distro at version 2 |
| 2. **Docker**: on Windows, [Docker Desktop](https://docs.docker.com/desktop/) with *Settings → Resources → WSL integration* turned on for that distro; on Linux, Docker Engine and an X11 display (XWayland counts: `DISPLAY` must be set) | every viewer, and `--check` | `docker run --rm hello-world` in WSL (Windows) or a terminal (Linux) |
| 3. **[uv](https://docs.astral.sh/uv/getting-started/installation/)** | runs [meshkit](tools/meshkit/README.md), which converts meshes and builds the index | `uv --version` |
| 4. **[Blender](https://www.blender.org/download/) 5.2 or newer** | `meshkit convert` runs it headless; `meshkit edit` opens it for you to colour a GLB. `verify` doesn't need it | `uv run --project tools/meshkit meshkit doctor` prints `ready` |

You also need git to clone this repository. Inside WSL, or on Linux, the launcher
also uses `python3` to read the catalog and git to clone each fork the first time
you pick one of its robots. A standard Ubuntu ships both, but a minimal install may
not: check with `python3 --version` and `git --version` where the launcher runs, and
install them with `sudo apt install python3 git` if missing.

**Which shell runs what, on Windows:**

- **The launcher** runs from **PowerShell** as `.\kinema_catalog.ps1`, which forwards into
  WSL, or from inside WSL as `./kinema_catalog.sh`. Either way, Docker runs in WSL.
- **meshkit** runs in **PowerShell**, not in WSL, because it drives the Blender installed on
  Windows. uv and Blender therefore belong on the Windows side.

Once you have them:

- **Steps 1 and 2** let you view any robot: see [*Quick look*](#quick-look-at-any-robot) below.
- **Steps 3 and 4** add converting a fork's visual meshes to GLB. Run
  `uv run --project tools/meshkit meshkit convert --fork <fork>`; see
  [`tools/meshkit/README.md`](tools/meshkit/README.md). The fork has to be checked
  out first: a plain clone leaves `src/<fork>` empty, and meshkit then reports it
  as an unknown fork. Viewing one of its robots clones it, or run
  `git submodule update --init -- src/<fork>`. Without a GitHub SSH key, use the
  HTTPS form in [Working with the submodules](#working-with-the-submodules).
  A GLB only shows once the description points at it. Run
  `uv run --project tools/meshkit meshkit wire --fork <fork>` after convert to change
  the visual references, then commit that in the fork. See [*wire*](tools/meshkit/README.md#wire).

## Quick look at any robot

`kinema_catalog` lists every robot in the catalog and opens the one you pick in
RViz or Gazebo, inside a throwaway Docker container. It clones the submodule it
needs on demand, so after steps 1 and 2 of [Setup](#setup) a fresh checkout needs
nothing else.

```sh
./kinema_catalog.sh                  # interactive picker
./kinema_catalog.sh --list           # every robot, grouped by family
./kinema_catalog.sh ur5e             # UR5e in RViz
./kinema_catalog.sh go2 -v gz        # Unitree Go2 in Gazebo
./kinema_catalog.sh fr3 -d humble    # fall back to an older ROS 2 distro
./kinema_catalog.sh spot --export    # also write out/spot.urdf (flattened)
./kinema_catalog.sh --check          # flatten every robot, report what breaks
```

An MJCF entry (a MuJoCo model, `format: mjcf`) is for Kinema: RViz and Gazebo read URDF,
so `--list` shows those apart, and naming one (`./kinema_catalog.sh ur5e_mjcf`) loads it
in MuJoCo and shows what MuJoCo says, rather than opening a viewer.

`--check` is the one to run after editing a description or swapping meshes: it
processes every entry in the catalog and tells you which ones stopped resolving.
An MJCF entry is held to loading in MuJoCo, the image's own copy (pinned in the
Dockerfile), with a body in its world. An image built before MuJoCo was added fails
them, and says to rebuild it with `--build` (`--no-cache` if a build already failed to
install it). MuJoCo needs Python 3.11, so `-d humble` and `-d iron` (3.10) can't check
an MJCF entry at all: use the default, or `kilted`, `jazzy` or `rolling`.
An entry that renders a robot with no links fails too, with the reason under its
FAIL line: a xacro that only defines macros produces exactly that, without an error
of its own. One with links but no visual at all is a warning, since RViz would show
nothing. For Gazebo it reports two things: entries that would still lose links there, which
need fixing, and entries that only show because the launcher gave a body a default
mass, which are worth giving real inertials.

In Gazebo the Joint State Publisher's sliders move the robot, as in RViz. An arm
stands fixed to the ground with physics running. Anything else opens paused at
0.6 m, holding its spawn pose while you look it over; press Play and it drops, with
its joints held where the sliders put them. On Fortress (`-d humble`, `-d iron`)
the sliders move only RViz's model, and every robot opens paused. See
[`docker/`](docker/README.md#what-gazebo-gets).

On Windows use the PowerShell wrapper, which forwards into WSL (where WSLg
supplies the display):

```powershell
.\kinema_catalog.ps1 ur5e
.\kinema_catalog.ps1 go2 -v gz
```

Defaults to **ROS 2 Lyrical Luth + Gazebo Jetty**; `-d kilted|jazzy|humble|rolling`
picks an older pairing when a description hasn't caught up. Details live in
[`docker/`](docker/); the list of robots is [`catalog.json`](catalog.json), built
from [`catalog/`](catalog/).

## Catalog

### Arms / manipulators

| Package | Upstream | Branch | Robots |
| --- | --- | --- | --- |
| `franka_description` | [frankarobotics/franka_description](https://github.com/frankarobotics/franka_description) | `main` | FR3, Panda; the Franka Hand and the Cobot Pump (under grippers and hands) |
| `Universal_Robots_ROS2_Description` | [UniversalRobots/…](https://github.com/UniversalRobots/Universal_Robots_ROS2_Description) | `rolling` | UR3/5/10 and e-Series, UR7e, UR12e, UR8LONG, UR15/18/20/30, UR10g/17g/18g |
| `xarm_ros2` | [xArm-Developer/xarm_ros2](https://github.com/xArm-Developer/xarm_ros2) | `humble` | UFACTORY xArm 5/6/7, Lite 6 |
| `open_manipulator` | [ROBOTIS-GIT/open_manipulator](https://github.com/ROBOTIS-GIT/open_manipulator) | `main` | OpenMANIPULATOR-X / -Y |
| `ros2_kortex` | [Kinovarobotics/ros2_kortex](https://github.com/Kinovarobotics/ros2_kortex) | `main` | Kinova Gen3 / Gen3 lite |
| `lbr_iiwa7_r800_description` | [lbr-stack/…](https://github.com/lbr-stack/lbr_iiwa7_r800_description) | `main` | KUKA LBR iiwa 7 R800 |
| `lbr_iiwa14_r820_description` | [lbr-stack/…](https://github.com/lbr-stack/lbr_iiwa14_r820_description) | `main` | KUKA LBR iiwa 14 R820 |
| `lbr_med7_r800_description` | [lbr-stack/…](https://github.com/lbr-stack/lbr_med7_r800_description) | `main` | KUKA LBR Med 7 R800 |
| `lbr_med14_r820_description` | [lbr-stack/…](https://github.com/lbr-stack/lbr_med14_r820_description) | `main` | KUKA LBR Med 14 R820 |
| `kuka_robot_descriptions` | [kuka-ros/…](https://github.com/kuka-ros/kuka_robot_descriptions) | `master` | KUKA KR AGILUS, CYBERTECH, FORTEC, IONTEC, QUANTEC; LBR iico, iisy |
| `doosan-robot2` | [DoosanRobotics/doosan-robot2](https://github.com/DoosanRobotics/doosan-robot2) | `jazzy` | Doosan A, E, H, M and P series; A0509, M1013, M1509 on a Clearpath Ridgeback, and M1013 on a Boxer, one arm or two |
| `fanuc_description` | [FANUC-CORPORATION/fanuc_description](https://github.com/FANUC-CORPORATION/fanuc_description) | `main` | FANUC CRX, CR, LR Mate, M-10/20/710/800/810, P-350, R-1000, R-2000 |
| `motoman_ros2_support_packages` | [Yaskawa-Global/…](https://github.com/Yaskawa-Global/motoman_ros2_support_packages) | `main` | Yaskawa Motoman AR, ES, GP, HC, MA, MH, MotoMINI, MPX, MS, SIA, UP; SDA10F and CSDA10F dual arms |
| `COMAU-ROS2-DRIVER` | [Comau/COMAU-ROS2-DRIVER](https://github.com/Comau/COMAU-ROS2-DRIVER) | `main` | Comau AURA, e.DO, NJ, Racer; a vacuum gripper and a rivet gun (under grippers and hands) |
| `MyCo-ROS2` | [Comau/MyCo-ROS2](https://github.com/Comau/MyCo-ROS2) | `main` | Comau MyCo 3 to 15 |
| `abb_ros2` | [PickNikRobotics/abb_ros2](https://github.com/PickNikRobotics/abb_ros2) | `rolling` | ABB IRB series |
| `interbotix_ros_manipulators` | [Interbotix/…](https://github.com/Interbotix/interbotix_ros_manipulators) | `main` | ViperX, WidowX, PincherX |
| `SO-ARM100` | [TheRobotStudio/SO-ARM100](https://github.com/TheRobotStudio/SO-ARM100) | `main` | SO-ARM100 / SO-101, follower and leader |

### Mobile bases

| Package | Upstream | Branch | Robots |
| --- | --- | --- | --- |
| `turtlebot3` | [ROBOTIS-GIT/turtlebot3](https://github.com/ROBOTIS-GIT/turtlebot3) | `main` | Burger, Waffle, Waffle Pi |
| `turtlebot4` | [turtlebot/turtlebot4](https://github.com/turtlebot/turtlebot4) | `jazzy` | TurtleBot 4 / 4 Lite |
| `create3_sim` | [iRobotEducation/create3_sim](https://github.com/iRobotEducation/create3_sim) | `jazzy` | iRobot Create 3 (TurtleBot 4's base) |
| `clearpath_common` | [clearpathrobotics/clearpath_common](https://github.com/clearpathrobotics/clearpath_common) | `jazzy` | Husky A200/A300, Jackal, Dingo-D/-O, Ridgeback, Warthog: bare platforms, through the wrappers in [`descriptions/clearpath/`](descriptions/clearpath/) |
| `linorobot2` | [linorobot/linorobot2](https://github.com/linorobot/linorobot2) | `jazzy` | 2WD, 4WD, Mecanum |

### Legged

| Package | Upstream | Branch | Robots |
| --- | --- | --- | --- |
| `unitree_ros` | [unitreerobotics/unitree_ros](https://github.com/unitreerobotics/unitree_ros) | `master` | Go1/Go2, Go2-W, A1, A2, AS2/AS2-W, B1/B2, Z1; the G1 (29-DoF and 23-DoF), G1+, G1-D, H1, H1-2, H2, H2 Plus, H2-D, H2-X, R1, R1 Air and R1-D humanoids, and the H2-A and R1 upper bodies and arm; the Z1's gripper, the Dex1-1 gripper and Dex hands (under grippers and hands) |
| `anymal_b_simple_description` | [ANYbotics/…](https://github.com/ANYbotics/anymal_b_simple_description) | `master` | ANYmal B |
| `anymal_c_simple_description` | [ANYbotics/…](https://github.com/ANYbotics/anymal_c_simple_description) | `master` | ANYmal C |
| `anymal_d_simple_description` | [ANYbotics/…](https://github.com/ANYbotics/anymal_d_simple_description) | `master` | ANYmal D |
| `spot_description` | [rai-opensource/spot_description](https://github.com/rai-opensource/spot_description) | `main` | Boston Dynamics Spot |

### Humanoids from fiveages

fiveages gathers many makers' robots in one repository, its meshes repainted in Blender.
Most need its second one too, for the sensors, wheels and grippers they share; the
launcher clones both. The robots that take a gripper are listed without one where the
description allows it.

| Package | Upstream | Branch | Robots |
| --- | --- | --- | --- |
| `robot_descriptions` | [fiveages-sim/robot_descriptions](https://github.com/fiveages-sim/robot_descriptions) | `main` | AgiBot A2 and G1, Ai2 Robotics Bot2, Airbot MMK2, Astribot S1, Booster T1, DexForce W1 and W1 Pro, Dobot Atom, EngineAI PM01 and SA01, Galaxea R1 and R1 Pro, RealMan AIDAL and RS-01, RobotEra XBot, X Square Quanta X1, Zerith H1; AgiBot's OmniPicker (under grippers and hands) |
| `robot-descriptions-common` | [fiveages-sim/robot-descriptions-common](https://github.com/fiveages-sim/robot-descriptions-common) | `main` | ChangingTek AG2F90 and AG2F120S, Inspire EG2-4C2 (under grippers and hands) |

### Grippers and hands

They mount on an arm's flange: `kind: end_effector` or `hand` in the catalog. The
Franka Hand and Cobot Pump come from `franka_description`, Unitree's Z1 and Dex1-1
grippers and Dex hands from `unitree_ros`, Comau's vacuum gripper and rivet gun from
`COMAU-ROS2-DRIVER`, and AgiBot's, ChangingTek's and Inspire's grippers from fiveages,
above.

| Package | Upstream | Branch | Models |
| --- | --- | --- | --- |
| `robotiq-ros` | [robotiq/robotiq-ros](https://github.com/robotiq/robotiq-ros) | `main` | Robotiq 2F-85, 2F-140, Hand-E, Hand-E C10 |
| `schunk_description` | [SCHUNK-SE-Co-KG/…](https://github.com/SCHUNK-SE-Co-KG/schunk_description) | `ros1` | SCHUNK EGP, EGU 50, PZN-plus, PZV 64; the fingers are fixed and don't open |
| `schunk_svh_ros_driver` | [SCHUNK-SE-Co-KG/…](https://github.com/SCHUNK-SE-Co-KG/schunk_svh_ros_driver) | `ros2` | SCHUNK SVH five-finger hand |

### MuJoCo models (MJCF)

For Kinema. Kinema reads an MJCF file through **Import URDF File…**. Importing one from
the Catalog Folder comes with the release after v0.6.0
([ebgenius/kinema#173](https://github.com/ebgenius/kinema/issues/173)); an older Kinema
leaves an `mjcf` entry out of its list. Where a robot has a ROS description too, the
catalog keeps both, and the entry's `format` tells them apart. Each Menagerie model carries its own
licence, in its folder.

**Cassie** loads in MuJoCo, but Kinema currently cannot import it. Both Achilles
rods use ball joints. Kinema's MJCF reader supports hinge and slide joints and
free bases. To try the Catalog Folder with a six-axis arm, choose `ur5e_mjcf`.

| Package | Upstream | Branch | Robots |
| --- | --- | --- | --- |
| `mujoco_menagerie` | [google-deepmind/mujoco_menagerie](https://github.com/google-deepmind/mujoco_menagerie) | `main` | UR5e (`ur5e_mjcf`); the humanoids Cassie, Apollo, Booster T1 (`booster_t1_mjcf`), Taku, Fourier N1, Berkeley Humanoid, TALOS, Adam Lite, OP3, RBY1-A and RBY1-M, ToddlerBot 2XC and 2XM |

## Layout

- `kinema_catalog.sh` / `.ps1` — the launcher described above.
- `catalog/` — one YAML file per family, edited by hand: every robot, where its
  description is, and its licence. See [`catalog/README.md`](catalog/README.md).
- `catalog.json` — built from `catalog/` by `meshkit index`, and what the launcher,
  meshkit and Kinema read. Described by `catalog.schema.json`.
- `src/` — one submodule per robot description fork.
- `descriptions/` — top-level files for descriptions a fork ships only as macros
  (the Clearpath platforms).
- `docker/` — viewer image and container orchestrator. See
  [`docker/README.md`](docker/README.md).
- `tools/meshkit/` — builds the index, and converts and checks meshes. See
  [`tools/meshkit/README.md`](tools/meshkit/README.md).
- `out/` — flattened URDFs written by `--export` (gitignored).

## Working with the submodules

The launcher clones a robot's submodule the first time you pick it, over anonymous
HTTPS: every fork is public, so no SSH key is needed, even inside WSL. After that it
never moves the checkout, which may hold work of your own. When the catalog's pin has
moved on, the launcher and `--check` warn and show what is checked out; run
`git submodule update -- src/<fork>` to catch up, with the HTTPS override below if
you have no SSH key. `.gitmodules`
keeps SSH URLs for pushing, so cloning by hand needs a GitHub SSH key, or the same
HTTPS override:

```sh
# leave out mujoco_menagerie (647 MB of history, a 2.1 GB checkout), which only its
# MJCF entries need: run this once, before the first checkout below. --check then
# skips those entries (not cloned), so their MuJoCo load goes unchecked here.
# To take it after all: git config --unset submodule.src/mujoco_menagerie.update
git config submodule.src/mujoco_menagerie.update none

# first checkout. Not --recursive: some forks have submodules of their own, no entry
# reads them, and one of fiveages' is private, which would stop the clone
git submodule update --init
# ...or, without an SSH key
git -c url."https://github.com/".insteadOf=git@github.com: submodule update --init

# catch a checkout up with the catalog's pin
git submodule update -- src/<fork>
# ...or, without an SSH key
git -c url."https://github.com/".insteadOf=git@github.com: submodule update -- src/<fork>

# move every pin to the tip of its fork's tracked branch
git submodule update --remote

# work on one fork
cd src/<package>
git checkout -b my-improvement
# ... edit, commit, push to the ebgenius fork ...
```

Each submodule records the fork's default branch in `.gitmodules`, so `--remote` follows the
right branch (several ROS repos use `ros2`, `humble`, or `main` rather than `master`).

### Keeping up with upstream

Every Monday the [Upstream report](.github/workflows/upstream.yml) workflow runs
`meshkit upstream` and rewrites one issue, labelled `upstream-report`. For each fork, the
issue says how far its pin is behind the upstream branch it tracks, which description, mesh
and config files changed (naming up to 25 per kind and counting the rest), and what to do.
It also lists repositories that are new in the lists the catalog draws its candidates from.
To bring a fork level:

```sh
gh repo sync ebgenius/<fork> --branch <branch>   # only for a fork with no commits of its own
git submodule update --remote src/<fork>          # on a branch, then a pull request
# ...or, without an SSH key
git -c url."https://github.com/".insteadOf=git@github.com: submodule update --remote src/<fork>
./kinema_catalog.sh --check
```

The workflow only reports. It never syncs a fork or moves a pin.

Upstream licenses apply to each fork; see the `LICENSE` file inside each package.
