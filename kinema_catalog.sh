#!/usr/bin/env bash
# kinema_catalog — browse and visualise every robot description in this catalog.
#
#   ./kinema_catalog.sh                     pick a robot interactively
#   ./kinema_catalog.sh --list              list everything
#   ./kinema_catalog.sh ur5e                open UR5e in RViz
#   ./kinema_catalog.sh go2 -v gz           open Unitree Go2 in Gazebo
#   ./kinema_catalog.sh fr3 -d humble       fall back to an older ROS 2 distro
#
# Works on native Linux and inside WSL2 (GUI via WSLg). Windows users: run
# kinema_catalog.ps1, which forwards into WSL.
set -euo pipefail

# --------------------------------------------------------------------------- config
DEFAULT_DISTRO=lyrical           # latest ROS 2 LTS (May 2026, Ubuntu 26.04)
DEFAULT_VIEWER=rviz
IMAGE_PREFIX=kinema-catalog

# The container-side orchestrator is run from the mounted repo, never from a copy
# baked into the image, so editing it takes effect without rebuilding.
ORCHESTRATOR=/catalog/docker/entrypoint.sh

# Gazebo release paired with each ROS 2 distro (gazebosim.org/docs/latest/ros_installation)
gazebo_for() {
  case "$1" in
    lyrical|rolling) echo "Jetty"   ;;
    kilted)          echo "Ionic"   ;;
    jazzy)           echo "Harmonic";;
    humble|iron)     echo "Fortress";;
    *)               echo "unknown" ;;
  esac
}

SCRIPT=$(readlink -f "${BASH_SOURCE[0]}")
REPO_ROOT=$(dirname "$SCRIPT")
CATALOG_JSON="$REPO_ROOT/catalog.json"
CATALOG_ROWS="$REPO_ROOT/docker/catalog_rows.py"

# --------------------------------------------------------------------------- output
if [ -t 1 ]; then
  B=$'\033[1m'; DIM=$'\033[2m'; R=$'\033[31m'; G=$'\033[32m'; C=$'\033[36m'; Y=$'\033[33m'; N=$'\033[0m'
else
  B=''; DIM=''; R=''; G=''; C=''; Y=''; N=''
fi
info() { printf '%s==>%s %s\n' "$C" "$N" "$*"; }
warn() { printf '%swarning:%s %s\n' "$Y" "$N" "$*" >&2; }
die()  { printf '%serror:%s %s\n' "$R" "$N" "$*" >&2; exit 1; }

# --------------------------------------------------------------- git bash handoff
# Under Git Bash/MSYS this script cannot work directly: MSYS rewrites arguments
# that look like absolute paths, so the container path /catalog/docker/entrypoint.sh
# arrives as C:/Program Files/Git/catalog/..., and there is no X socket to draw on
# anyway. WSL has both, so re-run there — the same hand-off kinema_catalog.ps1 does.
case "$(uname -s 2>/dev/null)" in
  MINGW*|MSYS*|CYGWIN*)
    command -v wsl.exe >/dev/null 2>&1 \
      || die "running under Git Bash, which cannot host the GUI, and WSL was not found. Install it with:  wsl --install -d Ubuntu"

    # Docker Desktop's helper distros ship no GUI stack, so never pick them.
    # Both probes read from /dev/null: they inherit our stdin otherwise, and a
    # wsl.exe probe will swallow piped input meant for the real run below.
    msys_distro=$(wsl.exe -l -q 2>/dev/null </dev/null | tr -d '\r\0' \
      | sed '/^[[:space:]]*$/d;/^docker-desktop/d' | head -1)
    [ -n "$msys_distro" ] \
      || die "no usable WSL distro found (Docker Desktop's own distros cannot show a GUI). Install one with:  wsl --install -d Ubuntu"

    # MSYS would mangle the /mnt/... paths inside the command string too.
    export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*'

    msys_repo=$(wsl.exe -d "$msys_distro" -e wslpath -a "$(cygpath -w "$REPO_ROOT" 2>/dev/null || printf '%s' "$REPO_ROOT")" 2>/dev/null </dev/null | tr -d '\r\0')
    if [ -z "$msys_repo" ]; then
      # fall back on the /c/... -> /mnt/c/... shape Git Bash uses
      msys_repo=$(printf '%s' "$REPO_ROOT" | sed -E 's|^/([a-zA-Z])/|/mnt/\l\1/|')
    fi

    info "Git Bash detected — re-running inside WSL ($msys_distro)"
    # The directory and the arguments are passed as positional parameters rather
    # than pasted into the command string, so a checkout path or argument holding
    # a quote cannot break out of it. $0 is "bash", $1 the repo, the rest the args.
    exec wsl.exe -d "$msys_distro" -e bash -lc \
      'cd -- "$1" && shift && exec "$@"' \
      bash "$msys_repo" ./kinema_catalog.sh "$@"
    ;;
esac

usage() {
  cat <<EOF
${B}kinema_catalog${N} — visualise the robot descriptions in this catalog

${B}usage${N}
  ./kinema_catalog.sh [robot] [options]

${B}options${N}
  -v, --viewer <rviz|gz>   viewer to launch                (default: $DEFAULT_VIEWER)
  -d, --distro <distro>    ROS 2 distro                    (default: $DEFAULT_DISTRO)
                           lyrical | kilted | jazzy | humble | rolling
  -l, --list               list all robots and exit
      --check              flatten every cloned robot and report failures
      --export             also write the flattened URDF to out/<robot>.urdf
      --build              rebuild the docker image before running
      --no-cache           rebuild from scratch (implies --build)
      --shell              drop into a ROS shell in the container instead
      --gpu                pass through GPUs (--gpus all)
      --software-gl        force software OpenGL (fixes some WSL/VM setups)
  -h, --help               this message

${B}examples${N}
  ./kinema_catalog.sh                  interactive picker
  ./kinema_catalog.sh ur5e             UR5e in RViz on ROS 2 $DEFAULT_DISTRO
  ./kinema_catalog.sh go2 -v gz        Unitree Go2 in Gazebo $(gazebo_for "$DEFAULT_DISTRO")
  ./kinema_catalog.sh spot -d jazzy    Spot on ROS 2 jazzy / Gazebo Harmonic
EOF
}

# --------------------------------------------------------------------------- catalog
# catalog.json is read through docker/catalog_rows.py, which prints one
# tab-separated line per entry, so bash never parses JSON. It needs python3,
# standard library only. The rows are collected first and checked, because a
# failed process substitution would otherwise look like an empty catalog.
declare -a IDS=() FAMILIES=() SUBS=() LABELS=()
# MJCF entries are for Kinema: RViz and Gazebo read URDF, so they are listed
# apart, and one named is checked (--viewer none) rather than launched.
declare -a MJCF_IDS=() MJCF_SUBS=() MJCF_LABELS=()
load_catalog() {
  [ -f "$CATALOG_JSON" ] || die "catalog not found: $CATALOG_JSON"
  command -v python3 >/dev/null 2>&1 \
    || die "python3 is needed to read catalog.json (on Ubuntu: sudo apt install python3)"
  local rows id family sub type path args mesh label
  rows=$(python3 "$CATALOG_ROWS" "$CATALOG_JSON") || die "could not read $CATALOG_JSON"
  while IFS=$'\t' read -r id family sub type path args mesh label; do
    [ -n "$id" ] || continue
    if [ "$type" = mjcf ]; then
      MJCF_IDS+=("$id"); MJCF_SUBS+=("$sub"); MJCF_LABELS+=("$label"); continue
    fi
    IDS+=("$id"); FAMILIES+=("$family"); SUBS+=("$sub"); LABELS+=("$label")
  done <<< "$rows"
  [ $(( ${#IDS[@]} + ${#MJCF_IDS[@]} )) -gt 0 ] || die "no robots found in $CATALOG_JSON"
}

index_of() {
  local want="$1" i
  for i in "${!IDS[@]}"; do [ "${IDS[$i]}" = "$want" ] && { echo "$i"; return 0; }; done
  return 1
}

# marks robots whose submodule is already on disk
cloned_mark() {
  if checked_out "$1"; then printf '%s*%s' "$G" "$N"; else printf ' '; fi
}

list_robots() {
  local fam f i shown
  printf '%s%s entries — %s* %salready cloned\n\n' "$B" "$(( ${#IDS[@]} + ${#MJCF_IDS[@]} ))" \
    "$G$N" "$DIM$N"
  # A robot's category, else the kind of what isn't a robot (catalog_rows.py's
  # group). A group with nothing in it is left out.
  for fam in arm dual_arm mobile mobile_manipulator quadruped humanoid \
             end_effector hand base scene; do
    case "$fam" in
      arm)                f="arms" ;;
      dual_arm)           f="dual arms" ;;
      mobile)             f="mobile bases" ;;
      mobile_manipulator) f="mobile manipulators" ;;
      quadruped)          f="quadrupeds" ;;
      humanoid)           f="humanoids" ;;
      end_effector)       f="end effectors" ;;
      hand)               f="hands" ;;
      base)               f="bases" ;;
      scene)              f="scenes" ;;
    esac
    shown=0
    for i in "${!IDS[@]}"; do
      [ "${FAMILIES[$i]}" = "$fam" ] || continue
      if [ "$shown" -eq 0 ]; then printf '%s%s%s\n' "$B" "$f" "$N"; fi
      printf '  %s %-14s %s%-34s%s %s%s%s\n' \
        "$(cloned_mark "${SUBS[$i]}")" "${IDS[$i]}" "" "${LABELS[$i]}" "" "$DIM" "${SUBS[$i]}" "$N"
      shown=$((shown + 1))
    done
    if [ "$shown" -gt 0 ]; then printf '\n'; fi
  done
  if [ "${#MJCF_IDS[@]}" -gt 0 ]; then
    printf '%sMJCF, for Kinema%s %s(RViz and Gazebo read URDF: naming one checks it in MuJoCo)%s\n' \
      "$B" "$N" "$DIM" "$N"
    for i in "${!MJCF_IDS[@]}"; do
      printf '  %s %-14s %s%-34s%s %s%s%s\n' "$(cloned_mark "${MJCF_SUBS[$i]}")" \
        "${MJCF_IDS[$i]}" "" "${MJCF_LABELS[$i]}" "" "$DIM" "${MJCF_SUBS[$i]}" "$N"
    done
  fi
}

mjcf_index_of() {
  local i
  for i in "${!MJCF_IDS[@]}"; do [ "${MJCF_IDS[$i]}" = "$1" ] && { echo "$i"; return 0; }; done
  return 1
}

pick_robot() {
  # fzf when available, otherwise a numbered menu — both write the id to stdout
  local i choice
  if command -v fzf >/dev/null 2>&1; then
    local sel
    sel=$(for i in "${!IDS[@]}"; do
            printf '%-14s %-34s %s\n' "${IDS[$i]}" "${LABELS[$i]}" "${FAMILIES[$i]}"
          done | fzf --height=60% --reverse --prompt='robot> ' --header='select a robot description')
    [ -n "$sel" ] || die "nothing selected"
    echo "${sel%% *}"
    return
  fi

  {
    printf '\n%sSelect a robot%s\n\n' "$B" "$N"
    for i in "${!IDS[@]}"; do
      printf '  %s%3d%s) %s %-14s %-34s %s%s%s\n' \
        "$C" "$((i + 1))" "$N" "$(cloned_mark "${SUBS[$i]}")" \
        "${IDS[$i]}" "${LABELS[$i]}" "$DIM" "${FAMILIES[$i]}" "$N"
    done
    printf '\n'
  } >&2
  read -r -p "number or id: " choice </dev/tty
  [ -n "$choice" ] || die "nothing selected"
  if [[ "$choice" =~ ^[0-9]+$ ]]; then
    [ "$choice" -ge 1 ] && [ "$choice" -le "${#IDS[@]}" ] || die "out of range: $choice"
    echo "${IDS[$((choice - 1))]}"
  else
    index_of "$choice" >/dev/null || die "unknown robot: $choice"
    echo "$choice"
  fi
}

pick_viewer() {
  local choice
  {
    printf '\n%sViewer%s\n\n' "$B" "$N"
    printf '  %s1%s) rviz  %s— robot model + joint sliders (fast, no physics)%s\n' "$C" "$N" "$DIM" "$N"
    printf '  %s2%s) gz    %s— Gazebo %s (physics, sensors)%s\n\n' "$C" "$N" "$DIM" "$(gazebo_for "$DISTRO")" "$N"
  } >&2
  read -r -p "viewer [1]: " choice </dev/tty
  case "${choice:-1}" in
    1|rviz) echo rviz ;;
    2|gz)   echo gz ;;
    *)      die "unknown viewer: $choice" ;;
  esac
}

# --------------------------------------------------------------------------- docker
# True when the `docker` this script will run is a working CLI.
# In WSL, the Windows PATH adds Docker Desktop's resources/bin, whose `docker`
# is a shim: it runs /usr/bin/docker when the WSL integration put one there, and
# otherwise only prints "activate the WSL integration" and fails -- after which
# `docker info` failing says nothing about the daemon. So the first docker on
# PATH decides, as it is what `docker` resolves to: one outside /mnt/ is real,
# and the shim counts only when /usr/bin/docker is there for it to hand off to
# (the test below is the shim's own). A real docker later on PATH does not help
# while the shim shadows it.
# Outside WSL, /mnt/ is an ordinary mount point and a docker there is real.
has_real_docker() {
  if [ "$IS_WSL" != 1 ]; then
    command -v docker >/dev/null 2>&1
    return
  fi
  local first
  first=$(type -P docker) || return 1
  case "$first" in
    /mnt/*) [ -f /usr/bin/docker ] ;;
    *)      return 0 ;;
  esac
}

require_docker() {
  if ! has_real_docker; then
    if [ "$IS_WSL" = 1 ]; then
      die "$(printf '%s\n\n%s\n%s' \
        "docker is not available inside WSL distro '${WSL_DISTRO_NAME:-this one}'." \
        "Enable it in Docker Desktop:" \
        "  Settings -> Resources -> WSL integration -> turn on '${WSL_DISTRO_NAME:-this distro}' -> Apply & restart")"
    fi
    die "docker not found — install Docker Engine or Docker Desktop."
  fi
  docker info >/dev/null 2>&1 \
    || die "the docker daemon is not reachable — is Docker Desktop running?"
}

ensure_image() {
  local image="$1"
  if [ "$FORCE_BUILD" = 0 ] && docker image inspect "$image" >/dev/null 2>&1; then
    return
  fi
  info "building $image (first run pulls osrf/ros:${DISTRO}-desktop-full, ~3 GB)"
  local args=(build --build-arg "ROS_DISTRO=$DISTRO" -t "$image" "$REPO_ROOT/docker")
  if [ "$NO_CACHE" = 1 ]; then args+=(--no-cache); fi
  docker "${args[@]}" || die "image build failed"
}

# A checkout made earlier stays where it was when the catalog moves a pin, and the
# viewer then renders the old files. Say so rather than move it: the checkout may
# hold work of its own. `git submodule status` marks a checkout that is not at the
# recorded commit with a leading '+'. Quiet when git cannot answer. The command it
# suggests carries the first clone's HTTPS rewrite: the checkout's origin is still
# the SSH URL from .gitmodules, which fails without a key, as under WSL.
CATCH_UP='git -c url."https://github.com/".insteadOf=git@github.com: submodule update --'

warn_if_not_pinned() {
  local sub="$1" line
  command -v git >/dev/null 2>&1 || return 0
  line=$(git -C "$REPO_ROOT" submodule status -- "src/$sub" 2>/dev/null) || return 0
  case "$line" in
    +*) warn "src/$sub is not at the commit the catalog pins, so this shows what is checked out." \
             "To move it: $CATCH_UP src/$sub" ;;
  esac
}

# Checked out: more in it than the .git file an initialised submodule holds.
checked_out() {
  [ -n "$(ls -A "$REPO_ROOT/src/$1" 2>/dev/null | grep -vx '\.git')" ]
}

ensure_submodule() {
  local sub="$1"
  if checked_out "$sub"; then
    warn_if_not_pinned "$sub"
    return 0
  fi
  command -v git >/dev/null 2>&1 || die "git not found, cannot clone src/$sub"
  info "cloning submodule src/$sub"
  # Anonymous HTTPS first: every fork is public, and under WSL there is usually
  # no SSH key or agent -- Git Bash's agent does not cross into WSL -- so the
  # SSH URLs in .gitmodules would fail. The rewrite applies to this command
  # only; .gitmodules and the clone's recorded origin keep SSH for pushing.
  # GitHub answers a private or missing repo with a 401, and git then asks for
  # credentials: GIT_TERMINAL_PROMPT=0 stops its "Username for ..." prompt, and
  # an empty credential.helper stops a configured helper -- in WSL often Git
  # Credential Manager, which opens a Windows sign-in window. Either would hold
  # the SSH retry below; and the attempt is meant to be anonymous anyway.
  if ! GIT_TERMINAL_PROMPT=0 git -C "$REPO_ROOT" \
      -c credential.helper= \
      -c url."https://github.com/".insteadOf=git@github.com: \
      submodule update --init -- "src/$sub"; then
    # A fork that has gone private needs credentials: try the recorded URL as is.
    warn "anonymous HTTPS clone of src/$sub failed; retrying with the URL in .gitmodules"
    git -C "$REPO_ROOT" submodule update --init -- "src/$sub" \
      || die "failed to clone src/$sub"
  fi
  # git skips, and succeeds, for a submodule this clone set to update=none
  # (the README's way to leave mujoco_menagerie out).
  checked_out "$sub" && return 0
  die "src/$sub was not checked out: this clone has submodule.src/$sub.update set to" \
      "'$(git -C "$REPO_ROOT" config --get "submodule.src/$sub.update" || echo '?')'." \
      "To use it: git config --unset submodule.src/$sub.update, then run this again"
}

# The forks a robot's description reads besides its own. fiveages keeps the
# sensors, wheels and grippers its robots share in a repository of their own.
ensure_forks() {
  ensure_submodule "$1"
  case "$1" in
    robot_descriptions) ensure_submodule robot-descriptions-common ;;
  esac
}

# WSLg or plain X11 — both end up as a list of docker args
display_args() {
  local -n out=$1
  if [ "$IS_WSL" = 1 ] && [ -d /mnt/wslg ]; then
    out=(-e "DISPLAY=${DISPLAY:-:0}"
         -e "WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-wayland-0}"
         -e "XDG_RUNTIME_DIR=/mnt/wslg/runtime-dir"
         -e "PULSE_SERVER=${PULSE_SERVER:-/mnt/wslg/PulseServer}"
         -v /tmp/.X11-unix:/tmp/.X11-unix
         -v /mnt/wslg:/mnt/wslg)
    # WAYLAND_DISPLAY (needed for WSLg audio/clipboard) makes Qt pick its wayland
    # plugin, while RViz's Ogre renderer creates a GLX/X11 window — the mismatch
    # aborts with "Invalid parentWindowHandle (wrong server or screen)". Pinning
    # Qt to xcb keeps both on X11/Xwayland.
    out+=(-e QT_QPA_PLATFORM=xcb)
  else
    [ -n "${DISPLAY:-}" ] || die "DISPLAY is not set — no X server to draw on"
    if command -v xhost >/dev/null 2>&1; then
      xhost +local:root >/dev/null 2>&1 || warn "xhost failed; the GUI may not appear"
      XHOST_GRANTED=1
    fi
    out=(-e "DISPLAY=$DISPLAY"
         -v /tmp/.X11-unix:/tmp/.X11-unix)
  fi
  # Clear QT_QUICK_BACKEND for images built before it was dropped from the
  # Dockerfile: forcing the software scenegraph segfaults Gazebo's QML GUI
  # (issue #4). Empty reads the same as unset to Qt, so an existing image is
  # fixed without a rebuild. Applies to every host, not just WSL — the setting
  # is baked into the image, so a native Linux box with an older image has it
  # too, and clearing it only on the WSLg branch would leave that one crashing.
  out+=(-e QT_QUICK_BACKEND=)

  if [ "$SOFTWARE_GL" = 1 ]; then out+=(-e LIBGL_ALWAYS_SOFTWARE=1); fi
  if [ "$USE_GPU" = 1 ]; then out+=(--gpus all); fi
  return 0
}

# --------------------------------------------------------------------------- args
ROBOT=""; VIEWER=""; DISTRO="$DEFAULT_DISTRO"
FORCE_BUILD=0; NO_CACHE=0; DO_SHELL=0; DO_EXPORT=0; USE_GPU=0; SOFTWARE_GL=0
XHOST_GRANTED=0
DO_LIST=0; DO_CHECK=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    -v|--viewer)   VIEWER="${2:-}"; shift 2 ;;
    -d|--distro)   DISTRO="${2:-}"; shift 2 ;;
    -l|--list)     DO_LIST=1; shift ;;
    --check)       DO_CHECK=1; shift ;;
    --export)      DO_EXPORT=1; shift ;;
    --build)       FORCE_BUILD=1; shift ;;
    --no-cache)    NO_CACHE=1; FORCE_BUILD=1; shift ;;
    --shell)       DO_SHELL=1; shift ;;
    --gpu)         USE_GPU=1; shift ;;
    --software-gl) SOFTWARE_GL=1; shift ;;
    -h|--help)     usage; exit 0 ;;
    -*)            die "unknown option: $1 (try --help)" ;;
    *)             [ -z "$ROBOT" ] || die "unexpected argument: $1"; ROBOT="$1"; shift ;;
  esac
done

case "$DISTRO" in
  lyrical|kilted|jazzy|humble|iron|rolling) ;;
  *) die "unsupported distro '$DISTRO' (lyrical, kilted, jazzy, humble, iron, rolling)" ;;
esac

IS_WSL=0
if grep -qi microsoft /proc/version 2>/dev/null; then IS_WSL=1; fi

load_catalog

if [ "$DO_LIST" = 1 ]; then list_robots; exit 0; fi

# --------------------------------------------------------------------------- run
IMAGE="$IMAGE_PREFIX:$DISTRO"

if [ "$DO_CHECK" = 1 ]; then
  require_docker
  ensure_image "$IMAGE"
  if command -v git >/dev/null 2>&1; then
    # Guarded: under set -euo pipefail a failing status would end --check here.
    off_pin=$(git -C "$REPO_ROOT" submodule status 2>/dev/null | awk '/^\+/ {print $2}') \
      || off_pin=""
    if [ -n "$off_pin" ]; then
      warn "not at the commit the catalog pins, so checked as they are:" $off_pin \
           "-- to move them: $CATCH_UP" $off_pin
    fi
  fi
  info "checking every catalog entry against ROS 2 $DISTRO"
  check_tty=()
  if [ -t 1 ]; then check_tty=(-t); fi
  exec docker run --rm "${check_tty[@]}" \
    -v "$REPO_ROOT:/catalog" -e "KINEMA_ROBOT=all" -e "KINEMA_VIEWER=none" \
    --entrypoint bash "$IMAGE" "$ORCHESTRATOR"
fi

if [ "$DO_SHELL" = 1 ]; then
  require_docker
  ensure_image "$IMAGE"
  declare -a DISP; display_args DISP
  info "ROS 2 $DISTRO shell — the catalog is mounted at /catalog"
  # -i always, so a piped-in command still reaches bash; -t only for a real
  # terminal, since docker refuses to start with -t when stdin is not one.
  shell_tty=(-i)
  if [ -t 0 ]; then shell_tty=(-it); fi
  exec docker run --rm "${shell_tty[@]}" "${DISP[@]}" -v "$REPO_ROOT:/catalog" \
    --entrypoint bash "$IMAGE" "$ORCHESTRATOR" bash
fi

if [ -z "$ROBOT" ]; then
  [ "${#IDS[@]}" -gt 0 ] \
    || die "no URDF or xacro entry to open: name an MJCF one to check it (--list)"
  ROBOT=$(pick_robot)
fi
# An MJCF entry has no viewer: naming one checks it in MuJoCo, with every
# error shown, which is the command a failed --check points to.
if mjcf=$(mjcf_index_of "$ROBOT"); then
  case "${VIEWER:-none}" in
    none) ;;
    *) die "'$ROBOT' is an MJCF model, for Kinema: RViz and Gazebo read URDF" \
           "(./kinema_catalog.sh $ROBOT --viewer none checks it in MuJoCo)" ;;
  esac
  [ "$DO_EXPORT" = 0 ] || die "'$ROBOT' is an MJCF model: --export writes URDF, and it has none"
  require_docker
  ensure_submodule "${MJCF_SUBS[$mjcf]}"
  ensure_image "$IMAGE"
  exec docker run --rm -v "$REPO_ROOT:/catalog" -e "KINEMA_ROBOT=$ROBOT" \
    -e "KINEMA_VIEWER=none" --entrypoint bash "$IMAGE" "$ORCHESTRATOR"
fi
idx=$(index_of "$ROBOT") || die "unknown robot '$ROBOT' — try ./kinema_catalog.sh --list"
[ -n "$VIEWER" ] || VIEWER=$(pick_viewer)
case "$VIEWER" in rviz|gz|none) ;; *) die "unknown viewer '$VIEWER' (rviz or gz)" ;; esac

printf '\n%s%s%s  %s·%s %s  %s·%s ROS 2 %s%s\n' \
  "$B" "${LABELS[$idx]}" "$N" "$DIM" "$N" "$VIEWER" "$DIM" "$N" "$DISTRO" \
  "$([ "$VIEWER" = gz ] && printf ' / Gazebo %s' "$(gazebo_for "$DISTRO")")"
printf '%ssrc/%s%s\n\n' "$DIM" "${SUBS[$idx]}" "$N"

require_docker
ensure_forks "${SUBS[$idx]}"
ensure_image "$IMAGE"

declare -a DISP; display_args DISP
cleanup() { [ "$XHOST_GRANTED" = 1 ] && xhost -local:root >/dev/null 2>&1 || true; }
trap cleanup EXIT

# -t only when stdin really is a terminal, so piping or CI does not fail with
# "cannot attach stdin to a TTY-enabled container"
TTY_ARGS=()
if [ -t 0 ]; then TTY_ARGS=(-it); fi

docker run --rm "${TTY_ARGS[@]}" \
  "${DISP[@]}" \
  -v "$REPO_ROOT:/catalog" \
  -e "KINEMA_ROBOT=$ROBOT" \
  -e "KINEMA_VIEWER=$VIEWER" \
  -e "KINEMA_EXPORT=$DO_EXPORT" \
  --entrypoint bash "$IMAGE" "$ORCHESTRATOR"
