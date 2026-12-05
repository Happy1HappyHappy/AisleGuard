"""End-to-end API tests with a fake rosbridge (no robot needed)."""

from __future__ import annotations

import io
import json
import math
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.main import create_app
from app.rosbridge import BridgeUnavailable
from conftest import make_grid

EXIT_AREA = [[2.5, 4.2], [3.5, 4.2], [3.5, 4.85], [2.5, 4.85]]
SIDE_AREA = [[5.6, 1.0], [6.85, 1.0], [6.85, 2.0], [5.6, 2.0]]
DOCK = {"x": -0.6, "y": 0.0, "yaw": math.pi}


class FakeBridge:
    def __init__(self) -> None:
        self.connected = True
        self.sent: list[dict] = []

    async def publish_command(self, payload: dict) -> None:
        if not self.connected:
            raise BridgeUnavailable("down")
        self.sent.append(payload)


def map_files() -> tuple[bytes, bytes]:
    grid = make_grid([])
    pixels = np.where(grid.blocked, 0, 254).astype(np.uint8)
    pgm = io.BytesIO()
    Image.fromarray(pixels, mode="L").save(pgm, format="PPM")  # writes binary P5 for mode L
    yaml_text = "image: room.pgm\nresolution: 0.05\norigin: [-1.0, -1.0, 0.0]\nnegate: 0\n" \
                "occupied_thresh: 0.65\nfree_thresh: 0.25\n"
    return yaml_text.encode(), pgm.getvalue()


def jpeg_bytes(color=(200, 40, 40)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 48), color).save(out, format="JPEG")
    return out.getvalue()


@pytest.fixture
def setup(tmp_path):
    bridge = FakeBridge()
    settings = Settings(data_dir=tmp_path, rosbridge_enabled=False, pending_timeout_s=30.0,
                        frontend_dist=tmp_path / "no-dist")
    app = create_app(settings, bridge=bridge)
    with TestClient(app) as client:
        yield client, bridge, app


def upload_map(client) -> dict:
    yaml_bytes, pgm = map_files()
    r = client.post(
        "/api/maps",
        data={"name": "room"},
        files={"yaml": ("room.yaml", yaml_bytes, "text/yaml"),
               "image": ("room.pgm", pgm, "image/x-portable-graymap")},
    )
    assert r.status_code == 201, r.text
    return r.json()


def send_status(client, app, **payload):
    client.portal.call(app.state.services.patrol.handle_status, payload)


def test_full_patrol_flow(setup):
    client, bridge, app = setup
    assert client.get("/api/health").json()["rosbridge"]["connected"] is True

    meta = upload_map(client)
    assert (meta["width"], meta["height"]) == (160, 120)
    assert meta["dock_pose"] is None
    image = client.get(meta["image_url"])
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"

    # Area -> checkpoint computed automatically (dock not set yet: note, but ok).
    r = client.post(f"/api/maps/{meta['id']}/areas", json={"name": "Exit A", "polygon": EXIT_AREA})
    assert r.status_code == 201, r.text
    area = r.json()
    cp = area["checkpoint"]
    assert cp["pose"] is not None and cp["diagnostics"]["ok"] is True
    assert any("dock pose not set" in x for x in cp["diagnostics"]["reasons"])

    # Starting without a dock pose is refused.
    assert client.post("/api/runs", json={"map_id": meta["id"]}).status_code == 400

    r = client.put(f"/api/maps/{meta['id']}/dock_pose", json=DOCK)
    assert r.status_code == 200 and r.json()["dock_pose"]["yaw"] == pytest.approx(math.pi)
    cp = client.get(f"/api/maps/{meta['id']}/checkpoints").json()[0]
    assert cp["diagnostics"]["reachable"] is True and cp["diagnostics"]["reasons"] == []

    # Live evaluation of a bad pose, then a manual pose, then back to automatic.
    bad = client.post(f"/api/maps/{meta['id']}/evaluate_pose",
                      json={"area_id": area["id"], "pose": {"x": 3.0, "y": 4.95, "yaw": 0.0}})
    assert bad.status_code == 200 and bad.json()["ok"] is False
    manual = client.put(f"/api/checkpoints/{cp['id']}",
                        json={"pose": {"x": 3.0, "y": 3.0, "yaw": math.pi / 2}}).json()
    assert manual["manual"] is True and manual["pose"]["y"] == 3.0
    auto = client.post(f"/api/checkpoints/{cp['id']}/auto").json()
    assert auto["manual"] is False

    area2 = client.post(f"/api/maps/{meta['id']}/areas",
                        json={"name": "Side door", "polygon": SIDE_AREA}).json()
    assert area2["checkpoint"]["pose"] is not None, area2["checkpoint"]["diagnostics"]
    ids = [c["id"] for c in client.get(f"/api/maps/{meta['id']}/checkpoints").json()]
    r = client.put(f"/api/maps/{meta['id']}/checkpoint_order", json={"ids": ids[::-1]})
    assert [c["id"] for c in r.json()] == ids[::-1]
    assert client.put(f"/api/maps/{meta['id']}/checkpoint_order", json={"ids": ids[:1]}).status_code == 400
    ordered = client.post(f"/api/maps/{meta['id']}/checkpoint_order/auto").json()
    assert sorted(c["id"] for c in ordered) == sorted(ids)

    # Start a run: the robot gets one command with both checkpoints.
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json() == {"type": "bridge", "data": {"connected": True}}
        r = client.post("/api/runs", json={"map_id": meta["id"], "mode": "patrol"})
        assert r.status_code == 201, r.text
        run = r.json()
        assert run["state"] == "pending" and run["total"] == 2
        assert ws.receive_json()["type"] == "run"
        assert client.post("/api/runs", json={"map_id": meta["id"]}).status_code == 409

        command = bridge.sent[-1]
        assert command["cmd"] == "start" and command["run_id"] == run["id"]
        assert command["dock_pose"]["x"] == pytest.approx(-0.6)
        assert [c["id"] for c in command["checkpoints"]] == [c["id"] for c in ordered]
        assert command["checkpoints"][0]["area"]["polygon"]

        first, second = command["checkpoints"]
        send_status(client, app, run_id=run["id"], state="navigating", checkpoint_id=first["id"],
                    index=0, total=2)
        assert client.get(f"/api/runs/{run['id']}").json()["state"] == "navigating"
        send_status(client, app, run_id=run["id"], state="observing", checkpoint_id=first["id"],
                    index=0, total=2, result="obstructed",
                    detail={"detected_by": "lidar", "lidar_points": 14,
                            "location": {"x": 3.1, "y": 4.5}})
        send_status(client, app, run_id=run["id"], state="observing", checkpoint_id=second["id"],
                    index=1, total=2, result="clear", detail={"lidar_points": 0})

        # The robot uploads the obstruction photo; the dashboard gets an alert.
        meta_json = {"run_id": run["id"], "checkpoint_id": first["id"], "area_id": first["area"]["id"],
                     "location": {"x": 3.1, "y": 4.5}, "detected_by": "lidar", "lidar_points": 14,
                     "depth_voxels": 0, "duration_s": 3.2, "stamp": time.time()}
        r = client.post("/api/events", data={"meta": json.dumps(meta_json)},
                        files={"photo": ("p.jpg", jpeg_bytes(), "image/jpeg")})
        assert r.status_code == 201, r.text
        event = r.json()
        assert event["area_name"] == first["area"]["name"] and event["map_id"] == meta["id"]
        messages = [ws.receive_json() for _ in range(7)]
        alerts = [m for m in messages if m["type"] == "alert"]
        assert alerts and alerts[0]["data"]["id"] == event["id"]

        send_status(client, app, run_id=run["id"], state="done", detail={"docked": True})

    finished = client.get(f"/api/runs/{run['id']}").json()
    assert finished["state"] == "done" and finished["docked"] is True and finished["ended_at"]
    assert [r["result"] for r in finished["results"]] == ["obstructed", "clear"]
    # Late messages do not reopen a finished run.
    send_status(client, app, run_id=run["id"], state="navigating")
    assert client.get(f"/api/runs/{run['id']}").json()["state"] == "done"

    photo = client.get(event["photo_url"])
    assert photo.status_code == 200 and photo.headers["content-type"] == "image/jpeg"
    assert client.get(f"/api/checkpoints/{first['id']}/reference_photo").status_code == 404
    r = client.post(f"/api/checkpoints/{first['id']}/reference_photo",
                    files={"photo": ("ref.jpg", jpeg_bytes((40, 200, 40)), "image/jpeg")})
    assert r.status_code == 200 and r.json()["reference_photo_url"]
    assert client.get(f"/api/events/{event['id']}").status_code in (404, 405)  # no single-event GET
    listed = client.get("/api/events", params={"unacked": True}).json()
    assert listed[0]["reference_photo_url"] == f"/api/checkpoints/{first['id']}/reference_photo"
    assert client.post(f"/api/events/{event['id']}/ack").json()["acknowledged"] is True
    assert client.get("/api/events", params={"unacked": True}).json() == []

    # Ground truth -> metrics.
    obstructed_result, clear_result = finished["results"]
    client.put(f"/api/results/{obstructed_result['id']}/ground_truth",
               json={"obstructed": True, "x": 3.0, "y": 4.5, "note": "box"})
    client.put(f"/api/results/{clear_result['id']}/ground_truth",
               json={"obstructed": False, "person_walking": True})
    m = client.get("/api/metrics", params={"map_id": meta["id"]}).json()
    assert m["detection_rate"]["value"] == 1.0 and m["detection_rate"]["trials"] == 1
    assert m["false_alarm_rate"]["value"] == 0.0 and m["false_alarm_rate"]["with_person_walking"] == 1
    assert m["location_error_m"]["mean"] == pytest.approx(0.1, abs=1e-6)
    assert m["checkpoint_reach_rate"]["value"] == 1.0
    assert m["dock_success_rate"]["value"] == 1.0


def test_run_refused_when_robot_disconnected_and_local_cancel(setup):
    client, bridge, app = setup
    meta = upload_map(client)
    client.post(f"/api/maps/{meta['id']}/areas", json={"name": "Exit A", "polygon": EXIT_AREA})
    client.put(f"/api/maps/{meta['id']}/dock_pose", json=DOCK)

    bridge.connected = False
    assert client.post("/api/runs", json={"map_id": meta["id"]}).status_code == 503

    bridge.connected = True
    run = client.post("/api/runs", json={"map_id": meta["id"]}).json()
    cancelled = client.post(f"/api/runs/{run['id']}/cancel").json()
    assert cancelled["state"] == "cancelled"  # pending: nobody runs it yet, cancel locally
    assert client.post("/api/runs", json={"map_id": meta["id"]}).status_code == 201


def test_cancel_running_run_sends_command(setup):
    client, bridge, app = setup
    meta = upload_map(client)
    client.post(f"/api/maps/{meta['id']}/areas", json={"name": "Exit A", "polygon": EXIT_AREA})
    client.put(f"/api/maps/{meta['id']}/dock_pose", json=DOCK)
    run = client.post("/api/runs", json={"map_id": meta["id"]}).json()
    send_status(client, app, run_id=run["id"], state="navigating", index=0, total=1)
    r = client.post(f"/api/runs/{run['id']}/cancel").json()
    assert r["state"] == "navigating" and r["message"] == "cancel requested"
    assert bridge.sent[-1] == {"cmd": "cancel", "run_id": run["id"]}
    send_status(client, app, run_id=run["id"], state="cancelled", detail={"docked": True})
    assert client.get(f"/api/runs/{run['id']}").json()["state"] == "cancelled"


def test_pending_run_times_out(tmp_path):
    bridge = FakeBridge()
    settings = Settings(data_dir=tmp_path, rosbridge_enabled=False, pending_timeout_s=0.2,
                        frontend_dist=tmp_path / "no-dist")
    with TestClient(create_app(settings, bridge=bridge)) as client:
        meta = upload_map(client)
        client.post(f"/api/maps/{meta['id']}/areas", json={"name": "Exit A", "polygon": EXIT_AREA})
        client.put(f"/api/maps/{meta['id']}/dock_pose", json=DOCK)
        run = client.post("/api/runs", json={"map_id": meta["id"]}).json()
        deadline = time.time() + 3
        while time.time() < deadline:
            state = client.get(f"/api/runs/{run['id']}").json()
            if state["state"] != "pending":
                break
            time.sleep(0.05)
        assert state["state"] == "failed" and "patrol_node" in state["message"]


def test_pending_run_resends_start_until_answered(tmp_path):
    bridge = FakeBridge()
    settings = Settings(data_dir=tmp_path, rosbridge_enabled=False, pending_timeout_s=5.0,
                        command_resend_s=0.05, frontend_dist=tmp_path / "no-dist")
    with TestClient(create_app(settings, bridge=bridge)) as client:
        meta = upload_map(client)
        client.post(f"/api/maps/{meta['id']}/areas", json={"name": "Exit A", "polygon": EXIT_AREA})
        client.put(f"/api/maps/{meta['id']}/dock_pose", json=DOCK)
        run = client.post("/api/runs", json={"map_id": meta["id"]}).json()
        deadline = time.time() + 3
        while len(bridge.sent) < 3 and time.time() < deadline:
            time.sleep(0.02)
        starts = [c for c in bridge.sent if c.get("cmd") == "start"]
        assert len(starts) >= 3 and {c["run_id"] for c in starts} == {run["id"]}
        send_status(client, client.app, run_id=run["id"], state="starting")
        time.sleep(0.2)
        count = len(bridge.sent)
        time.sleep(0.2)
        assert len(bridge.sent) == count  # stops once the robot has answered


def test_validation_errors(setup):
    client, bridge, app = setup
    meta = upload_map(client)
    bowtie = [[0, 0], [1, 1], [1, 0], [0, 1]]
    assert client.post(f"/api/maps/{meta['id']}/areas", json={"name": "x", "polygon": bowtie}).status_code == 422
    assert client.post(f"/api/maps/{meta['id']}/areas", json={"name": "x", "polygon": [[0, 0], [1, 1]]}).status_code == 422
    assert client.get("/api/maps/999").status_code == 404
    bad_yaml = client.post("/api/maps", data={"name": "bad"},
                           files={"yaml": ("m.yaml", b"origin: [0,0,0]\n", "text/yaml"),
                                  "image": ("m.pgm", map_files()[1], "image/x-portable-graymap")})
    assert bad_yaml.status_code == 400 and "resolution" in bad_yaml.json()["detail"]
    r = client.post("/api/events", data={"meta": "{not json"})
    assert r.status_code == 422
    r = client.post("/api/events", data={"meta": json.dumps({"detected_by": "lidar"})},
                    files={"photo": ("x.jpg", b"not an image", "image/jpeg")})
    assert r.status_code == 400
    # Unknown run ids in status messages are ignored, not crashes.
    send_status(client, app, run_id=12345, state="navigating")
    send_status(client, app, nonsense=True)


def test_observation_photo_per_checkpoint(setup):
    client, bridge, app = setup
    meta = upload_map(client)
    area = client.post(f"/api/maps/{meta['id']}/areas", json={"name": "Exit A", "polygon": EXIT_AREA}).json()
    cp_id = area["checkpoint"]["id"]
    client.put(f"/api/maps/{meta['id']}/dock_pose", json=DOCK)
    run = client.post("/api/runs", json={"map_id": meta["id"]}).json()
    url = f"/api/runs/{run['id']}/checkpoints/{cp_id}/photo"
    assert client.get(url).status_code == 404

    # The photo can arrive before the result ...
    r = client.post(url, files={"photo": ("o.jpg", jpeg_bytes(), "image/jpeg")})
    assert r.status_code == 201 and r.json()["photo_url"] == url
    send_status(client, app, run_id=run["id"], state="observing", checkpoint_id=cp_id,
                result="clear", detail={"lidar_points": 0, "scan": [[1.0, 2.0]], "scan_inside": []})
    result = client.get(f"/api/runs/{run['id']}").json()["results"][0]
    assert result["result"] == "clear" and result["photo_url"] == url
    assert result["detail"]["scan"] == [[1.0, 2.0]]
    got = client.get(url)
    assert got.status_code == 200 and got.headers["content-type"] == "image/jpeg"

    # ... and a second upload replaces the first file.
    first = app.state.services.store.observation_photo_path(run["id"], cp_id)
    client.post(url, files={"photo": ("o.jpg", jpeg_bytes((10, 10, 200)), "image/jpeg")})
    assert not Path(first).exists()
    assert client.post(f"/api/runs/999/checkpoints/{cp_id}/photo",
                       files={"photo": ("o.jpg", jpeg_bytes(), "image/jpeg")}).status_code == 404
    # Evaluation queries (no photo join) still work.
    assert client.get(f"/api/metrics?map_id={meta['id']}").status_code == 200
