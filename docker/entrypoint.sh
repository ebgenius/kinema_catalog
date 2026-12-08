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
root_link() {
  python3 - "$1" <<'PY'
import sys, xml.etree.ElementTree as ET
root = ET.parse(sys.argv[1]).getroot()
links = {l.get('name') for l in root.findall('link')}
children = {j.find('child').get('link') for j in root.findall('joint') if j.find('child') is not None}
free = sorted(links - children)
print(free[0] if free else (sorted(links)[0] if links else 'base_link'))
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

  ROOT_LINK=$(root_link "$out") || return 1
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
  local id family sub type path args mesh label pass=0 fail=0 first_ok="" said line
  local -a failed=() doubted=() massless=()
  # Gazebo's half of the viewer path, when this image has Gazebo: what the
  # launcher would spawn, converted to SDF the way Gazebo converts it (#53).
  local gz_ok=0
  if command -v gz >/dev/null 2>&1; then gz_ok=1; fi
  while IFS=$'\t' read -r id family sub type path args mesh label; do
    [ -n "$id" ] || continue
    if [ ! -e "$CATALOG/src/$sub/.git" ] && [ -z "$(ls -A "$CATALOG/src/$sub" 2>/dev/null)" ]; then
      printf '  %-14s \033[2mSKIP  submodule not cloned\033[0m\n' "$id"
      continue
    fi
    R_FAMILY=$family; R_SUB=$sub; R_TYPE=$type; R_PATH=$path
    R_ARGS=$args; R_MESH=$mesh; R_LABEL=$label
    KINEMA_ROBOT=$id
    if ( generate_urdf >/dev/null 2>&1 ); then
      printf '  %-14s \033[32mok\033[0m    %s\n' "$id" "$R_LABEL"
      pass=$((pass + 1))
      first_ok="${first_ok:-$id}"
      # Its label against its structure (#34): a warning, never a failure, as
      # the rules have honest exceptions. A check that can't run says so.
      said=$(python3 "$CATALOG/docker/label_check.py" "$CATALOG/catalog.json" "$id" \
               "$GEN_DIR/robot.urdf" 2>&1) || said="label not checked: $said"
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
      failed+=("$id")
      fail=$((fail + 1))
    fi
  done <<< "$ROWS"

  # Flattening alone never touches a viewer, which is how #1 shipped. Run the
  # exact sequence main() uses — no subshell — so a value that fails to cross a
  # scope boundary fails here instead of at launch.
  if [ -n "${first_ok:-}" ]; then
    lookup "$first_ok"
    KINEMA_ROBOT=$first_ok
    generate_urdf >/dev/null
    render_rviz_config >/dev/null
    printf '\n  viewer path ok (%s, fixed frame "%s")\n' "$first_ok" "$ROOT_LINK"
  fi

  printf '\n%d ok, %d failed\n' "$pass" "$fail"
  if [ "$gz_ok" = 0 ]; then
    printf 'Gazebo path not checked: no gz in this image\n'
  elif [ "${#massless[@]}" -gt 0 ]; then
    printf 'bodies without mass, so Gazebo gets a default (%d): %s\n' \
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
  return 0
}

# The description Gazebo would get (gz_inertia.py), converted to SDF as Gazebo
# converts it. Sets GZ_SAID to a warning when that loses links, which RViz
# would never show, and adds the entry to massless[] when any of its bodies
# needed a default inertial. Not through $(...), so massless[] survives.
gz_check() {
  local id="$1" gz_urdf="$GEN_DIR/robot_gz.urdf" given err dropped
  GZ_SAID=""
  if ! given=$(python3 "$CATALOG/docker/gz_inertia.py" "$GEN_DIR/robot.urdf" "$gz_urdf" 2>&1); then
    GZ_SAID="gazebo: not checked: $given"; return
  fi
  if [ -n "$given" ]; then massless+=("$id"); fi
  if ! err=$(gz sdf -p "$gz_urdf" 2>&1 >"$GEN_DIR/robot.sdf"); then
    GZ_SAID="gazebo: does not convert to SDF: $(head -1 <<< "$err")"; return
  fi
  if ! grep -q '<link ' "$GEN_DIR/robot.sdf"; then
    GZ_SAID="gazebo: the model has no links"
  elif grep -q 'not modeled in sdf\|links ignored' <<< "$err"; then
    dropped=$(grep -o 'link\[[^]]*\] is not modeled' <<< "$err" | sed 's/link\[\(.*\)\] is not modeled/\1/' | tr '\n' ' ')
    GZ_SAID="gazebo: links dropped converting to SDF: ${dropped:-see gz sdf -p}"
  fi
}

PIDS=()
cleanup() {
  for p in "${PIDS[@]:-}"; do kill "$p" 2>/dev/null || true; done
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

view_rviz() {
  local urdf="$1"
  local cfg
  cfg=$(render_rviz_config)
  start_state_publishers "$urdf"
  info "launching rviz2 — close the window to stop"
  rviz2 -d "$cfg"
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

  info "starting Gazebo ($launch)"
  # No -r: the world starts paused. Nothing drives the joints and nothing fixes
  # the robot to the world, so once physics runs it drops from its spawn height
  # and folds up -- paused, it holds its pose long enough to look at.
  ros2 launch ros_gz_sim "$launch" gz_args:="empty.sdf" >/tmp/gz.log 2>&1 &
  PIDS+=($!)
  start_state_publishers "$urdf"

  info "waiting for Gazebo to come up"
  local i
  for i in $(seq 1 30); do
    sleep 1
    if ros2 topic list 2>/dev/null | grep -q '/robot_description'; then break; fi
  done

  # Gazebo gets its own copy, with a default inertial on any body that has no
  # mass: sdformat drops a massless body and everything below it, which left
  # ABB's IRB 4600 with no links at all (#53). RViz and robot_description keep
  # the description as written.
  local gz_urdf="$GEN_DIR/robot_gz.urdf" given
  given=$(python3 "$CATALOG/docker/gz_inertia.py" "$urdf" "$gz_urdf" 2>&1) \
    || die "could not prepare the description for Gazebo: $given"
  if [ -n "$given" ]; then
    info "no mass on $(wc -l <<< "$given") of its bodies; Gazebo gets 1 kg for each: $(tr '\n' ' ' <<< "$given")"
  fi

  info "spawning $KINEMA_ROBOT"
  ros2 run ros_gz_sim create -file "$gz_urdf" -name "$KINEMA_ROBOT" -z 0.6 \
    || die "spawn failed — see /tmp/gz.log"
  info "spawned, paused: press Play to run physics. close the Gazebo window to stop"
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
