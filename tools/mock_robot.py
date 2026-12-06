#!/usr/bin/env python3
"""Pretend to be rosbridge + the robot, so the backend and dashboard can be tested without ROS.

It listens where rosbridge_server would (ws://localhost:9090), speaks the same rosbridge v2
JSON protocol, and answers /patrol/command with /patrol/status messages exactly as
patrol_node does (docs/interfaces.md §1). Obstructions are random; photos are generated.

    .venv/bin/python tools/mock_robot.py --obstruct 0.4
    .venv/bin/python tools/mock_robot.py --true-dock 0.65,1.1,175   # dock marked off: see the dock check
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
import math
import random
import time
from typing import Any

import requests
from PIL import Image, ImageDraw
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

log = logging.getLogger("mock_robot")


class MockRobot:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.subscribers: set[ServerConnection] = set()
        self.task: asyncio.Task | None = None
        self.cancel_requested = False
        self.rng = random.Random(args.seed)
        self.check: dict[str, Any] | None = None

    # ---- rosbridge protocol

    async def handle_connection(self, ws: ServerConnection) -> None:
        log.info("client connected from %s", ws.remote_address)
        try:
            async for raw in ws:
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                op, topic = message.get("op"), message.get("topic")
                if op == "subscribe" and topic == "/patrol/status":
                    self.subscribers.add(ws)
                elif op == "unsubscribe" and topic == "/patrol/status":
                    self.subscribers.discard(ws)
                elif op == "publish" and topic == "/patrol/command":
                    data = (message.get("msg") or {}).get("data", "{}")
                    await self.on_command(json.loads(data))
        except ConnectionClosed:
            pass  # the backend went away without a close frame (killed or restarted)
        finally:
            self.subscribers.discard(ws)
            log.info("client disconnected")

    async def publish_status(self, **status: Any) -> None:
        status.setdefault("checkpoint_id", None)
        status.setdefault("result", None)
        status.setdefault("detail", {})
        status.setdefault("message", "")
        status["stamp"] = time.time()
        frame = json.dumps({"op": "publish", "topic": "/patrol/status",
                            "msg": {"data": json.dumps(status)}})
        log.info("status %s %s %s", status["state"], status.get("checkpoint_id"), status.get("result") or "")
        for ws in list(self.subscribers):
            try:
                await ws.send(frame)
            except Exception:
                self.subscribers.discard(ws)

    # ---- simulated patrol_node

    async def on_command(self, command: dict[str, Any]) -> None:
        if command.get("cmd") == "cancel":
            if self.task and not self.task.done():
                log.info("cancel requested for run %s", command.get("run_id"))
                self.cancel_requested = True
            return
        if command.get("cmd") != "start":
            return
        if self.task and not self.task.done():
            await self.publish_status(run_id=command["run_id"], state="failed",
                                      message="robot is busy with another run")
            return
        self.cancel_requested = False
        self.task = asyncio.create_task(self.run_patrol(command))

    async def wait(self, seconds: float) -> bool:
        """Sleep, returning False early if a cancel arrives."""
        end = time.monotonic() + seconds * self.args.speed
        while time.monotonic() < end:
            if self.cancel_requested:
                return False
            await asyncio.sleep(0.05)
        return not self.cancel_requested

    def dock_check(self, marked: dict[str, float] | None) -> dict[str, Any] | None:
        """Pretend to match the LiDAR at the marked dock pose (see aisle_guard/dock_check.py)."""
        if marked is None:
            return None
        true = self.args.true_dock or (marked["x"], marked["y"], math.degrees(marked["yaw"]))
        tx = true[0] + self.rng.gauss(0, 0.01)
        ty = true[1] + self.rng.gauss(0, 0.01)
        tyaw = math.radians(true[2] + self.rng.gauss(0, 0.3))
        offset = math.hypot(tx - marked["x"], ty - marked["y"])
        dyaw = abs(math.degrees((tyaw - marked["yaw"] + math.pi) % (2 * math.pi) - math.pi))
        base = {"marked": {k: round(v, 4) for k, v in marked.items()}, "points": 360,
                "match_at_marked": round(max(0.1, 0.95 - offset * 1.4 - dyaw * 0.02), 3)}
        if offset > 0.5 or dyaw > 20:
            return {**base, "status": "failed", "measured": None, "offset_m": None, "offset_deg": None,
                    "match": round(self.rng.uniform(0.2, 0.4), 3),
                    "message": "the LiDAR scan does not match the map near the marked dock (best fit "
                               "31% within 0.5 m / 20°); the dock is probably marked further off than "
                               "that, or the map is out of date. Fix the dock pose on the map and start again."}
        status = "ok" if offset <= 0.10 and dyaw <= 5 else "corrected"
        message = (f"dock pose confirmed (off by {offset:.2f} m, {dyaw:.1f}°)" if status == "ok" else
                   f"the marked dock is {offset:.2f} m and {dyaw:.1f}° from where the robot really is; "
                   "using the measured pose for this run")
        return {**base, "status": status, "measured": {"x": round(tx, 4), "y": round(ty, 4), "yaw": round(tyaw, 4)},
                "offset_m": round(offset, 3), "offset_deg": round(dyaw, 1),
                "match": round(self.rng.uniform(0.88, 0.96), 3), "message": message}

    async def run_patrol(self, command: dict[str, Any]) -> None:
        run_id = command["run_id"]
        mode = command.get("mode", "patrol")
        checkpoints = command.get("checkpoints", [])
        backend = (command.get("backend_url") or self.args.backend).rstrip("/")
        total = len(checkpoints)
        try:
            await self.publish_status(run_id=run_id, state="starting", total=total)
            await self.wait(0.5)
            self.check = self.dock_check(command.get("dock_pose"))
            if self.check is not None:
                if self.check["status"] == "failed":
                    await self.publish_status(run_id=run_id, state="failed", total=total,
                                              detail={"docked": True, "dock_check": self.check},
                                              message=f"did not leave the dock: {self.check['message']}")
                    return
                await self.publish_status(run_id=run_id, state="starting", total=total,
                                          detail={"dock_check": self.check}, message=self.check["message"])
            await self.publish_status(run_id=run_id, state="undocking", total=total)
            if not await self.wait(1.0):
                return await self.finish(run_id, total, cancelled=True)

            for index, cp in enumerate(checkpoints):
                common = dict(run_id=run_id, checkpoint_id=cp["id"], index=index, total=total)
                await self.publish_status(state="navigating", **common)
                if not await self.wait(2.0):
                    return await self.finish(run_id, total, cancelled=True)
                if self.rng.random() < self.args.unreachable:
                    await self.publish_status(state="navigating", result="unreachable",
                                              message="Nav2 goal failed", **common)
                    continue
                await self.publish_status(state="observing", **common)
                if not await self.wait(3.0 if mode == "patrol" else 1.0):
                    return await self.finish(run_id, total, cancelled=True)

                if mode == "setup":
                    await asyncio.to_thread(self.upload_reference, backend, cp, run_id)
                    await asyncio.to_thread(self.upload_observation_photo, backend, cp, run_id, False)
                    await self.publish_status(state="observing", result="captured", **common)
                    continue

                obstructed = self.rng.random() < self.args.obstruct
                detail: dict[str, Any] = {"lidar_points": 0, "lidar_ratio": 0.0, "depth_voxels": 0,
                                          "depth_ratio": 0.0, "detected_by": None,
                                          "observe_s": 8.0, "floor_fit": "ransac"}
                if obstructed:
                    location = self.fake_location(cp)
                    by = self.rng.choice(["lidar", "lidar", "depth", "both"])
                    detail.update({
                        "lidar_points": 0 if by == "depth" else self.rng.randint(6, 30),
                        "lidar_ratio": 0.0 if by == "depth" else 0.95,
                        "depth_voxels": 0 if by == "lidar" else self.rng.randint(7, 40),
                        "depth_ratio": 0.0 if by == "lidar" else 0.9,
                        "detected_by": by, "location": location, "observe_s": 3.0,
                    })
                    await asyncio.to_thread(self.upload_event, backend, cp, run_id, detail)
                detail.update(self.fake_scan(cp, detail.get("location") if detail["lidar_points"] else None))
                await asyncio.to_thread(self.upload_observation_photo, backend, cp, run_id, obstructed)
                await self.publish_status(state="observing",
                                          result="obstructed" if obstructed else "clear",
                                          detail=detail, **common)
            await self.finish(run_id, total, cancelled=False)
        except Exception as exc:
            log.exception("mock patrol crashed")
            await self.publish_status(run_id=run_id, state="failed", total=total, message=str(exc))

    async def finish(self, run_id: int, total: int, cancelled: bool) -> None:
        self.cancel_requested = False
        await self.publish_status(run_id=run_id, state="returning", total=total)
        await self.wait(2.0)
        await self.publish_status(run_id=run_id, state="docking", total=total)
        await self.wait(1.0)
        docked = self.rng.random() >= self.args.dock_fail
        detail: dict[str, Any] = {"docked": docked}
        if self.check is not None:
            detail["dock_check"] = self.check
        await self.publish_status(
            run_id=run_id, state="cancelled" if cancelled else "done", total=total,
            detail=detail, message="" if docked else "dock action failed",
        )

    # ---- fake data

    def fake_location(self, cp: dict[str, Any]) -> dict[str, float]:
        poly = cp["area"]["polygon"]
        cx = sum(p[0] for p in poly) / len(poly)
        cy = sum(p[1] for p in poly) / len(poly)
        return {"x": round(cx + self.rng.uniform(-0.15, 0.15), 3),
                "y": round(cy + self.rng.uniform(-0.15, 0.15), 3)}

    def fake_scan(self, cp: dict[str, Any], hit: dict[str, float] | None) -> dict[str, Any]:
        """A LiDAR-like ring around the viewing pose (a wall just past the zone), plus a
        cluster at `hit` when the LiDAR saw the obstruction."""
        pose = cp["pose"]
        poly = cp["area"]["polygon"]
        cx = sum(p[0] for p in poly) / len(poly)
        cy = sum(p[1] for p in poly) / len(poly)
        radius = math.hypot(cx - pose["x"], cy - pose["y"]) + 1.0
        scan = []
        for i in range(360):
            a = 2 * math.pi * i / 360
            r = radius + self.rng.uniform(-0.03, 0.03)
            scan.append([round(pose["x"] + r * math.cos(a), 2), round(pose["y"] + r * math.sin(a), 2)])
        inside = []
        if hit is not None:
            inside = [[round(hit["x"] + self.rng.uniform(-0.1, 0.1), 2),
                       round(hit["y"] + self.rng.uniform(-0.1, 0.1), 2)] for _ in range(12)]
        return {"scan": scan + inside, "scan_inside": inside,
                "robot_pose": {"x": pose["x"], "y": pose["y"], "yaw": pose["yaw"]}}

    def upload_observation_photo(self, backend: str, cp: dict[str, Any], run_id: int, obstructed: bool) -> None:
        photo = self.photo(f"Aisle Guard mock - {cp['area']['name']}", obstructed)
        try:
            r = requests.post(f"{backend}/api/runs/{run_id}/checkpoints/{cp['id']}/photo",
                              files={"photo": ("observation.jpg", photo, "image/jpeg")}, timeout=5)
            log.info("checkpoint photo upload -> %s", r.status_code)
        except requests.RequestException as exc:
            log.warning("checkpoint photo upload failed: %s", exc)

    def photo(self, title: str, obstructed: bool) -> bytes:
        image = Image.new("RGB", (640, 400), (205, 200, 190))
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, 640, 170], fill=(225, 222, 215))           # wall
        draw.rectangle([270, 40, 370, 170], fill=(120, 150, 110))         # exit door
        draw.polygon([(150, 380), (490, 380), (420, 200), (220, 200)], outline=(230, 90, 40), width=4)
        if obstructed:
            draw.rectangle([290, 240, 380, 330], fill=(150, 110, 70), outline=(60, 40, 20), width=3)
        draw.text((12, 10), title, fill=(30, 30, 30))
        draw.text((12, 26), time.strftime("%Y-%m-%d %H:%M:%S"), fill=(30, 30, 30))
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=85)
        return out.getvalue()

    def upload_event(self, backend: str, cp: dict[str, Any], run_id: int, detail: dict[str, Any]) -> None:
        meta = {
            "run_id": run_id, "checkpoint_id": cp["id"], "area_id": cp["area"]["id"],
            "location": detail["location"], "detected_by": detail["detected_by"],
            "lidar_points": detail["lidar_points"], "depth_voxels": detail["depth_voxels"],
            "duration_s": detail["observe_s"], "stamp": time.time(),
        }
        photo = self.photo(f"Aisle Guard mock - {cp['area']['name']} (obstructed)", True)
        try:
            r = requests.post(f"{backend}/api/events", data={"meta": json.dumps(meta)},
                              files={"photo": ("event.jpg", photo, "image/jpeg")}, timeout=5)
            log.info("event upload -> %s", r.status_code)
        except requests.RequestException as exc:
            log.warning("event upload failed: %s", exc)

    def upload_reference(self, backend: str, cp: dict[str, Any], run_id: int) -> None:
        photo = self.photo(f"Aisle Guard mock - {cp['area']['name']} (reference)", False)
        try:
            r = requests.post(f"{backend}/api/checkpoints/{cp['id']}/reference_photo",
                              data={"run_id": str(run_id)},
                              files={"photo": ("ref.jpg", photo, "image/jpeg")}, timeout=5)
            log.info("reference upload -> %s", r.status_code)
        except requests.RequestException as exc:
            log.warning("reference upload failed: %s", exc)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=9090)
    parser.add_argument("--backend", default="http://localhost:8000",
                        help="used when the start command has no backend_url")
    parser.add_argument("--obstruct", type=float, default=0.3, help="chance a checkpoint is obstructed")
    parser.add_argument("--unreachable", type=float, default=0.0, help="chance a checkpoint is unreachable")
    parser.add_argument("--dock-fail", type=float, default=0.0, help="chance docking fails")
    parser.add_argument("--speed", type=float, default=1.0, help="time scale (0.2 = 5x faster)")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--true-dock", type=lambda v: tuple(float(x) for x in v.split(",")), default=None,
                        metavar="X,Y,YAW_DEG",
                        help="where the dock really is on the map; the mock's dock check compares the "
                             "marked dock pose with it (default: the marked pose is right)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s", datefmt="%H:%M:%S")

    robot = MockRobot(args)
    async with serve(robot.handle_connection, args.host, args.port):
        log.info("mock rosbridge + robot listening on ws://%s:%d", args.host, args.port)
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
