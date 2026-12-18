#!/usr/bin/env bash
# Container-side orchestrator. Turns a catalog entry into a running RViz or Gazebo
# session. Driven entirely by env vars set by kinema_catalog.sh on the host:
#
#   KINEMA_ROBOT   entry id from catalog.json
#   KINEMA_VIEWER  rviz | gz
#   KINEMA_EXPORT  1 to also write the flattened URDF to /catalog/out/<id>.urdf
#
# Any argument given is executed instead (used by --shell).
set -euo pipefail

CATALOG=/catalog
GEN_DIR=/tmp/kinema
INDEX=/tmp/kinema_index

bold() { printf '\033[1m%s\033[0m\n' "$*" >&2; }
info() { printf '\033[36m==>\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

# ROS's setup files reference unset variables, so -u has to come off around them.
set +u
# shellcheck disable=SC1090
source "/opt/ros/$ROS_DISTRO/setup.bash"
set -u

# ---------------------------------------------------------------------------
# Make every description package under src/ resolvable as a ROS package without
# building a workspace: a synthetic ament index of symlinks. This is what makes
# `$(find pkg)` in xacro and `package://pkg/...` mesh URIs work instantly.
# ---------------------------------------------------------------------------
build_index() {
  rm -rf "$INDEX"
  mkdir -p "$INDEX/share/ament_index/resource_index/packages"
  local pxml dir name count=0
  while IFS= read -r pxml; do
    dir=$(dirname "$pxml")
    name=$(sed -n 's:.*<name>[[:space:]]*\([^<[:space:]]*\)[[:space:]]*</name>.*:\1:p' "$pxml" | head -1)
    if [ -z "$name" ]; then continue; fi
    # first one wins, so a package is never shadowed by a nested copy
    if [ -e "$INDEX/share/$name" ]; then continue; fi
    ln -sfn "$dir" "$INDEX/share/$name"
    : > "$INDEX/share/ament_index/resource_index/packages/$name"
    count=$((count + 1))
  done < <(find "$CATALOG/src" -name package.xml -not -path '*/.git/*' 2>/dev/null | sort)
  info "indexed $count ROS packages from src/"
  export AMENT_PREFIX_PATH="$INDEX:${AMENT_PREFIX_PATH:-}"
  # Gazebo resolves package:// by searching these paths for a dir named <pkg>
  export GZ_SIM_RESOURCE_PATH="$INDEX/share:${GZ_SIM_RESOURCE_PATH:-}"
  export IGN_GAZEBO_RESOURCE_PATH="$INDEX/share:${IGN_GAZEBO_RESOURCE_PATH:-}"
}

# ---------------------------------------------------------------------------
# Catalog lookup
# ---------------------------------------------------------------------------
# catalog.json as tab-separated lines (docker/catalog_rows.py), read once.
# Collected rather than streamed, so a failure to read the catalog stops the
# run instead of looking like a catalog with nothing in it.
ROWS=""
# The image's MuJoCo, in a venv of its own (Dockerfile), for MJCF entries.
MUJOCO_PYTHON=/opt/mujoco/bin/python3
load_rows() {
  ROWS=$(python3 "$CATALOG/docker/catalog_rows.py" "$CATALOG/catalog.json") \
    || die "could not read catalog.json"
  [ -n "$ROWS" ] || die "catalog.json has no entries"
}

lookup() {
  local want="$1" id family sub type path args mesh label
  while IFS=$'\t' read -r id family sub type path args mesh label; do
    if [ "$id" = "$want" ]; then
      R_FAMILY=$family; R_SUB=$sub; R_TYPE=$type; R_PATH=$path
      R_ARGS=$args; R_MESH=$mesh; R_LABEL=$label
      return 0
    fi
  done <<< "$ROWS"
  return 1
}

# Root link = the one link that is never a child of a joint. Used as RViz's
# fixed frame, which differs per robot (base_link, base, trunk, world, ...).
# A robot with no links has none, and fails: xacro writes a <robot> that only
# defines macros without complaint, and a made-up frame would open RViz on
# nothing (#66). $2 names the entry point in the message.
root_link() {
  python3 - "$1" "$2" <<'PY'
import sys, xml.etree.ElementTree as ET
root = ET.parse(sys.argv[1]).getroot()
links = {l.get('name') for l in root.findall('link')}
if not links:
    sys.exit(f"error: {sys.argv[2]} produced a robot with no links")
children = {j.find('child').get('link') for j in root.findall('joint') if j.find('child') is not None}
free = sorted(links - children)
print(free[0] if free else sorted(links)[0])
PY
}

# Every step that can fail says so with `|| return 1`. check_all runs this as an
# `if` condition, and bash ignores `set -e` there and in everything it calls: a
# failing xacro used to fall through to the end, and the entry was reported ok.
generate_urdf() {
  mkdir -p "$GEN_DIR"
  local out="$GEN_DIR/robot.urdf"
  local src="$CATALOG/$R_PATH"
  [ -f "$src" ] || die "entry point not found: $R_PATH (is the submodule cloned?)"

  if [ "$R_TYPE" = xacro ]; then
    info "xacro $R_PATH ${R_ARGS/-/}"
    # shellcheck disable=SC2086
    rm -f "$out"   # never let an earlier entry's URDF stand in for this one
    if [ "$R_ARGS" = "-" ]; then
      xacro "$src" -o "$out" || return 1
    else
      xacro "$src" $R_ARGS -o "$out" || return 1
    fi
  else
    info "urdf $R_PATH"
    cp "$src" "$out" || return 1
  fi
  [ -s "$out" ] || { printf 'error: %s produced no URDF\n' "$R_PATH" >&2; return 1; }

  # Some URDFs (SO-ARM100) reference meshes by relative path; rewrite those to
  # absolute file:// URIs. The [^":] class deliberately skips package:// etc.
  if [ "$R_MESH" != "-" ]; then
    info "rewriting relative mesh paths against $R_MESH"
    # restricted to <mesh> lines so plugin filenames ("libfoo.so") are never touched
    sed -i "/<mesh/ s|filename=\"\\([^\":]*\\)\"|filename=\"file://$CATALOG/$R_MESH/\\1\"|g" "$out" \
      || return 1
  fi

  ROOT_LINK=$(root_link "$out" "$R_PATH") || return 1
  info "root link: $ROOT_LINK"

  if [ "${KINEMA_EXPORT:-0}" = "1" ]; then
    mkdir -p "$CATALOG/out"
    cp "$out" "$CATALOG/out/$KINEMA_ROBOT.urdf"
    info "exported out/$KINEMA_ROBOT.urdf"
  fi

  # Results go into globals rather than stdout on purpose: reading this through
  # $(generate_urdf) would run it in a subshell, and ROOT_LINK would not survive.
  GEN_URDF="$out"
}

# Flatten every catalog entry and report what breaks. One index build for
# the whole run, so this is cheap enough to use as a CI check on the catalog.
check_all() {
  local id family sub type path args mesh label pass=0 fail=0 first_ok="" said line turned looked
  local -a failed=() doubted=() massless=()
  # Gazebo's half of the viewer path, when this image has Gazebo: what the
  # launcher would spawn, converted to SDF the way Gazebo converts it (#53).
  # Fortress images have ign rather than gz, with the same `sdf -p`.
  local gz_ok=0
  GZ_CLI=""
  if command -v gz >/dev/null 2>&1; then GZ_CLI=gz
  elif command -v ign >/dev/null 2>&1; then GZ_CLI=ign; fi
  if [ -n "$GZ_CLI" ]; then gz_ok=1; fi
  while IFS=$'\t' read -r id family sub type path args mesh label; do
    [ -n "$id" ] || continue
    # Not cloned: empty, or initialised with nothing checked out but its .git.
    if [ -z "$(ls -A "$CATALOG/src/$sub" 2>/dev/null | grep -vx '\.git')" ]; then
      printf '  %-14s \033[2mSKIP  submodule not cloned\033[0m\n' "$id"
      continue
    fi
    R_FAMILY=$family; R_SUB=$sub; R_TYPE=$type; R_PATH=$path
    R_ARGS=$args; R_MESH=$mesh; R_LABEL=$label
    KINEMA_ROBOT=$id
    # An MJCF entry is for Kinema: no URDF, so no viewer path. It is held to
    # loading in MuJoCo instead (mjcf_check.py). An image without MuJoCo (built
    # before it was added) fails it: a stale image must not pass unchecked.
    if [ "$type" = mjcf ]; then
      local status=0
      said=$("$MUJOCO_PYTHON" "$CATALOG/docker/mjcf_check.py" "$CATALOG/$path" 2>&1) \
        || status=$?
      if [ "$status" = 0 ]; then
        printf '  %-14s \033[32mok\033[0m    %s \033[2m(MJCF: %s)\033[0m\n' "$id" "$R_LABEL" "$said"
        pass=$((pass + 1))
      elif [ "$status" = 3 ] || [ ! -x "$MUJOCO_PYTHON" ]; then
        printf '  %-14s \033[31mFAIL\033[0m  %s\n' "$id" "$R_LABEL"
        printf '  %-14s       %s\n' "" "error: no MuJoCo in this image: rebuild it with --build, or --no-cache if a build failed to install it (it needs Python 3.11, so not on humble/iron)"
        failed+=("$id")
        fail=$((fail + 1))
      else
        printf '  %-14s \033[31mFAIL\033[0m  %s\n' "$id" "$R_LABEL"
        while IFS= read -r line; do
          if [ -n "$line" ]; then printf '  %-14s       %s\n' "" "$line"; fi
        done <<< "$(grep '^error' <<< "$said" | head -n 5 || true)"
        failed+=("$id")
        fail=$((fail + 1))
      fi
      continue
    fi
    # Its errors are kept for the FAIL line; xacro's progress and info are not.
    if said=$( generate_urdf 2>&1 >/dev/null ); then
      printf '  %-14s \033[32mok\033[0m    %s\n' "$id" "$R_LABEL"
      pass=$((pass + 1))
      first_ok="${first_ok:-$id}"
      # Its label against its structure (#34): a warning, never a failure, as
      # the rules have honest exceptions. A check that can't run says so.
      said=$(python3 "$CATALOG/docker/label_check.py" "$CATALOG/catalog.json" "$id" \
               "$GEN_DIR/robot.urdf" 2>&1) || said="label not checked: $said"
      # Links and not one visual: RViz would show nothing. Honest for a frame
      # tree, so a warning. Exit 3 is that answer; anything else is the check
      # failing, which says so rather than passing for a visual found.
      looked=$(python3 -c 'import sys, xml.etree.ElementTree as ET
sys.exit(3 if ET.parse(sys.argv[1]).getroot().find("link/visual") is None else 0)' \
           "$GEN_DIR/robot.urdf" 2>&1) && looked=0 || looked="$?:$looked"
      case $looked in
        0) ;;
        3:*) said="${said:+$said$'\n'}RViz: no link has a visual, so nothing would show" ;;
        *) said="${said:+$said$'\n'}visuals not checked: $(tail -n 1 <<< "${looked#*:}")" ;;
      esac
      # The copy RViz would load, where RViz turns glTF meshes: one it cannot
      # write would stop the launch.
      if rviz_turns_gltf && ! turned=$(python3 "$CATALOG/docker/rviz_description.py" \
           "$GEN_DIR/robot.urdf" "$GEN_DIR/robot_rviz.urdf" 2>&1); then
        said="${said:+$said$'\n'}RViz's copy not written: $turned"
      fi
      if [ "$gz_ok" = 1 ]; then
        gz_check "$id"
        if [ -n "$GZ_SAID" ]; then said="${said:+$said$'\n'}$GZ_SAID"; fi
      fi
      if [ -n "$said" ]; then
        while IFS= read -r line; do
          printf '  %-14s \033[33mwarn\033[0m  %s\n' "" "$line"
        done <<< "$said"
        doubted+=("$id")
      fi
    else
      printf '  %-14s \033[31mFAIL\033[0m  %s\n' "$id" "$R_LABEL"
      # The cause, without a whole traceback: the launcher's own error lines,
      # else the first and last unindented lines anything else printed (no
      # traceback frames). xacro writes its diagnostic first ("XML parsing
      # error: ...") and a raised exception ends with its message.
      said=$(sed 's/\x1b\[[0-9;]*m//g' <<< "$said" \
             | grep -v -e '^==>' -e '^Traceback' -e '^[[:space:]]' -e '^$' || true)
      if grep -q '^error' <<< "$said"; then
        said=$(grep '^error' <<< "$said" | tail -n 3)
      else
        said=$( { head -n 1 <<< "$said"; tail -n 1 <<< "$said"; } | uniq)
      fi
      while IFS= read -r line; do
        if [ -n "$line" ]; then printf '  %-14s       %s\n' "" "$line"; fi
      done <<< "$said"
      failed+=("$id")
      fail=$((fail + 1))
    fi
  done <<< "$ROWS"

  # Flattening alone never touches a viewer, which is how #1 shipped. Run the
  # exact sequence main() uses — no subshell — so a value that fails to cross a
  # scope boundary fails here instead of at launch.
  local viewer_ok=1
  if [ -n "${first_ok:-}" ]; then
    lookup "$first_ok"
    KINEMA_ROBOT=$first_ok
    generate_urdf >/dev/null
    render_rviz_config >/dev/null
    if rviz_urdf "$GEN_URDF" >/dev/null; then
      printf '\n  viewer path ok (%s, fixed frame "%s")\n' "$first_ok" "$ROOT_LINK"
    else
      printf '\n  viewer path FAILED (%s): no copy of the description for RViz\n' "$first_ok"
      viewer_ok=0
    fi
  fi

  printf '\n%d ok, %d failed\n' "$pass" "$fail"
  if [ "$gz_ok" = 0 ]; then
    printf 'Gazebo path not checked: no gz or ign in this image\n'
  elif [ "${#massless[@]}" -gt 0 ]; then
    printf 'entries with a body without mass, so Gazebo gets a default (%d): %s\n' \
      "${#massless[@]}" "${massless[*]}"
  fi
  if [ "${#doubted[@]}" -gt 0 ]; then
    printf 'warnings, to look at: %s\n' "${doubted[*]}"
  fi
  if [ "$fail" -gt 0 ]; then
    printf 'failed: %s\n' "${failed[*]}"
    printf 'rerun one for the error:  ./kinema_catalog.sh %s --viewer none\n' "${failed[0]}"
    return 1
  fi
  [ "$viewer_ok" = 1 ] || return 1
  return 0
}

# The description Gazebo would get (gz_description.py), converted to SDF as Gazebo
# converts it. Sets GZ_SAID to a warning when that loses links, which RViz
# would never show, and adds the entry to massless[] when any of its bodies
# needed a default inertial. Not through $(...), so massless[] survives.
gz_check() {
  local id="$1" gz_urdf="$GEN_DIR/robot_gz.urdf" report err dropped
  # The flags view_gz would pass, so this checks what it would spawn.
  local -a flags=()
  if [ "$R_FAMILY" = arm ]; then flags+=(--fix-base); fi
  if [ "$GZ_CLI" = gz ]; then flags+=(--controllers); fi
  GZ_SAID=""
  if ! report=$(python3 "$CATALOG/docker/gz_description.py" "$GEN_DIR/robot.urdf" "$gz_urdf" \
                  "${flags[@]}" 2>&1); then
    GZ_SAID="gazebo: not checked: $report"; return
  fi
  if grep -q '^mass ' <<< "$report"; then massless+=("$id"); fi
  if ! err=$("$GZ_CLI" sdf -p "$gz_urdf" 2>&1 >"$GEN_DIR/robot.sdf"); then
    GZ_SAID="gazebo: does not convert to SDF: $(head -1 <<< "$err")"; return
  fi
  if ! grep -q '<link ' "$GEN_DIR/robot.sdf"; then
    GZ_SAID="gazebo: the model has no links"
  elif grep -q 'not modeled in sdf\|links ignored' <<< "$err"; then
    dropped=$(grep -o 'link\[[^]]*\] is not modeled' <<< "$err" | sed 's/link\[\(.*\)\] is not modeled/\1/' | tr '\n' ' ')
    GZ_SAID="gazebo: links dropped converting to SDF: ${dropped:-see $GZ_CLI sdf -p}"
  fi
}

PIDS=()
# Helpers that end on their own, so not waited on with PIDS, but stopped with them.
HELPERS=()
cleanup() {
  for p in "${PIDS[@]:-}" "${HELPERS[@]:-}"; do kill "$p" 2>/dev/null || true; done
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

start_state_publishers() {
  local urdf="$1"

  # robot_state_publisher no longer accepts a URDF path as a positional argument
  # (it aborts with "robot_description parameter must not be empty"), so the
  # description is handed over as a parameter. It goes through a params file
  # rather than -p because a single argv entry is capped at 128 KB and flattened
  # descriptions run past that.
  local params="$GEN_DIR/rsp_params.yaml"
  {
    printf '/**:\n  ros__parameters:\n    robot_description: |\n'
    sed 's/^/      /' "$urdf"
  } > "$params"

  ros2 run robot_state_publisher robot_state_publisher \
    --ros-args --params-file "$params" >/tmp/rsp.log 2>&1 &
  PIDS+=($!)
  ros2 run joint_state_publisher_gui joint_state_publisher_gui >/tmp/jsp.log 2>&1 &
  PIDS+=($!)
}

# Reads ROOT_LINK from the caller's scope — the exact coupling that broke in #1.
render_rviz_config() {
  local cfg=$GEN_DIR/robot.rviz
  sed "s|__FIXED_FRAME__|$ROOT_LINK|" "$CATALOG/docker/rviz/robot.rviz" > "$cfg"
  printf '%s' "$cfg"
}

# RViz from Lyrical on turns every .glb, .gltf and .vrm 90 degrees about X,
# taking it for glTF's Y-up (ros2/rviz#1482); the catalog's GLBs are Z-up.
# Humble to Kilted read them as they are.
rviz_turns_gltf() {
  case "$ROS_DISTRO" in humble|iron|jazzy|kilted) return 1 ;; esac
}

# The description RViz loads: where RViz turns glTF meshes, a copy with them
# turned back (rviz_description.py); elsewhere the description itself. Prints
# its path, and says on stderr how many meshes it turned.
rviz_urdf() {
  local urdf="$1" turned
  if ! rviz_turns_gltf; then printf '%s' "$urdf"; return 0; fi
  turned=$(python3 "$CATALOG/docker/rviz_description.py" "$urdf" "$GEN_DIR/robot_rviz.urdf") \
    || return 1
  [ "$turned" = 0 ] || info "$turned glTF meshes turned back for RViz on $ROS_DISTRO"
  printf '%s' "$GEN_DIR/robot_rviz.urdf"
}

view_rviz() {
  local urdf
  local cfg
  cfg=$(render_rviz_config)
  urdf=$(rviz_urdf "$1") || die "could not write RViz's copy of the description"
  start_state_publishers "$urdf"
  info "launching rviz2 — close the window to stop"
  rviz2 -d "$cfg"
}

# Point Gazebo's camera at the robot: from the front right, a little above, far
# enough to show it whole (gz_description.py works out where). Gazebo's own
# start is 6 m back on -X and 6 m up, where most robots are a speck. The GUI
# comes up after the server, so this waits for its camera service, up to 30 s,
# and gives up quietly: the view is a convenience. Fortress (ign) has no gz.
aim_camera() {
  local pose="$1" lift="$2" x y z qx qy qz qw i
  command -v gz >/dev/null 2>&1 || return 0
  read -r x y z qx qy qz qw <<< "$pose"
  [ -n "${qw:-}" ] || return 0
  z=$(python3 -c "print($z + $lift)")
  for i in $(seq 1 30); do
    if gz service -l 2>/dev/null | grep -q '^/gui/move_to/pose$'; then
      gz service -s /gui/move_to/pose --reqtype gz.msgs.GUICamera --reptype gz.msgs.Boolean \
        --timeout 3000 --req "pose: {position: {x: $x, y: $y, z: $z},
          orientation: {x: $qx, y: $qy, z: $qz, w: $qw}}" >/dev/null 2>&1
      return 0
    fi
    sleep 1
  done
}

view_gz() {
  local urdf="$1"
  command -v gz >/dev/null 2>&1 || command -v ign >/dev/null 2>&1 \
    || die "Gazebo is not available in this image (no ros-gz for $ROS_DISTRO). Try --viewer rviz, or a different --distro."

  # Fortress-era ros_gz ships ign_gazebo.launch.py, Harmonic+ ships gz_sim.launch.py
  local share launch
  share=$(ros2 pkg prefix ros_gz_sim 2>/dev/null)/share/ros_gz_sim/launch
  if [ -f "$share/gz_sim.launch.py" ]; then launch=gz_sim.launch.py
  elif [ -f "$share/ign_gazebo.launch.py" ]; then launch=ign_gazebo.launch.py
  else die "ros_gz_sim launch files not found"; fi

  # Gazebo gets its own copy of the description (gz_description.py); RViz and
  # robot_description keep it as written. In the copy:
  # - a body with no mass gets a default, since sdformat drops a massless body
  #   and everything below it: ABB's IRB 4600 arrived with no links (#53);
  # - an arm is fixed to the world, so it stands on the ground, not falls;
  # - each moving joint gets a position controller, which the sliders drive.
  # Fortress (ign) names its controller differently, so it gets none.
  local gz_urdf="$GEN_DIR/robot_gz.urdf" report fixed=0 z=0.6 gz_args="empty.sdf"
  local -a flags=()
  if [ "$R_FAMILY" = arm ]; then flags+=(--fix-base); fixed=1; z=0; fi
  if command -v gz >/dev/null 2>&1; then flags+=(--controllers); fi
  report=$(python3 "$CATALOG/docker/gz_description.py" "$urdf" "$gz_urdf" "${flags[@]}") \
    || die "could not prepare the description for Gazebo"
  local masses joints
  masses=$(sed -n 's/^mass //p' <<< "$report")
  joints=$(sed -n 's/^joint //p' <<< "$report")
  if [ -n "$masses" ]; then
    info "no mass on $(wc -l <<< "$masses") of its bodies; Gazebo gets 1 kg for each: $(tr '\n' ' ' <<< "$masses")"
  fi

  # An arm fixed to the world, its joints held by their controllers, stays put
  # with physics running, so it starts running and the sliders move it at once.
  # Anything else starts paused, holding its pose: nothing fixes it to the
  # world, or (Fortress) nothing holds its joints, so once physics runs it
  # drops from its spawn height, or folds where it stands.
  local running=0
  if [ "$fixed" = 1 ] && [ -n "$joints" ]; then gz_args="-r empty.sdf"; running=1; fi
  info "starting Gazebo ($launch)"
  ros2 launch ros_gz_sim "$launch" gz_args:="$gz_args" >/tmp/gz.log 2>&1 &
  PIDS+=($!)
  start_state_publishers "$urdf"

  info "waiting for Gazebo to come up"
  local i
  for i in $(seq 1 30); do
    sleep 1
    if ros2 topic list 2>/dev/null | grep -q '/robot_description'; then break; fi
  done

  info "spawning $KINEMA_ROBOT"
  ros2 run ros_gz_sim create -file "$gz_urdf" -name "$KINEMA_ROBOT" -z "$z" \
    || die "spawn failed: see /tmp/gz.log"
  aim_camera "$(sed -n 's/^camera //p' <<< "$report")" "$z" &
  HELPERS+=($!)

  if [ -n "$joints" ]; then
    # The sliders publish /joint_states; the relay turns each joint's position
    # into a command for its controller, which the bridge carries into Gazebo.
    local bridge="$GEN_DIR/gz_bridge.yaml"
    local -a joint_list
    mapfile -t joint_list <<< "$joints"
    python3 "$CATALOG/docker/gz_joint_relay.py" bridge "$KINEMA_ROBOT" "${joint_list[@]}" > "$bridge"
    ros2 run ros_gz_bridge parameter_bridge --ros-args -p config_file:="$bridge" \
      >/tmp/gz_bridge.log 2>&1 &
    PIDS+=($!)
    python3 "$CATALOG/docker/gz_joint_relay.py" run "${joint_list[@]}" >/tmp/gz_relay.log 2>&1 &
    PIDS+=($!)
  fi

  if [ "$running" = 1 ]; then
    info "spawned, fixed to the ground and running: the sliders move it. close the Gazebo window to stop"
  elif ! command -v gz >/dev/null 2>&1; then
    info "spawned, paused: on Fortress the sliders move RViz's model only, not Gazebo's. close the Gazebo window to stop"
  else
    info "spawned, paused: press Play to run physics${joints:+ and let the sliders move it}. close the Gazebo window to stop"
  fi
  wait -n "${PIDS[@]}" 2>/dev/null || true
}

# ---------------------------------------------------------------------------
main() {
  # --shell and friends: run whatever was asked, in a ROS-sourced environment
  if [ "$#" -gt 0 ]; then
    build_index
    exec "$@"
  fi

  [ -n "${KINEMA_ROBOT:-}" ] || die "KINEMA_ROBOT is not set"
  load_rows

  # catalog-wide check: flatten everything, report failures
  if [ "$KINEMA_ROBOT" = all ]; then
    bold "checking every catalog entry — ROS 2 $ROS_DISTRO"
    build_index
    check_all
    return $?
  fi

  lookup "$KINEMA_ROBOT" || die "unknown robot '$KINEMA_ROBOT' (see ./kinema_catalog.sh --list)"
  # An MJCF entry has no viewer: with --viewer none, it is checked, every
  # error MuJoCo gives shown, which is what a failed --check points to.
  if [ "$R_TYPE" = mjcf ]; then
    [ "${KINEMA_VIEWER:-rviz}" = none ] \
      || die "'$KINEMA_ROBOT' is an MJCF model, for Kinema: RViz and Gazebo read URDF"
    [ -x "$MUJOCO_PYTHON" ] || die "no MuJoCo in this image: rebuild it with --build, or --no-cache if a build failed to install it (it needs Python 3.11, so not on humble/iron)"
    bold "$R_LABEL  [MJCF]  loaded by MuJoCo"
    "$MUJOCO_PYTHON" "$CATALOG/docker/mjcf_check.py" "$CATALOG/$R_PATH"
    return $?
  fi

  bold "$R_LABEL  [$R_FAMILY]  ROS 2 $ROS_DISTRO"
  build_index
  # called directly, not through $(...), so ROOT_LINK survives into the viewers
  generate_urdf
  local urdf="$GEN_URDF"

  case "${KINEMA_VIEWER:-rviz}" in
    rviz) view_rviz "$urdf" ;;
    gz)   view_gz "$urdf" ;;
    none) info "URDF generated at $urdf" ;;
    *)    die "unknown viewer '${KINEMA_VIEWER}'" ;;
  esac
}

main "$@"
