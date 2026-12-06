# Aisle Guard — Interface Contract

This file is the contract between the three parts of Aisle Guard. Each part can be
built and tested on its own as long as it follows this file.

```
Dashboard (React)  ──REST + WebSocket──>  Backend (FastAPI)  ──rosbridge──>  ROS 2 (patrol_node)
                                              ^                                   │
                                              └──────── HTTP (events, photos) ────┘
```

Conventions used everywhere:

- All positions are in the **map frame**, in **meters**. Angles (`yaw`) are in **radians**,
  counter-clockwise from +x.
- `Pose2D` = `{"x": float, "y": float, "yaw": float}`.
- A polygon is a list of `[x, y]` vertices in map-frame meters, not closed (the first
  vertex is not repeated), at least 3 vertices.
- Timestamps are Unix seconds (float) in ROS messages and ISO-8601 strings in REST responses.

---

## 1. ROS topics (through rosbridge)

Both topics use `std_msgs/msg/String`. The `data` field holds a JSON document.
We use JSON strings instead of custom message types so rosbridge does not need an
extra interface package on either side. The backend validates every message with
pydantic; the robot side validates the fields it reads.

### 1.1 `/patrol/command` — backend → robot

Start a run:

```json
{
  "cmd": "start",
  "run_id": 12,
  "mode": "patrol",
  "map_id": 1,
  "backend_url": "http://192.168.1.10:8000",
  "dock_pose": {"x": 0.0, "y": 0.0, "yaw": 0.0},
  "checkpoints": [
    {
      "id": 3,
      "order": 0,
      "pose": {"x": 1.2, "y": -0.4, "yaw": 1.57},
      "area": {
        "id": 5,
        "name": "Exit A",
        "polygon": [[1.0, 0.5], [2.0, 0.5], [2.0, 1.2], [1.0, 1.2]],
        "margin": 0.12
      }
    }
  ]
}
```

The backend resends the same start command every `AISLE_GUARD_COMMAND_RESEND` seconds
until the first `/patrol/status` for that run arrives (a command published before
rosbridge and `patrol_node` have discovered each other is lost). The robot starts each
`run_id` once and ignores repeats.

- `mode`: `"patrol"` (detect obstructions) or `"setup"` (only capture a reference photo
  at every checkpoint, no detection).
- `dock_pose`: the robot pose **while docked** (robot facing the dock). The robot uses it
  as the initial pose when it starts docked, and drives to a pre-dock pose in front of it
  before calling the dock action.
- `checkpoints` are already sorted by `order`.
- `backend_url` is optional; when missing the robot uses its own `backend_url` parameter.

Cancel the current run:

```json
{"cmd": "cancel", "run_id": 12}
```

On cancel the robot stops the current goal, drives back to the dock and reports
`state: "cancelled"`. A cancel works at any point of the run, including while it waits for
Nav2 in `starting`. If the robot has not left the dock yet it stays there
(`message: "cancelled before leaving the dock"`, `detail.docked: true`). A cancel for a run
the robot is not executing (e.g. `patrol_node` restarted mid-run) is answered with
`state: "cancelled"` for that `run_id`, so the backend doesn't wait for it forever.

### 1.2 `/patrol/status` — robot → backend

Published on every state change and once per finished checkpoint.

```json
{
  "run_id": 12,
  "state": "observing",
  "checkpoint_id": 3,
  "index": 0,
  "total": 4,
  "result": null,
  "detail": {},
  "message": "",
  "stamp": 1733070000.12
}
```

- `state` is one of:
  `starting`, `undocking`, `navigating`, `observing`, `returning`, `docking`,
  `done`, `failed`, `cancelled`.
  `done`, `failed` and `cancelled` are terminal: the run is over.
- `checkpoint_id` / `index` refer to the checkpoint the robot is working on, or `null`.
- `result` is `null` except on the message that finishes a checkpoint. Values:
  - patrol mode: `"clear"`, `"obstructed"`, `"unreachable"`, `"error"`
  - setup mode: `"captured"`, `"unreachable"`, `"error"`
- `detail` for a finished checkpoint (all keys optional):

  ```json
  {
    "lidar_points": 14,
    "lidar_ratio": 0.93,
    "depth_voxels": 0,
    "depth_ratio": 0.0,
    "detected_by": "lidar",
    "location": {"x": 1.52, "y": 0.81},
    "observe_s": 3.2,
    "floor_fit": "ransac"
  }
  ```

  `detected_by` is `"lidar"`, `"depth"`, `"both"` or `null`.
  `floor_fit` is `"ransac"`, `"map_z"` (fallback) or `"disabled"`; it is missing when depth
  is enabled but no depth frame arrived.
  The robot also sends `lidar_frames`, `depth_frames` and, when TF lookups failed,
  `lidar_tf_failures` / `depth_tf_failures`. Receivers must keep unknown keys.
  For the dashboard's "What the robot saw" view it also sends `scan` (the last LiDAR
  frame, map frame, `[[x, y], ...]`, at most `report_scan_points`, rounded to 1 cm),
  `scan_inside` (the in-zone points of the frame that had the most of them) and
  `robot_pose` (`{x, y, yaw}`, where the robot really was while observing).
  If no LiDAR frame was processed during the observation, the result is `"error"` (never a
  silent `"clear"`).
- A `start` received while another run is active is answered with `state: "failed"` under
  the new `run_id`.
- **Waiting for Nav2.** After setting the initial pose, the robot waits for AMCL to be
  active, for AMCL to have a pose, then for `bt_navigator` to be active. Each step it waits
  on is announced on a `starting` message, e.g. `message: "waiting for AMCL to have a pose"`.
  If they are not all done within `nav2_wait_timeout` (90 s), the run ends with
  `state: "failed"` and a message naming the step and what to check; a robot still on the
  dock does not move.
- On the terminal message, `detail` may include `{"docked": true}`; the backend stores it
  for the docking success metric.
- **Dock check.** When the robot starts docked, it first matches its LiDAR scan against the
  map at `dock_pose`, searching ±0.5 m / ±20° around it (`dock_check_*` parameters). It
  reports the outcome as `detail.dock_check` on a second `starting` message and again on
  the terminal message:

  ```json
  {
    "status": "corrected",
    "marked": {"x": 0.45, "y": 1.0, "yaw": 3.1416},
    "measured": {"x": 0.62, "y": 1.11, "yaw": 3.05},
    "offset_m": 0.203,
    "offset_deg": 5.2,
    "match": 0.93,
    "match_at_marked": 0.41,
    "points": 360,
    "message": "the marked dock is 0.20 m and 5.2° from where the robot really is; ..."
  }
  ```

  - `"ok"`: the scan fits within 0.10 m / 5° of `dock_pose`. The robot localizes at
    `measured`.
  - `"corrected"`: the best fit is further away but inside the search window. The robot
    localizes at `measured`, also uses it to dock at the end of the run, and the dashboard
    offers to save it as the map's dock pose.
  - `"failed"`: nothing in the window fits (or two different places fit equally well).
    The robot **does not undock**. The run ends `failed` with `detail.docked: true` and a
    `message` starting with `did not leave the dock:`. `measured` and the offsets are `null`.

  `match` is the share of scan points within 10 cm of a map wall at `measured`, and
  `match_at_marked` the same at `dock_pose`. Without a map, a scan or the laser's TF, the
  check is skipped and no `dock_check` is sent.

The backend records results from this topic; the robot does **not** need to send results
over HTTP. Only photos go over HTTP.

---

## 2. HTTP endpoints the robot calls

Base URL: `backend_url`. All are `multipart/form-data`.

### `POST /api/events` — report an obstruction

| field   | type             | content |
|---------|------------------|---------|
| `meta`  | text (JSON)      | see below |
| `photo` | file, image/jpeg | RGB photo with the safe area drawn on it (optional but expected) |

```json
{
  "run_id": 12,
  "checkpoint_id": 3,
  "area_id": 5,
  "location": {"x": 1.52, "y": 0.81},
  "detected_by": "lidar",
  "lidar_points": 14,
  "depth_voxels": 0,
  "duration_s": 3.2,
  "stamp": 1733070003.4
}
```

Response `201` with the stored event (see §3.6). The backend pushes an `alert` over the
dashboard WebSocket.

### `POST /api/checkpoints/{checkpoint_id}/reference_photo` — setup run

| field    | type             |
|----------|------------------|
| `photo`  | file, image/jpeg |
| `run_id` | text, optional   |

Response `200` with the updated checkpoint.

### `POST /api/runs/{run_id}/checkpoints/{checkpoint_id}/photo` — photo at a checkpoint

The camera photo (zone drawn in) taken while observing, for every result except
`unreachable`, before the result is published. Field `photo` (image/jpeg). Response `201`
`{"photo_url": "/api/runs/12/checkpoints/3/photo"}`; `404` for an unknown run. A second
upload for the same run and checkpoint replaces the first.

---

## 3. REST API for the dashboard

Errors use FastAPI's default shape: `{"detail": "message"}` with a 4xx/5xx status.

### 3.1 Health

`GET /api/health` → `{"status": "ok", "rosbridge": {"connected": true, "url": "ws://..."}}`

### 3.2 Maps

| method & path | body | response |
|---|---|---|
| `POST /api/maps` | multipart: `name` (text), `yaml` (file), `image` (file, .pgm/.png) | `MapMeta` (201) |
| `GET /api/maps` | | `MapMeta[]` |
| `GET /api/maps/{map_id}` | | `MapMeta` |
| `GET /api/maps/{map_id}/image` | | PNG of the map, same pixel size as the original |
| `PUT /api/maps/{map_id}/dock_pose` | `Pose2D` | `MapMeta` |
| `DELETE /api/maps/{map_id}` | | 204 |

```json
MapMeta = {
  "id": 1,
  "name": "4th floor",
  "resolution": 0.05,
  "origin": [-10.0, -5.0, 0.0],
  "width": 400,
  "height": 300,
  "image_url": "/api/maps/1/image",
  "dock_pose": {"x": 0.0, "y": 0.0, "yaw": 0.0},
  "created_at": "2026-12-01T13:00:00"
}
```

`dock_pose` is `null` until the user sets it.

**Pixel ↔ map conversion** (frontend and backend must use the same formula).
`(u, v)` is a continuous image coordinate: `(0, 0)` is the top-left corner of the image,
`u` grows right, `v` grows down. `origin = [ox, oy, oyaw]`, `res` = resolution,
`H` = image height in pixels.

```
mx = u * res
my = (H - v) * res
x  = ox + cos(oyaw) * mx - sin(oyaw) * my
y  = oy + sin(oyaw) * mx + cos(oyaw) * my
```

The center of pixel column `i`, row `j` is `(u, v) = (i + 0.5, j + 0.5)`.
A map-frame yaw `θ` is drawn on the image as the screen angle `oyaw − θ`
(the direction is first rotated into the image's own axes by `−oyaw`, then negated
because the image `v` axis points down).

### 3.3 Safe areas

| method & path | body | response |
|---|---|---|
| `GET /api/maps/{map_id}/areas` | | `SafeArea[]` |
| `POST /api/maps/{map_id}/areas` | `{"name": str, "polygon": [[x,y],...], "margin"?: float}` | `SafeArea` (201) |
| `PUT /api/areas/{area_id}` | any of `name`, `polygon`, `margin` | `SafeArea` |
| `DELETE /api/areas/{area_id}` | | 204 (also deletes its checkpoint) |

```json
SafeArea = {
  "id": 5,
  "map_id": 1,
  "name": "Exit A",
  "polygon": [[1.0, 0.5], [2.0, 0.5], [2.0, 1.2], [1.0, 1.2]],
  "margin": 0.12,
  "checkpoint": Checkpoint
}
```

Creating an area, or changing its polygon, automatically (re)computes its checkpoint.
`checkpoint.pose` is `null` when no valid viewing pose was found; `checkpoint.diagnostics`
then explains why.

### 3.4 Checkpoints (viewing poses)

Every safe area has exactly one checkpoint.

| method & path | body | response |
|---|---|---|
| `GET /api/maps/{map_id}/checkpoints` | | `Checkpoint[]` sorted by `order` |
| `PUT /api/checkpoints/{id}` | `{"pose": Pose2D}` | `Checkpoint` (sets `manual: true`, re-evaluates) |
| `POST /api/checkpoints/{id}/auto` | | `Checkpoint` (recomputes automatically, `manual: false`) |
| `POST /api/maps/{map_id}/evaluate_pose` | `{"area_id": int, "pose": Pose2D}` | `PoseDiagnostics` (nothing saved; for live drag feedback) |
| `PUT /api/maps/{map_id}/checkpoint_order` | `{"ids": [3, 7, 4]}` | `Checkpoint[]` |
| `POST /api/maps/{map_id}/checkpoint_order/auto` | | `Checkpoint[]` (nearest-neighbor by path length from the dock) |
| `GET /api/checkpoints/{id}/reference_photo` | | JPEG, 404 if none |
| `GET /api/maps/{map_id}/route` | | `PatrolRoute` (estimated route around obstacles, for display) |

```json
Checkpoint = {
  "id": 3,
  "map_id": 1,
  "area_id": 5,
  "pose": {"x": 1.2, "y": -0.4, "yaw": 1.57},
  "order": 0,
  "manual": false,
  "diagnostics": PoseDiagnostics,
  "reference_photo_url": "/api/checkpoints/3/reference_photo"
}

PoseDiagnostics = {
  "ok": true,
  "score": 2.71,
  "visible_fraction": 0.97,
  "near_dist": 0.85,
  "far_dist": 1.9,
  "clearance": 0.42,
  "fov_used_deg": 48.0,
  "reachable": true,
  "reasons": []
}
```

`reference_photo_url` is `null` until a setup run uploaded a photo.

`PatrolRoute` is the patrol drawn through the map, dock → checkpoints in `order` → dock:

```json
PatrolRoute = {
  "map_id": 1,
  "legs": [
    {"from_checkpoint": null, "to_checkpoint": 3, "points": [[0.45, 1.0], [0.9, 1.1], ...],
     "length_m": 4.2, "reachable": true}
  ],
  "total_m": 11.7
}
```

`null` in `from_checkpoint` / `to_checkpoint` is the dock (legs start and end at the dock
pose and pass the pre-dock pose). Paths go through cells with room for the robot
(`robot_radius`) and, like Nav2's inflation, prefer staying 0.45 m off obstacles. With no
path, `reachable` is false, `length_m` null and `points` the straight line; `total_m` is
null if any leg has no path. Nav2 plans its own path, so this is an estimate. Without a
dock pose, legs only join the checkpoints; with no checkpoints, `legs` is empty.
`reasons` lists human-readable problems, e.g.
`"too close to an obstacle (clearance 0.21 m < 0.28 m)"`.

### 3.5 Patrol runs

| method & path | body | response |
|---|---|---|
| `POST /api/runs` | `{"map_id": int, "mode": "patrol" \| "setup"}` | `Run` (201) |
| `GET /api/runs?map_id=` | | `Run[]`, newest first |
| `GET /api/runs/{run_id}` | | `Run` with `results` |
| `POST /api/runs/{run_id}/cancel` | | `Run` |
| `GET /api/runs/{run_id}/checkpoints/{checkpoint_id}/photo` | | JPEG, 404 if none |

`POST /api/runs` returns `409` if another run is still active, `400` if the map has no
dock pose or no checkpoint with a pose, and `503` if rosbridge is not connected.

```json
Run = {
  "id": 12,
  "map_id": 1,
  "mode": "patrol",
  "state": "navigating",
  "checkpoint_id": 3,
  "index": 0,
  "total": 4,
  "message": "",
  "docked": null,
  "dock_check": null,
  "started_at": "2026-12-01T13:00:00",
  "ended_at": null,
  "results": [CheckpointResult]
}

CheckpointResult = {
  "id": 40,
  "run_id": 12,
  "checkpoint_id": 3,
  "area_id": 5,
  "area_name": "Exit A",
  "result": "obstructed",
  "detail": {...},
  "created_at": "...",
  "ground_truth": {"obstructed": true, "x": 1.5, "y": 0.8, "note": "box"},
  "photo_url": "/api/runs/12/checkpoints/3/photo"
}
```

`photo_url` is the photo the robot took at that checkpoint in that run, or `null`.

Before the robot answers, a new run has `state: "pending"`. `dock_check` is the robot's
dock check for this run (§1.2), or `null` if it did not run one.

`ground_truth` is `null` until someone records it for evaluation:

`PUT /api/results/{result_id}/ground_truth` with
`{"obstructed": bool, "x"?: float, "y"?: float, "person_walking"?: bool, "note"?: str}`
→ `CheckpointResult`.

### 3.6 Events (obstruction alerts)

| method & path | response |
|---|---|
| `GET /api/events?map_id=&run_id=&unacked=true` | `Event[]`, newest first |
| `GET /api/events/{id}/photo` | JPEG |
| `POST /api/events/{id}/ack` | `Event` |

```json
Event = {
  "id": 7,
  "run_id": 12,
  "map_id": 1,
  "checkpoint_id": 3,
  "area_id": 5,
  "area_name": "Exit A",
  "location": {"x": 1.52, "y": 0.81},
  "detected_by": "lidar",
  "lidar_points": 14,
  "depth_voxels": 0,
  "duration_s": 3.2,
  "photo_url": "/api/events/7/photo",
  "reference_photo_url": "/api/checkpoints/3/reference_photo",
  "acknowledged": false,
  "created_at": "..."
}
```

### 3.7 Evaluation

`GET /api/metrics?map_id=` →

```json
{
  "detection_rate": {"value": 0.92, "hits": 23, "trials": 25, "target": 0.9},
  "false_alarm_rate": {"value": 0.04, "false_alarms": 1, "trials": 25, "target": 0.1},
  "location_error_m": {"mean": 0.12, "max": 0.27, "n": 23, "target": 0.3},
  "checkpoint_reach_rate": {"value": 0.97, "reached": 39, "total": 40, "target": 0.9},
  "dock_success_rate": {"value": 1.0, "docked": 10, "runs": 10, "target": 0.9}
}
```

Only patrol-mode results with `ground_truth` count toward detection, false alarm and
location error. Values are `null` when there is no data yet.

### 3.8 Floor plan layer

A human-readable drawing (CAD export or image) shown over a map so people can place the
dock, zones and viewing poses against it. The robot never uses it. One per map.

| method & path | body | response |
|---|---|---|
| `PUT /api/maps/{map_id}/floorplan` | multipart: `file` (.dxf ASCII, .png, .jpg or .svg, ≤ 25 MB) | `FloorPlan` (replaces any old one; `transform` resets to `null`) |
| `GET /api/maps/{map_id}/floorplan` | | `FloorPlan`, 404 if none |
| `PATCH /api/maps/{map_id}/floorplan` | any of `transform`, `opacity` | `FloorPlan` |
| `DELETE /api/maps/{map_id}/floorplan` | | 204 |
| `GET /api/maps/{map_id}/floorplan/file` | | the uploaded file |

```json
FloorPlan = {
  "map_id": 1,
  "filename": "ground-floor.dxf",
  "kind": "dxf",
  "file_url": "/api/maps/1/floorplan/file",
  "transform": {"scale": 0.001, "rotation": 1.5708, "tx": 2.4, "ty": -0.8},
  "opacity": 0.7,
  "created_at": "...",
  "updated_at": "..."
}
```

`kind` is `"dxf"` or `"image"`. Plan coordinates are DXF drawing units (y up), or image
pixels with y flipped to point up (column `u`, row `v` is the plan point `(u, -v)`).
`transform` maps a plan point `p` to the map frame:

```
map = scale · R(rotation) · p + (tx, ty)
```

`scale` is map meters per plan unit (0.001 for a DXF drawn in millimeters), `rotation` is
in radians. `transform` is `null` until someone aligns the plan in the dashboard.

---

## 4. Dashboard WebSocket

`GET /ws` (WebSocket). The server sends JSON messages; the client sends nothing.

```json
{"type": "bridge", "data": {"connected": true}}
{"type": "run",    "data": Run}
{"type": "status", "data": <raw /patrol/status JSON>}
{"type": "alert",  "data": Event}
```

`bridge` is sent once on connect and whenever the rosbridge connection changes.
`run` is sent whenever a run is created or changes state or gets a new result.

---

## 5. Who owns what

| Part | Path | Owner (from the design sketch) |
|---|---|---|
| Maps object (data model, get/set) | `backend/app/maps_object.py` | Claire |
| Backend API, notify | `backend/app/` | Claire |
| Coordinate transfer, viewing poses | `backend/app/coordinate_transfer.py`, `backend/app/viewing_pose.py` | unassigned |
| Nav2 / docking | `ros2_ws/src/aisle_guard/aisle_guard/patrol_node.py` (navigation parts) | Claire |
| patrol_node, LiDAR check | `ros2_ws/src/aisle_guard/aisle_guard/patrol_node.py`, `lidar_check.py` | Yu-Jing |
| Visual check | `ros2_ws/src/aisle_guard/aisle_guard/visual_check.py` | Yu-Jing |
| Dashboard | `frontend/` | unassigned |
