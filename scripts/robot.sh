#!/usr/bin/env bash
# Start the robot side of Aisle Guard on the TurtleBot 4 (or the ROS machine driving it),
# in this one terminal: localization with the saved map, Nav2, then patrol_node with
# rosbridge. Each waits for the one before it. Ctrl-C stops everything.
#
#   scripts/robot.sh                          # map: maps/floor.yaml in this repo
#   scripts/robot.sh --map ~/maps/floor.yaml
#   scripts/robot.sh --build                  # colcon build the workspace first
#   scripts/robot.sh --no-nav                 # Nav2 already running: only patrol_node + rosbridge
#   scripts/robot.sh --params my_params.yaml  # other patrol_node parameters
#
# Needs Ubuntu 22.04, ROS 2 Humble and the TurtleBot 4 packages (README, "Running on the
# TurtleBot 4"). Start the robot docked: it localizes from the dock pose.

set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
WS="$ROOT/ros2_ws"
ROS_SETUP=${ROS_SETUP:-/opt/ros/humble/setup.bash}
MAP="$ROOT/maps/floor.yaml"
BUILD=0
NAV=1
PARAMS=""
WAIT_S=90

usage() { sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --map) MAP=${2:?--map needs a map .yaml}; shift 2 ;;
    --build) BUILD=1; shift ;;
    --no-nav) NAV=0; shift ;;
    --params) PARAMS=${2:?--params needs a .yaml}; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ -t 1 ]; then BOLD=$'\033[1m'; RED=$'\033[31m'; RESET=$'\033[0m'; else BOLD=""; RED=""; RESET=""; fi
say() { printf '%s==>%s %s\n' "$BOLD" "$RESET" "$*"; }
die() { printf '%serror:%s %s\n' "$RED" "$RESET" "$*" >&2; exit 1; }

[ -f "$ROS_SETUP" ] || die "ROS 2 Humble not found at $ROS_SETUP (set ROS_SETUP=... if it lives elsewhere)"
if [ "$NAV" = 1 ]; then
  MAP=$(cd "$(dirname "$MAP")" 2>/dev/null && pwd)/$(basename "$MAP") || true
  [ -f "$MAP" ] || die "map not found: $MAP"
fi
[ -z "$PARAMS" ] || [ -f "$PARAMS" ] || die "parameter file not found: $PARAMS"

# ROS setup scripts read unset variables, so relax -u while sourcing them.
set +u
# shellcheck disable=SC1090
source "$ROS_SETUP"
if [ "$BUILD" = 1 ] || [ ! -f "$WS/install/setup.bash" ]; then
  say "Building the aisle_guard workspace (colcon build)"
  (cd "$WS" && colcon build --symlink-install)
fi
# shellcheck disable=SC1091
source "$WS/install/setup.bash"
set -u

# ------------------------------------------------------------------ run

export PYTHONUNBUFFERED=1
export RCUTILS_COLORIZED_OUTPUT=${RCUTILS_COLORIZED_OUTPUT:-1}
PIDS=""
NAMES=""
COLORS=(36 35 33 32)
NEXT_COLOR=0

run() {
  local name=$1; shift
  local color=${COLORS[$NEXT_COLOR]}
  NEXT_COLOR=$(( (NEXT_COLOR + 1) % ${#COLORS[@]} ))
  local prefix
  if [ -t 1 ]; then prefix=$(printf '\033[%sm%-9s\033[0m|' "$color" "$name"); else prefix=$(printf '%-9s|' "$name"); fi
  # The subshell's own stderr only carries bash's "Terminated" notices; the command's goes to awk.
  ( "$@" 2>&1 | awk -v p="$prefix" '{ print p " " $0; fflush() }' ) 2>/dev/null &
  PIDS="$PIDS $!"
  disown $!  # we track it ourselves; keeps bash from printing job notices
  NAMES="$NAMES $name"
}

kill_tree() {
  local child
  for child in $(pgrep -P "$1" 2>/dev/null); do kill_tree "$child"; done
  kill -INT "$1" 2>/dev/null || true
}

cleanup() {
  trap - INT TERM EXIT
  printf '\n%sStopping (ros2 launch shuts its nodes down)...%s\n' "$BOLD" "$RESET"
  exec 2>/dev/null  # bash's own "Terminated" notices for the stopped jobs
  local pid
  for pid in $PIDS; do kill_tree "$pid"; done
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    pgrep -f "ros2 launch (turtlebot4_navigation|aisle_guard)" >/dev/null 2>&1 || break
    sleep 1
  done
  for pid in $PIDS; do pkill -KILL -P "$pid" 2>/dev/null || true; done
  wait >/dev/null 2>&1 || true
  echo "All stopped."
}
trap cleanup EXIT
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM

# wait_active NODE: until the lifecycle node reports "active" (Nav2 and AMCL are lifecycle nodes).
wait_active() {
  local node=$1 i
  say "Waiting for $node to be active (up to ${WAIT_S} s)"
  for i in $(seq 1 "$WAIT_S"); do
    if ros2 lifecycle get "$node" 2>/dev/null | grep -q '^active'; then
      say "$node is active"
      return 0
    fi
    sleep 1
  done
  die "$node did not become active; see the lines above"
}

if [ "$NAV" = 1 ]; then
  say "Localization with $MAP"
  run localize ros2 launch turtlebot4_navigation localization.launch.py map:="$MAP"
  wait_active /amcl
  run nav2 ros2 launch turtlebot4_navigation nav2.launch.py
  wait_active /bt_navigator
fi

PATROL=(ros2 launch aisle_guard aisle_guard.launch.py rosbridge:=true)
[ -z "$PARAMS" ] || PATROL+=(params_file:="$PARAMS")
run patrol "${PATROL[@]}"

IP=$(hostname -I 2>/dev/null | awk '{ print $1 }')
echo
say "Robot side is running"
echo "    rosbridge on ws://${IP:-<robot-ip>}:9090"
echo "    On the laptop:  scripts/start.sh --robot ${IP:-<robot-ip>}"
echo "    Ctrl-C stops everything."
echo

set -- $NAMES
while sleep 1; do
  i=1
  for pid in $PIDS; do
    if ! kill -0 "$pid" 2>/dev/null; then
      eval "name=\${$i}"
      echo "${RED}$name stopped${RESET}; stopping the others." >&2
      exit 1
    fi
    i=$((i + 1))
  done
done
