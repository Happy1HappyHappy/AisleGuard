#!/usr/bin/env bash
# Start Aisle Guard on the laptop in this one terminal: the backend, the dashboard and,
# unless you point it at a real robot, the mock robot. Ctrl-C stops everything.
#
#   scripts/start.sh                          # no robot: the mock robot plays rosbridge on :9090
#   scripts/start.sh --dock-off               # mock robot whose dock is marked off (dock check demo)
#   scripts/start.sh --robot 192.168.0.42     # the TurtleBot (run scripts/robot.sh on it first)
#   scripts/start.sh --robot localhost        # scripts/robot.sh already runs on this laptop
#   scripts/start.sh --with-robot             # ROS runs on this laptop: also start scripts/robot.sh
#   scripts/start.sh --with-robot --rviz      #   ... with RViz; --map maps/x.yaml for another map
#   scripts/start.sh --lan                    # also serve the dashboard to other devices on the network
#   scripts/start.sh --no-open                # don't open the browser
#   scripts/start.sh -- --obstruct 0.8        # anything after -- goes to tools/mock_robot.py
#
# The first run creates .venv and installs the Python and npm packages.
# Works with the bash that ships with macOS (3.2) and with Linux.

set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
BACKEND_PORT=8000
DASHBOARD_PORT=5173
ROSBRIDGE_PORT=9090

ROBOT=""
PUBLIC_URL=""
DOCK_OFF=0
LAN=0
OPEN_BROWSER=1
MOCK_ARGS=()
WITH_ROBOT=0
ROBOT_ARGS=()

usage() { sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --robot) ROBOT=${2:?--robot needs the robot IP or hostname}; shift 2 ;;
    --with-robot) WITH_ROBOT=1; ROBOT=127.0.0.1; shift ;;
    --map) ROBOT_ARGS+=(--map "${2:?--map needs a map .yaml}"); shift 2 ;;
    --rviz) ROBOT_ARGS+=(--rviz); shift ;;
    --public-url) PUBLIC_URL=${2:?--public-url needs a URL}; shift 2 ;;
    --dock-off) DOCK_OFF=1; shift ;;
    --lan) LAN=1; shift ;;
    --no-open) OPEN_BROWSER=0; shift ;;
    -h|--help) usage; exit 0 ;;
    --) shift; MOCK_ARGS=("$@"); break ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ -t 1 ]; then
  BOLD=$'\033[1m'; DIM=$'\033[2m'; RED=$'\033[31m'; RESET=$'\033[0m'
else
  BOLD=""; DIM=""; RED=""; RESET=""
fi
say() { printf '%s==>%s %s\n' "$BOLD" "$RESET" "$*"; }
die() { printf '%serror:%s %s\n' "$RED" "$RESET" "$*" >&2; exit 1; }

# ------------------------------------------------------------------ first-run setup

pick_python() {
  local candidate
  for candidate in python3.11 python3.12 python3.13 python3; do
    if command -v "$candidate" >/dev/null 2>&1 &&
       "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      echo "$candidate"; return 0
    fi
  done
  return 1
}

cd "$ROOT"
if [ ! -x .venv/bin/python ]; then
  PY=$(pick_python) || die "Python 3.10 or newer is needed (python3.11 recommended)."
  say "Creating .venv with $PY and installing backend packages (first run only)"
  "$PY" -m venv .venv
  .venv/bin/pip install -q -r backend/requirements.txt
elif [ backend/requirements.txt -nt .venv/.aisle-guard-installed ]; then
  say "backend/requirements.txt changed: updating .venv"
  .venv/bin/pip install -q -r backend/requirements.txt
fi
touch .venv/.aisle-guard-installed

command -v npm >/dev/null 2>&1 || die "npm is needed for the dashboard (install Node.js 18 or newer)."
if [ ! -d frontend/node_modules ] || [ frontend/package-lock.json -nt frontend/node_modules/.package-lock.json ]; then
  say "Installing dashboard packages (npm ci)"
  (cd frontend && npm ci --no-audit --no-fund)
fi

# ------------------------------------------------------------------ checks

port_busy() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }
check_port() {
  if port_busy "$1"; then
    echo "${RED}Port $1 ($2) is already in use:${RESET}" >&2
    lsof -nP -iTCP:"$1" -sTCP:LISTEN >&2 || true
    die "stop that process (or the other copy of this script) and try again"
  fi
}
check_port "$BACKEND_PORT" backend
check_port "$DASHBOARD_PORT" dashboard
if [ -z "$ROBOT" ]; then check_port "$ROSBRIDGE_PORT" "mock robot"
elif [ "$WITH_ROBOT" = 1 ]; then check_port "$ROSBRIDGE_PORT" "rosbridge"
fi
if [ ${#ROBOT_ARGS[@]} -gt 0 ] && [ "$WITH_ROBOT" = 0 ]; then
  die "--map and --rviz go with --with-robot (otherwise pass them to scripts/robot.sh on the robot)"
fi

# The address the robot should use to reach this laptop: the one on the route to the robot.
local_ip_towards() {
  local ip=""
  if [ "$(uname)" = Darwin ]; then
    local iface
    iface=$(route -n get "$1" 2>/dev/null | awk '/interface:/ { print $2 }')
    [ -n "$iface" ] && ip=$(ipconfig getifaddr "$iface" 2>/dev/null || true)
  else
    ip=$(ip route get "$1" 2>/dev/null | awk '{ for (i = 1; i < NF; i++) if ($i == "src") { print $(i + 1); exit } }')
  fi
  echo "$ip"
}

if [ -n "$ROBOT" ]; then
  export AISLE_GUARD_ROSBRIDGE_URL="ws://$ROBOT:$ROSBRIDGE_PORT"
  if [ -z "$PUBLIC_URL" ]; then
    case "$ROBOT" in
      # ROS runs on this laptop: patrol_node reaches the backend locally.
      localhost|127.*) LAPTOP_IP=localhost ;;
      *) LAPTOP_IP=$(local_ip_towards "$ROBOT") ;;
    esac
    [ -n "$LAPTOP_IP" ] || die "can't tell this laptop's address on the robot's network; pass --public-url http://<laptop-ip>:$BACKEND_PORT"
    PUBLIC_URL="http://$LAPTOP_IP:$BACKEND_PORT"
  fi
  export AISLE_GUARD_PUBLIC_URL="$PUBLIC_URL"
  # (Not nc: on macOS its -w doesn't bound the connect, so an absent robot hangs for ~75 s.)
  if [ "$WITH_ROBOT" = 0 ] && ! .venv/bin/python -c 'import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 2).close()' \
       "$ROBOT" "$ROSBRIDGE_PORT" >/dev/null 2>&1; then
    echo "${RED}warning:${RESET} nothing answers on $ROBOT:$ROSBRIDGE_PORT yet. Start scripts/robot.sh on the robot;" \
         "the backend keeps retrying." >&2
  fi
fi

# ------------------------------------------------------------------ run

# mawk (Ubuntu's default awk) reads a pipe in big blocks, which holds output back for
# minutes; -W interactive makes it line by line. Other awks don't need (or know) the flag.
if awk -W version 2>&1 | grep -q mawk; then AWK=(awk -W interactive); else AWK=(awk); fi
export PYTHONUNBUFFERED=1  # show Python logs as they happen, not when a buffer fills
NAMES=""
PIDS=""
COLORS=(36 35 33 32 34)
NEXT_COLOR=0

# run NAME COMMAND...: start COMMAND in the background with its output prefixed by NAME.
run() {
  local name=$1; shift
  local color=${COLORS[$NEXT_COLOR]}
  NEXT_COLOR=$(( (NEXT_COLOR + 1) % ${#COLORS[@]} ))
  local prefix
  if [ -t 1 ]; then prefix=$(printf '\033[%sm%-10s\033[0m|' "$color" "$name"); else prefix=$(printf '%-10s|' "$name"); fi
  # The subshell's own stderr only carries bash's "Terminated" notices; the command's goes to awk.
  ( cd "$ROOT" && "$@" 2>&1 | "${AWK[@]}" -v p="$prefix" '{ print p " " $0; fflush() }' ) 2>/dev/null &
  PIDS="$PIDS $!"
  disown $!  # we track it ourselves; keeps bash from printing job notices
  NAMES="$NAMES $name"
}

kill_tree() {
  local child
  for child in $(pgrep -P "$1" 2>/dev/null); do kill_tree "$child"; done
  kill -TERM "$1" 2>/dev/null || true
}

ROBOT_PID=""

# Let scripts/robot.sh stop its ROS nodes itself (ros2 launch needs a few seconds).
stop_robot_side() {
  [ -n "$ROBOT_PID" ] || return 0
  local sh
  for sh in $(pgrep -P "$ROBOT_PID" -f scripts/robot.sh 2>/dev/null); do kill -TERM "$sh" 2>/dev/null || true; done
  for _ in $(seq 1 30); do
    pgrep -P "$ROBOT_PID" -f scripts/robot.sh >/dev/null 2>&1 || break
    sleep 0.5
  done
}

cleanup() {
  trap - INT TERM EXIT
  printf '\n%sStopping...%s\n' "$BOLD" "$RESET"
  exec 2>/dev/null  # bash's own "Terminated" notices for the stopped jobs
  stop_robot_side
  local pid
  for pid in $PIDS; do kill_tree "$pid"; done
  sleep 1
  for pid in $PIDS; do pkill -KILL -P "$pid" 2>/dev/null || true; done
  wait >/dev/null 2>&1 || true
  echo "All stopped."
}
trap cleanup EXIT
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM

if [ "$WITH_ROBOT" = 1 ]; then
  # Background jobs of a script start with SIGINT ignored; give it back so Ctrl-C reaches
  # ros2 launch. (--with-robot is Linux only, where env has --default-signal.)
  run robot env --default-signal=INT,QUIT AISLE_GUARD_FROM_START=1 scripts/robot.sh \
    ${ROBOT_ARGS[@]+"${ROBOT_ARGS[@]}"}
  ROBOT_PID=${PIDS##* }
fi
if [ -z "$ROBOT" ]; then
  MOCK=(.venv/bin/python -u tools/mock_robot.py --port "$ROSBRIDGE_PORT" --backend "http://localhost:$BACKEND_PORT")
  [ "$DOCK_OFF" = 1 ] && MOCK+=(--true-dock 0.65,1.1,175)
  [ ${#MOCK_ARGS[@]} -gt 0 ] && MOCK+=("${MOCK_ARGS[@]}")
  run mock-robot "${MOCK[@]}"
fi
run backend .venv/bin/python -m uvicorn --app-dir backend app.main:app --host 0.0.0.0 --port "$BACKEND_PORT"
if [ "$LAN" = 1 ]; then
  run dashboard npm --prefix frontend run dev -- --port "$DASHBOARD_PORT" --strictPort --host 0.0.0.0
else
  run dashboard npm --prefix frontend run dev -- --port "$DASHBOARD_PORT" --strictPort
fi

wait_for() {  # URL SECONDS
  local i
  for i in $(seq 1 "$2"); do
    curl -fsS -o /dev/null "$1" 2>/dev/null && return 0
    sleep 1
  done
  return 1
}

wait_for "http://localhost:$BACKEND_PORT/api/health" 40 || die "the backend did not come up (see the backend lines above)"
wait_for "http://localhost:$DASHBOARD_PORT/" 40 || die "the dashboard did not come up (see the dashboard lines above)"

if [ "$WITH_ROBOT" = 1 ]; then
  # Localization, Nav2 and patrol_node take a minute or two; rosbridge comes up last.
  for _ in $(seq 1 240); do
    .venv/bin/python -c 'import socket, sys; socket.create_connection(("127.0.0.1", int(sys.argv[1])), 1).close()' \
      "$ROSBRIDGE_PORT" >/dev/null 2>&1 && break
    kill -0 "$ROBOT_PID" 2>/dev/null || die "the robot side stopped (see the robot lines above)"
    sleep 1
  done
fi

DASHBOARD_URL="http://localhost:$DASHBOARD_PORT/"
echo
say "Aisle Guard is running"
echo "    Dashboard   $DASHBOARD_URL"
if [ "$LAN" = 1 ]; then
  for ip in $( (ipconfig getifaddr en0; ipconfig getifaddr en1; hostname -I) 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9.]+$' | sort -u); do
    echo "                http://$ip:$DASHBOARD_PORT/"
  done
fi
echo "    Backend     http://localhost:$BACKEND_PORT/api/health"
if [ "$WITH_ROBOT" = 1 ]; then
  echo "    Robot       localization, Nav2, patrol_node and rosbridge on this laptop (robot lines)"
elif [ -n "$ROBOT" ]; then
  echo "    Robot       $AISLE_GUARD_ROSBRIDGE_URL (the robot uploads photos to $AISLE_GUARD_PUBLIC_URL)"
else
  echo "    Robot       mock robot on ws://localhost:$ROSBRIDGE_PORT$([ "$DOCK_OFF" = 1 ] && echo ', dock marked off')"
fi
echo "    ${DIM}Ctrl-C stops everything.${RESET}"
echo

if [ "$OPEN_BROWSER" = 1 ]; then
  if command -v open >/dev/null 2>&1; then open "$DASHBOARD_URL"
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$DASHBOARD_URL" >/dev/null 2>&1 || true
  fi
fi

# Stay up while every service is up; if one exits, say which and stop the rest.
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
