"""Contract test across the two Python halves of docs/interfaces.md §1.

The backend's start command must parse with the robot's parser, and the robot's status
messages must be accepted by the backend. Uses the ROS package's pure-logic modules,
which import no ROS code.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

ROS_PKG = Path(__file__).resolve().parents[2] / "ros2_ws" / "src" / "aisle_guard"
sys.path.insert(0, str(ROS_PKG))

from aisle_guard import commands  # noqa: E402

from app.maps_object import Pose2D  # noqa: E402
from app.viewing_pose import ViewingParams, predock_pose  # noqa: E402
from test_api import DOCK, EXIT_AREA, SIDE_AREA, send_status, setup, upload_map  # noqa: E402,F401


def test_start_command_parses_on_robot_and_status_flows_back(setup):  # noqa: F811
    client, bridge, app = setup
    meta = upload_map(client)
    for name, poly in (("Exit A", EXIT_AREA), ("Side door", SIDE_AREA)):
        client.post(f"/api/maps/{meta['id']}/areas", json={"name": name, "polygon": poly})
    client.put(f"/api/maps/{meta['id']}/dock_pose", json=DOCK)
    run = client.post("/api/runs", json={"map_id": meta["id"], "mode": "patrol"}).json()

    ctx = commands.parse_start_command(bridge.sent[-1])
    expected = client.get(f"/api/maps/{meta['id']}/checkpoints").json()
    assert ctx.run_id == run["id"] and ctx.mode == "patrol" and ctx.total == 2
    assert [c["id"] for c in ctx.checkpoints] == [c["id"] for c in expected]
    assert ctx.checkpoints[0]["pose"] == pytest.approx(expected[0]["pose"])
    assert ctx.checkpoints[0]["area"]["margin"] == pytest.approx(0.12)

    # Robot-built status messages are accepted and drive the run.
    ctx.index, ctx.checkpoint_id = 0, ctx.checkpoints[0]["id"]
    send_status(client, app, **commands.status_message(ctx, "navigating"))
    send_status(client, app, **commands.status_message(
        ctx, "observing", result="error", detail={"lidar_frames": 0},
        message="no LiDAR frames processed (check /scan and TF)"))
    ctx.index, ctx.checkpoint_id = 1, ctx.checkpoints[1]["id"]
    send_status(client, app, **commands.status_message(
        ctx, "observing", result="clear",
        detail={"lidar_points": 1, "lidar_frames": 40, "depth_voxels": 0, "floor_fit": "ransac"}))
    send_status(client, app, **commands.status_message(
        ctx, "done", detail={"docked": True}, at_checkpoint=False))

    final = client.get(f"/api/runs/{run['id']}").json()
    assert final["state"] == "done" and final["docked"] is True
    assert [r["result"] for r in final["results"]] == ["error", "clear"]
    assert final["results"][1]["detail"]["lidar_frames"] == 40  # extra keys are kept


def test_predock_pose_agrees():
    dock = {"x": 1.0, "y": -2.0, "yaw": 0.7}
    params = ViewingParams()
    robot = commands.predock_pose(dock, params.predock_distance)
    backend = predock_pose(Pose2D(**dock), params)
    assert robot == pytest.approx(backend.model_dump())
    assert math.isclose(robot["yaw"], 0.7)
