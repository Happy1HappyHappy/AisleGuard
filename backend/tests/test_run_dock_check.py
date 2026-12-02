"""The robot's dock check is stored on the run and survives old databases."""

from __future__ import annotations

import sqlite3

from app.db import Database
from test_api import DOCK, EXIT_AREA, send_status, setup, upload_map  # noqa: F401

CORRECTED = {
    "status": "corrected",
    "marked": {"x": -0.6, "y": 0.0, "yaw": 3.1416},
    "measured": {"x": -0.42, "y": 0.11, "yaw": 3.05},
    "offset_m": 0.211,
    "offset_deg": 5.2,
    "match": 0.93,
    "match_at_marked": 0.41,
    "points": 360,
    "message": "the marked dock is 0.21 m and 5.2° from where the robot really is",
}


def start(client):
    meta = upload_map(client)
    client.post(f"/api/maps/{meta['id']}/areas", json={"name": "Exit A", "polygon": EXIT_AREA})
    client.put(f"/api/maps/{meta['id']}/dock_pose", json=DOCK)
    return client.post("/api/runs", json={"map_id": meta["id"], "mode": "patrol"}).json()


def test_corrected_dock_is_kept_on_the_run(setup):  # noqa: F811
    client, _, app = setup
    run = start(client)
    send_status(client, app, run_id=run["id"], state="starting", checkpoint_id=None, index=None,
                total=1, result=None, detail={"dock_check": CORRECTED}, message=CORRECTED["message"], stamp=1.0)
    got = client.get(f"/api/runs/{run['id']}").json()
    assert got["state"] == "starting" and got["dock_check"] == CORRECTED
    # Later statuses without a dock_check leave it alone.
    send_status(client, app, run_id=run["id"], state="navigating", checkpoint_id=None, index=0,
                total=1, result=None, detail={}, message="", stamp=2.0)
    assert client.get(f"/api/runs/{run['id']}").json()["dock_check"] == CORRECTED


def test_failed_dock_check_ends_the_run_docked(setup):  # noqa: F811
    client, _, app = setup
    run = start(client)
    failed = {**CORRECTED, "status": "failed", "measured": None, "offset_m": None, "offset_deg": None,
              "match": 0.22, "message": "the LiDAR scan does not match the map near the marked dock"}
    send_status(client, app, run_id=run["id"], state="failed", checkpoint_id=None, index=None, total=1,
                result=None, detail={"docked": True, "dock_check": failed},
                message=f"did not leave the dock: {failed['message']}", stamp=1.0)
    got = client.get(f"/api/runs/{run['id']}").json()
    assert got["state"] == "failed" and got["docked"] is True
    assert got["dock_check"]["status"] == "failed"
    assert got["message"].startswith("did not leave the dock")
    assert client.get("/api/runs").json()[0]["dock_check"]["status"] == "failed"


def test_old_database_gets_the_new_column(tmp_path):
    path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, map_id INTEGER NOT NULL,
        mode TEXT NOT NULL, state TEXT NOT NULL, checkpoint_id INTEGER, idx INTEGER, total INTEGER,
        message TEXT NOT NULL DEFAULT '', docked INTEGER, started_at TEXT NOT NULL, ended_at TEXT)""")
    conn.commit()
    conn.close()
    db = Database(path)
    names = {row["name"] for row in db.query("PRAGMA table_info(runs)")}
    assert "dock_check" in names
    db.close()
