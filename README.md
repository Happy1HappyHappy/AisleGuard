# Aisle Guard

CS5335 final project — Yu-Jing Wei, Claire Liu, Hana Feng.

## How to start

Put the robot on its dock. From the repo root, in two terminals:

```bash
scripts/robot.sh                     # 1: ROS: localization, Nav2, patrol_node, rosbridge
scripts/start.sh --robot localhost   # 2: backend (:8000) and dashboard (http://localhost:5173)
```

Start terminal 2 once terminal 1 prints `Robot side is running`, then wait about 30 s
before starting a run in the dashboard. Ctrl-C stops what a terminal started.

Aisle Guard automates the inspection of emergency exits and other places that must stay
clear. A TurtleBot 4 patrols a fixed set of viewing poses, checks whether anything is
inside each **safe area** with its LiDAR and OAK-D depth camera, reports obstructions with
a photo, and returns to its dock. Staff use a web dashboard to annotate the map, start
patrols and review alerts.

```
Dashboard (React)  ──REST + WebSocket──>  Backend (FastAPI)  ──rosbridge──>  ROS 2: patrol_node
                                              ^                               ├─ Nav2 + dock
                                              └──── HTTP: events, photos ─────┤─ LiDAR check
                                                                              └─ visual check (depth)
```

The contract between the parts (topics, JSON, REST, WebSocket) is in
[docs/interfaces.md](docs/interfaces.md). Each part can be developed and tested on its own
against that file.

## Repository layout

| Path | What it is |
|---|---|
| `backend/` | FastAPI server: Maps object, coordinate transfer, viewing-pose search, patrol runs, events, metrics |
| `frontend/` | React + Vite dashboard |
| `ros2_ws/src/aisle_guard/` | ROS 2 package (Jazzy, also Humble): `patrol_node`, LiDAR check, visual check |
| `tools/` | `mock_robot.py` (fake rosbridge + robot), `make_demo_map.py`, `make_demo_plan.py` (CAD plan of the demo building), `map_to_dxf.py` (trace a map's walls into a CAD plan), `add_map_obstacles.py` (draw glass walls into a map), `eval_metrics.py` |
| `docs/interfaces.md` | interface contract |

## Quick start without a robot

Everything below runs on a laptop (macOS or Linux). `tools/mock_robot.py` speaks the
rosbridge protocol and behaves like `patrol_node`, so the backend runs exactly the code
it runs with the real robot.

One command starts the backend, the dashboard and the mock robot in one terminal, with
each line tagged by its service (the first run also creates `.venv` and installs the
packages). Ctrl-C stops all of them:

```bash
scripts/start.sh                 # opens http://localhost:5173
```

```bash
scripts/start.sh --dock-off      # the mock's dock is marked off: try the dock check
```

`scripts/start.sh --help` lists the options (`--lan` to reach the dashboard from other
devices, `--no-open`, and `--` to pass options to the mock robot). To run the parts by
hand instead:

```bash
python3.11 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
.venv/bin/python tools/make_demo_map.py          # writes tools/demo_map/demo.{pgm,yaml}
```

Three terminals:

```bash
.venv/bin/python -m uvicorn --app-dir backend app.main:app --host 0.0.0.0 --port 8000
```

```bash
.venv/bin/python tools/mock_robot.py --obstruct 0.4
```

```bash
cd frontend && npm install && npm run dev        # http://localhost:5173
```

Then in the dashboard:

1. In **Maps and checkpoints**, upload `tools/demo_map/demo.yaml` + `demo.pgm` with **New map**.
2. **Set dock** (for the demo map: x = 0.45, y = 1.0, facing the left wall).
3. **Draw clear zone** for each safe area. Each one gets a viewing pose automatically; drag or rotate it to adjust.
4. In **Patrols**, start a **Setup run** once to capture reference photos while the areas are clear.
5. **Start patrol**. Obstructions show up under **Incidents** with the new photo next to the reference.
   In **Patrols**, each checkpoint result has **What the robot saw**: the camera photo
   taken there (clear checkpoints too) and a top view of the LiDAR scan, with the points
   that landed inside the zone in orange.

### Floor plan layer

A CAD drawing (ASCII `.dxf`) or an image (`.png`, `.jpg`, `.svg`) can be shown over a map,
so the dock, zones and viewing poses can be placed against a drawing you trust. Only
people see it; the robot keeps using the SLAM map. In **Maps and checkpoints**, use
**Upload floor plan**, then align it by hand: drag it, turn it with the round handle, type
exact numbers, or **Match points** (click a corner on the plan, then the same corner on the
map; two pairs place it). A DXF keeps its own scale from its units. Once aligned, the dock
can be set by typing its position in drawing coordinates.

```bash
.venv/bin/python tools/make_demo_plan.py      # tools/demo_map/demo_plan.dxf, for the demo map
.venv/bin/python tools/map_to_dxf.py maps/floor_slam.pgm --yaml maps/floor.yaml --extra maps/floor_extra.yaml --out maps/floor_walls.dxf --preview walls.png
```

`map_to_dxf.py` traces the walls of a SLAM map into a clean DXF (furniture and other
obstacles inside the room are left out). It is handy when there is no drawing, but it
inherits the map's errors, so it is a readable plan rather than an independent reference.
`maps/floor_walls.dxf` is the patrol floor traced this way; it is in the map frame, so on
that map it lines up with scale 0.001, rotation 0 and offset 0. Trace from the `.pgm` and
`.yaml`, not a screenshot: a screenshot's zoom can't be read from the picture (pass
`--cell-px` if you must).
Glass walls and doors are invisible to the LiDAR, so SLAM leaves them out of the map and
Nav2 would plan straight through them. Draw them in `maps/floor_extra.yaml` (map-frame
meters; the lab's glass door is there). `--extra` adds them to the CAD on their own layer,
and `tools/add_map_obstacles.py` draws them into the robot's map as 15 cm walls:

```bash
.venv/bin/python tools/add_map_obstacles.py --yaml maps/floor.yaml --image maps/floor_slam.pgm --extra maps/floor_extra.yaml --out maps/floor.pgm
```

`maps/floor_slam.pgm` is the untouched SLAM output and `maps/floor.pgm` the edited map
the robot and the dashboard use (`floor.yaml` is the same for both). After editing the
map, copy both files to the robot and upload the map again in the dashboard; zones belong
to a map, so they are drawn on the new one.

### Dock check

The dock pose is marked by hand, so before leaving the dock the robot matches its LiDAR
against the map around that pose (±0.5 m, ±20°). Slightly off: it uses the pose it
measured and the dashboard offers to save it. Too far off: it stays on the dock and the
run fails with an explanation. Try it without a robot:

```bash
.venv/bin/python tools/mock_robot.py --true-dock 0.65,1.1,175   # where the dock really is
```

`npm run build` writes `frontend/dist/`; when it exists the backend also serves the
dashboard at http://localhost:8000.

## Running on the TurtleBot 4

The ROS side is tested on Ubuntu 24.04 + ROS 2 Jazzy with the TurtleBot 4 packages; it
also runs on Ubuntu 22.04 + Humble. `scripts/robot.sh` uses whichever is installed
(Jazzy first; `ROS_SETUP=/opt/ros/<distro>/setup.bash` to choose). On Jazzy, `/cmd_vel`
takes `TwistStamped`, so drive by hand with
`teleop_twist_keyboard --ros-args -p stamped:=true`.

### 1. Build the map (once)

Drive the robot by hand while SLAM Toolbox builds the map, then save it:

```bash
ros2 launch turtlebot4_navigation slam.launch.py
ros2 run teleop_twist_keyboard teleop_twist_keyboard   # Jazzy: add --ros-args -p stamped:=true
ros2 run nav2_map_server map_saver_cli -f maps/floor --ros-args -p map_subscribe_transient_local:=true
```

Run these from the repo root so the map lands in `maps/` (the scripts load
`maps/floor.yaml` by default). Upload `maps/floor.yaml` and `maps/floor.pgm` in the dashboard, set the dock pose
(where the robot sits when docked, arrow pointing at the dock), and draw the safe areas.

### 2. Build the package

```bash
cd ros2_ws
rosdep install --from-paths src -y --ignore-src
colcon build --symlink-install
source install/setup.bash
```

### 3. Start everything

Put the robot on its dock first.

**Option A: everything on the laptop, one terminal.** Use this when the laptop runs ROS
(the robot only provides its sensors and base over the network):

```bash
scripts/start.sh --with-robot          # localization, Nav2, patrol_node, rosbridge, backend, dashboard
scripts/start.sh --with-robot --rviz   # the same, plus RViz
```

`--map maps/<name>.yaml` picks another map (default `maps/floor.yaml`). Output from each
program is prefixed with its name, and Ctrl-C stops everything (the ROS nodes get a few
seconds to shut down).

**Option B: the ROS side and the dashboard in separate terminals.** Start the ROS side
(on the robot / ROS machine, or on the laptop) with `scripts/robot.sh`: localization with
the map, Nav2 and `patrol_node` + rosbridge. Nav2 starts once AMCL is active; it only
becomes active itself after AMCL has a pose, which `patrol_node` sets from the dock pose at
the start of a run, so the script doesn't wait for it. Ctrl-C stops them all (`--map` for
another map, `--build` to `colcon build` first, `--no-nav` if Nav2 is already running,
`--nav2-params` for other Nav2 parameters, `--rviz` to open RViz).

```bash
scripts/robot.sh
```

On the laptop, start the backend and the dashboard pointed at the robot. The script works
out the laptop address the robot uploads photos to (`--public-url` to set it yourself):

```bash
scripts/start.sh --robot <robot-ip>
scripts/start.sh --robot localhost     # when scripts/robot.sh runs on this laptop
```

**Initial pose.** Nav2 finishes starting only once localization knows where the robot is.
With the robot docked and a dock pose set in the dashboard, starting a run is enough:
`patrol_node` checks the dock with the LiDAR and sets the initial pose from it. Otherwise,
set it in RViz with **2D Pose Estimate**. `ros2 lifecycle get /bt_navigator` prints
`active` once Nav2 is ready.

Nav2 runs with `ros2_ws/src/aisle_guard/config/nav2.yaml`, a copy of TurtleBot 4's
`nav2.yaml` with `inflation_radius` lowered from 0.45 m to 0.25 m so it can plan between
table and chair legs, and the global costmap waiting for AMCL's pose as long as it takes
(it gave up after 60 s, and then Nav2 aborted its bringup). The robot also only drives
forward: MPPI `vx_min` and the velocity smoother's minimum are 0, and `bt_navigator` uses
`behavior_trees/navigate_to_pose_forward_only.xml`, Nav2's default tree without the BackUp
recovery. The Create 3 has no cliff sensors at the back and stops backing up after a short
distance (a `BACKUP_LIMIT` hazard); MPPI used to reverse toward the pre-dock pose behind the
robot, which then stood still until the return timed out. The changes are listed at the
top of that file. After changing the behavior tree, run `colcon build` (Nav2 reads it from
the installed package).

`robot.sh` also starts a Fast DDS discovery server on the laptop (127.0.0.1:11888) and
adds it to `ROS_DISCOVERY_SERVER` next to the robot's. With the robot's server only, even
two nodes on the laptop found each other through the robot over Wi-Fi; service replies
were then dropped ("failed to send response ... (timeout)") and lifecycle bringups hung
or aborted. Nav2 is started with `autostart:=false` and brought up by a lifecycle manager
of its own with bonds off (Nav2's own drops a node whose heartbeat is 4 s late). If a
bringup still stalls, `robot.sh` brings the Nav2 nodes up by hand 20 s after AMCL has a
pose. `LOCAL_DISCOVERY=0 scripts/robot.sh` turns the local server off. To query the
nodes from another terminal, use the same list:
`export ROS_DISCOVERY_SERVER="127.0.0.1:11888;;;;;;;;10.245.131.96:11811"`.

When ROS runs on the laptop, everything `patrol_node` subscribes to crosses Wi-Fi, and
with the TurtleBot 4 discovery server even the laptop's own nodes find each other through
the robot. Raw camera images streamed all the time (~7 MB/s) saturated the link: ping to
the robot went from ~6 ms to ~200 ms with lost packets, and service replies got lost, so
AMCL and Nav2 looked stuck. `patrol_node` therefore subscribes to the images only while it
is at a checkpoint (`camera_on_demand` in `config/patrol_params.yaml`; set it to false
when `patrol_node` runs on the robot). Wait about 30 s after `robot.sh` says the robot side
is running before starting a run, so discovery has finished.

`patrol_node` logs a `health [...]` line when a run starts, before driving to each
checkpoint, before and after each photo, before returning to the dock, every 10 s while
driving, and when a goal fails or Nav2 never comes up: the rate and age of `/scan`, `/odom`,
`/dock_status` and the camera topics, the age of the latest `odom->base_link` / `map->odom`
TF, the Wi-Fi rx/tx rate, the laptop load, the robot's map pose, the mean `/cmd_vel` against
how far the robot really moved, and the Create 3 hazards from `/hazard_detection`. When
something is off it is logged as a warning ending in `PROBLEMS: ...`, for example
`odom: 0.0 Hz` (the Create 3 stopped publishing), `tf odom->base_link: latest is 1.40 s old`
(the robot's TF arrives late), `wlo1 receiving 6.8 MB/s` (the link is full),
`hazard BACKUP_LIMIT` (the Create 3 refuses to drive further backward) or
`commanded vx -0.20 m/s but moved 0.01 m` (Nav2 drives, the robot doesn't move). Find them with
`grep "health \[" ~/.ros/log/python3_*.log`. The `health_*` parameters in
`config/patrol_params.yaml` set the thresholds; `health_log: false` turns it off.

By hand, the robot side is:

```bash
ros2 launch turtlebot4_navigation localization.launch.py map:=$PWD/maps/floor.yaml
ros2 launch turtlebot4_navigation nav2.launch.py params_file:=ros2_ws/src/aisle_guard/config/nav2.yaml
ros2 launch turtlebot4_viz view_navigation.launch.py   # RViz, optional
ros2 launch aisle_guard aisle_guard.launch.py rosbridge:=true
```

and on the laptop, point the backend at rosbridge and tell the robot how to reach the
backend:

```bash
export AISLE_GUARD_ROSBRIDGE_URL=ws://<robot-ip>:9090
export AISLE_GUARD_PUBLIC_URL=http://<laptop-ip>:8000
.venv/bin/python -m uvicorn --app-dir backend app.main:app --host 0.0.0.0 --port 8000
```

Check the camera topics before the first run (`ros2 topic list`): TurtleBot 4's OAK-D
may only publish RGB by default, and depth needs its pipeline enabled. Topic names, frames
and every detection threshold are in `ros2_ws/src/aisle_guard/config/patrol_params.yaml`.
The dock check (`dock_check_*`) needs the map on `/map` and the laser's TF; without them it
is skipped and the marked dock pose is used as before.

At the start of a run `patrol_node` waits up to `nav2_wait_timeout` (90 s) for AMCL to have a
pose and for Nav2 to be active. **Stop and return to dock** works during that wait; a robot
that hasn't left the dock stays on it. If the wait runs out, the run fails with the step it
was stuck on (for example "waiting for AMCL to have a pose": check `ros2 topic hz /odom`).

## Evaluation

After each trial, record the ground truth for each checkpoint result on the Patrols page
(obstructed or not, the measured object position, whether a person walked by). The
dashboard's metrics panel and `tools/eval_metrics.py` compute the proposal's metrics:

| Metric | Target |
|---|---|
| Detection rate | ≥ 90% |
| False alarm rate (includes people walking by) | ≤ 10% |
| Location error | < 0.3 m |
| Checkpoint reach rate and docking success over 10 patrols | ≥ 90% |

```bash
.venv/bin/python tools/eval_metrics.py --map 1 --csv results.csv
```

## Tests

```bash
.venv/bin/python -m pytest backend/tests -q                  # backend
.venv/bin/python -m pytest ros2_ws/src/aisle_guard/test -q   # LiDAR / visual check logic (no ROS needed)
cd frontend && npx vitest run                                # pixel <-> map conversion
```

## Backend settings

| Variable | Default | Meaning |
|---|---|---|
| `AISLE_GUARD_ROSBRIDGE_URL` | `ws://localhost:9090` | rosbridge_server websocket |
| `AISLE_GUARD_PUBLIC_URL` | unset | backend URL sent to the robot in the start command |
| `AISLE_GUARD_DATA_DIR` | `backend/data` | SQLite database, maps, photos |
| `AISLE_GUARD_ROSBRIDGE_ENABLED` | `1` | set to `0` to run without any robot connection |
| `AISLE_GUARD_PENDING_TIMEOUT` | `30` | seconds to wait for the robot to accept a run |
| `AISLE_GUARD_COMMAND_RESEND` | `2` | resend the start command this often until the robot answers |

## Who owns what

See the table at the end of [docs/interfaces.md](docs/interfaces.md).
