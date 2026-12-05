#!/usr/bin/env bash
# Start the robot side of Aisle Guard on the TurtleBot 4 (or the ROS machine driving it),
# in this one terminal: localization with the saved map, Nav2, then patrol_node with
# rosbridge. Nav2 and patrol_node start once AMCL is active; Nav2 itself becomes active only
# after patrol_node gives AMCL the dock pose at the start of a run. If Nav2's lifecycle
# manager hangs or gives up, its nodes are brought up by hand. Ctrl-C stops everything.
#
#   scripts/robot.sh                          # map: maps/floor.yaml in this repo
#   scripts/robot.sh --map ~/maps/floor.yaml
#   scripts/robot.sh --build                  # colcon build the workspace first
#   scripts/robot.sh --no-nav                 # Nav2 already running: only patrol_node + rosbridge
#   scripts/robot.sh --params my_params.yaml  # other patrol_node parameters
#   scripts/robot.sh --nav2-params my_nav2.yaml  # other Nav2 parameters
#
# Nav2 uses ros2_ws/src/aisle_guard/config/nav2.yaml (TurtleBot 4's, with a smaller inflation).
#
# Needs ROS 2 Jazzy (tested) or Humble and the TurtleBot 4 packages (README, "Running on
# the TurtleBot 4"). Start the robot docked: it localizes from the dock pose.

set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
WS="$ROOT/ros2_ws"
# The installed ROS 2: Jazzy first, then Humble (ROS_SETUP=... to pick another).
if [ -z "${ROS_SETUP:-}" ]; then
  for distro in jazzy humble; do
    if [ -f "/opt/ros/$distro/setup.bash" ]; then ROS_SETUP=/opt/ros/$distro/setup.bash; break; fi
  done
fi
ROS_SETUP=${ROS_SETUP:-/opt/ros/jazzy/setup.bash}
MAP="$ROOT/maps/floor.yaml"
BUILD=0
NAV=1
PARAMS=""
NAV2_PARAMS="$WS/src/aisle_guard/config/nav2.yaml"
WAIT_S=90

usage() { sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --map) MAP=${2:?--map needs a map .yaml}; shift 2 ;;
    --build) BUILD=1; shift ;;
    --no-nav) NAV=0; shift ;;
    --params) PARAMS=${2:?--params needs a .yaml}; shift 2 ;;
    --nav2-params) NAV2_PARAMS=${2:?--nav2-params needs a .yaml}; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ -t 1 ]; then BOLD=$'\033[1m'; RED=$'\033[31m'; RESET=$'\033[0m'; else BOLD=""; RED=""; RESET=""; fi
say() { printf '%s==>%s %s\n' "$BOLD" "$RESET" "$*"; }
die() { printf '%serror:%s %s\n' "$RED" "$RESET" "$*" >&2; exit 1; }

[ -f "$ROS_SETUP" ] || die "ROS 2 not found at $ROS_SETUP (set ROS_SETUP=... if it lives elsewhere)"
if [ "$NAV" = 1 ]; then
  MAP=$(cd "$(dirname "$MAP")" 2>/dev/null && pwd)/$(basename "$MAP") || true
  [ -f "$MAP" ] || die "map not found: $MAP"
fi
[ -z "$PARAMS" ] || [ -f "$PARAMS" ] || die "parameter file not found: $PARAMS"
[ "$NAV" = 0 ] || [ -f "$NAV2_PARAMS" ] || die "Nav2 parameter file not found: $NAV2_PARAMS"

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
WATCH_PID=""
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
  # A background subshell ignores SIGINT, so the watcher needs SIGTERM.
  [ -z "$WATCH_PID" ] || { local kids; kids=$(pgrep -P "$WATCH_PID" || true); kill -TERM "$WATCH_PID" $kids 2>/dev/null; } || true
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

lifecycle_state() {  # NODE -> unconfigured / inactive / active / "" (no answer)
  # A lost service reply makes `ros2 lifecycle get` hang forever, so bound each query.
  timeout 10 ros2 lifecycle get "$1" 2>/dev/null | awk 'NR == 1 { print $1 }'
}

# bring_up NODE...: configure and activate each node that is not active yet, in order.
bring_up() {
  local node state
  for node in "$@"; do
    state=$(lifecycle_state "$node")
    [ "$state" = unconfigured ] && timeout 15 ros2 lifecycle set "$node" configure >/dev/null 2>&1 &&
      state=$(lifecycle_state "$node")
    [ "$state" = inactive ] && timeout 15 ros2 lifecycle set "$node" activate >/dev/null 2>&1
  done
  return 0
}

# wait_active NODE [MANAGED_NODES...]: until the lifecycle node reports "active". The
# lifecycle manager sometimes loses a service reply on this network and then waits forever
# with its nodes half started; after KICK_S, bring MANAGED_NODES up by hand instead.
KICK_S=15
wait_active() {
  local node=$1 end=$((SECONDS + WAIT_S)) kick=$((SECONDS + KICK_S))
  shift
  say "Waiting for $node to be active (up to ${WAIT_S} s)"
  while [ "$SECONDS" -lt "$end" ]; do
    if [ "$(lifecycle_state "$node")" = active ]; then
      say "$node is active"
      return 0
    fi
    if [ $# -gt 0 ] && [ "$SECONDS" -ge "$kick" ]; then
      say "Lifecycle manager looks stuck: configuring and activating $* by hand"
      bring_up "$@"
      kick=$((SECONDS + KICK_S))
      continue
    fi
    sleep 1
  done
  die "$node did not become active; its lifecycle bringup is stuck or failed (see the lines above); run scripts/robot.sh again"
}

# Nav2's nodes in the order its lifecycle manager brings them up (turtlebot4 nav2.launch.py
# on Jazzy; nodes that don't exist, like route_server on Humble, are skipped).
NAV2_NODES=(/controller_server /smoother_server /planner_server /route_server /behavior_server
            /velocity_smoother /collision_monitor /bt_navigator /waypoint_follower /docking_server)

# watch_nav2: Nav2's lifecycle manager sometimes never finishes its bringup: a lost service
# reply leaves it waiting forever ("failed to send response ... (timeout)"), or it gives up
# ("Aborting bringup") and never retries. Either way the run then waits for Nav2 in vain.
# Once AMCL has a pose (the planner's costmap needs map -> base_link), give the manager
# NAV2_KICK_S to finish, then bring the nodes that are not active yet up by hand.
NAV2_KICK_S=20
watch_nav2() {
  # One waiting process (latched QoS, so a pose published before it matched still counts):
  # every new ros2 CLI process is another participant for the discovery server.
  until ros2 topic echo /amcl_pose --once --qos-durability transient_local \
      --qos-reliability reliable >/dev/null 2>&1; do sleep 5; done
  local since=$SECONDS
  while sleep 10; do
    if [ "$(lifecycle_state /bt_navigator)" = active ]; then
      if [ "$since" != done ]; then say "Nav2 is active"; since=done; fi
      continue
    fi
    [ "$since" = done ] && since=$SECONDS
    [ $((SECONDS - since)) -ge "$NAV2_KICK_S" ] || continue
    say "Nav2 is not active ${NAV2_KICK_S} s after AMCL got a pose: bringing its nodes up by hand"
    bring_up "${NAV2_NODES[@]}"
    since=$SECONDS
  done
}

if [ "$NAV" = 1 ]; then
  say "Localization with $MAP"
  run localize ros2 launch turtlebot4_navigation localization.launch.py map:="$MAP"
  wait_active /amcl /map_server /amcl
  say "Nav2 with $NAV2_PARAMS"
  run nav2 ros2 launch turtlebot4_navigation nav2.launch.py params_file:="$NAV2_PARAMS"
  watch_nav2 &
  WATCH_PID=$!
  disown "$WATCH_PID"
  # Don't wait for Nav2 to be active: its costmaps need the map -> odom transform, which
  # AMCL only publishes once it has a pose. patrol_node sets that pose from the dock at the
  # start of a run and then waits for Nav2 itself (nav2_wait_timeout).
  say "Nav2 becomes active once AMCL has a pose (patrol_node sets it from the dock)"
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
