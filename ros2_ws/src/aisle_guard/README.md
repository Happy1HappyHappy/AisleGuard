# aisle_guard (ROS 2 Jazzy / Humble, TurtleBot 4)

Robot side of Aisle Guard. `patrol_node` receives a patrol from the backend over rosbridge,
drives to each viewing pose with Nav2, checks the safe area with LiDAR and the OAK-D depth
camera, uploads photos of obstructions over HTTP, publishes progress on `/patrol/status`,
and docks. The message formats are in `docs/interfaces.md` at the project root.

| File | What it does | ROS? |
|---|---|---|
| `aisle_guard/patrol_node.py` | node, run state machine, Nav2 + docking, sensor callbacks | yes |
| `aisle_guard/commands.py` | parse `/patrol/command`, build `/patrol/status` | no |
| `aisle_guard/area_mask.py` | effective area P′ (polygon eroded by the margin, minus `/map` walls) | no |
| `aisle_guard/lidar_check.py` | scan → points in P′, clustering, sliding-window filter | no |
| `aisle_guard/visual_check.py` | depth decode, flying pixels, RANSAC floor, voxels, photo overlay, JPEG | no |
| `aisle_guard/backend_client.py` | HTTP uploads with retries (never raises) | no |
| `config/patrol_params.yaml` | every tunable (thresholds, topics, frames) | |

## Build and run

```bash
cd ros2_ws
rosdep install --from-paths src --ignore-src -y
colcon build --packages-select aisle_guard
source install/setup.bash

# Nav2 with the saved map must already be running, e.g.
#   ros2 launch turtlebot4_navigation localization.launch.py map:=/path/map.yaml
#   ros2 launch turtlebot4_navigation nav2.launch.py
ros2 launch aisle_guard aisle_guard.launch.py               # patrol_node + rosbridge (9090)
ros2 launch aisle_guard aisle_guard.launch.py rosbridge:=false
```

Set `backend_url` in `config/patrol_params.yaml` (or let the backend send it in the start
command) to an address the robot can reach, not `localhost` if the backend runs elsewhere.

Manual test without the backend:

```bash
ros2 topic echo /patrol/status
ros2 topic pub --once /patrol/command std_msgs/msg/String "{data: '{\"cmd\":\"cancel\"}'}"
```

## Tests

The pure-logic modules are tested without ROS (synthetic scans and depth images):

```bash
python3 -m pytest src/aisle_guard/test -q
```

## Check on the robot before the first real patrol

1. `ros2 topic list`: scan, RGB, depth and camera_info topic names (namespace prefix?).
   Update the topics in `config/patrol_params.yaml`.
2. Depth: the TurtleBot 4 OAK-D may publish RGB only by default. Enable a depth pipeline,
   check `ros2 topic hz` on the depth topic, and lower resolution/rate if needed, or set
   `depth_enabled: false` to run with LiDAR only.
3. Depth encoding is `16UC1` (mm) or `32FC1` (m); the frame_id must have a TF to `map`.
4. TF: `ros2 run tf2_ros tf2_echo map <laser frame>` and `... map <camera optical frame>`.
   If results show `lidar_tf_failures`, sync the robot and laptop clocks (chrony) or set
   `tf_fallback_to_latest: true`.
5. Docking: `TurtleBot4Navigator` uses the `dock_status`, `dock` and `undock` names
   relative to its namespace; a namespaced robot may need remapping.
6. `dock_pose` from the dashboard must be the docked pose facing the dock; check that the
   pre-dock pose (`predock_distance` = 0.6 m in front) is free space.
7. Start the robot docked (it then sets the initial pose from `dock_pose`), or set the
   initial pose in RViz first; otherwise the run fails with "robot is not localized".
8. Read the `health [...]` lines in the patrol_node log (before driving, before / after
   each photo, while driving): warnings end in `PROBLEMS: ...` and name the topic, TF or
   link that is late. Thresholds are the `health_*` parameters.
9. Tune with the evaluation runs: `default_margin`, `lidar_min_points`, `window_s`,
   `occupied_ratio`, `h_min`, `depth_min_voxels`.
