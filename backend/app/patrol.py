"""Patrol runs: send commands to the robot, track its status, record results and events."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from .config import Settings
from .db import now_iso
from .errors import BadRequest, Conflict, NotFound, Unavailable
from .map_service import MapService, save_photo
from .maps_object import MapsObject
from .notify import Hub
from .patrol_store import (
    RESULT_VALUES,
    ROBOT_STATES,
    TERMINAL_STATES,
    Event,
    EventMeta,
    PatrolStore,
    Run,
    RunCreate,
    StatusMessage,
)
from .rosbridge import BridgeUnavailable

log = logging.getLogger("aisle_guard.patrol")


class Bridge(Protocol):
    @property
    def connected(self) -> bool: ...

    async def publish_command(self, payload: dict[str, Any]) -> None: ...


class PatrolService:
    def __init__(
        self,
        settings: Settings,
        maps: MapsObject,
        store: PatrolStore,
        map_service: MapService,
        hub: Hub,
        bridge: Bridge,
    ):
        self.settings = settings
        self.maps = maps
        self.store = store
        self.map_service = map_service
        self.hub = hub
        self.bridge = bridge
        self._watchdogs: set[asyncio.Task] = set()

    # ---- commands

    def build_start_command(self, run: Run) -> dict[str, Any]:
        record = self.maps.get_map(run.map_id)
        areas = {a.id: a for a in self.maps.list_areas(run.map_id)}
        checkpoints = []
        for checkpoint in self.maps.list_checkpoints(run.map_id):
            if checkpoint.pose is None:
                continue
            area = areas[checkpoint.area_id]
            checkpoints.append({
                "id": checkpoint.id,
                "order": checkpoint.order,
                "pose": checkpoint.pose.model_dump(),
                "area": {
                    "id": area.id,
                    "name": area.name,
                    "polygon": area.polygon,
                    "margin": area.margin,
                },
            })
        command: dict[str, Any] = {
            "cmd": "start",
            "run_id": run.id,
            "mode": run.mode,
            "map_id": run.map_id,
            "dock_pose": record.dock_pose.model_dump() if record.dock_pose else None,
            "checkpoints": checkpoints,
        }
        if self.settings.public_url:
            command["backend_url"] = self.settings.public_url
        return command

    async def start_run(self, body: RunCreate) -> Run:
        record = self.maps.get_map(body.map_id)
        active = self.store.active_run()
        if active is not None:
            raise Conflict(f"run {active.id} is still {active.state}; cancel it first")
        if record.dock_pose is None:
            raise BadRequest("set the dock pose on the map first")
        ready = [c for c in self.maps.list_checkpoints(body.map_id) if c.pose is not None]
        if not ready:
            raise BadRequest("no checkpoint has a viewing pose yet")
        if not self.bridge.connected:
            raise Unavailable("the robot is not connected (rosbridge is down)")

        run = self.store.create_run(body.map_id, body.mode, total=len(ready))
        try:
            await self.bridge.publish_command(self.build_start_command(run))
        except BridgeUnavailable as exc:
            run = self.store.update_run(run.id, state="failed", message=str(exc), ended_at=now_iso())
            await self.hub.broadcast("run", run)
            raise Unavailable(str(exc)) from exc

        await self.hub.broadcast("run", run)
        task = asyncio.create_task(self._watch_pending(run.id))
        self._watchdogs.add(task)
        task.add_done_callback(self._watchdogs.discard)
        return run

    async def cancel_run(self, run_id: int) -> Run:
        run = self.store.get_run(run_id)
        if run.state in TERMINAL_STATES:
            return run
        if run.state == "pending" or not self.bridge.connected:
            # Nobody is executing this run, so cancel it here.
            reason = "cancelled before the robot answered" if run.state == "pending" else \
                "cancelled locally: the robot is not connected"
            run = self.store.update_run(run_id, state="cancelled", message=reason, ended_at=now_iso())
        else:
            try:
                await self.bridge.publish_command({"cmd": "cancel", "run_id": run_id})
                run = self.store.update_run(run_id, message="cancel requested")
            except BridgeUnavailable:
                run = self.store.update_run(
                    run_id, state="cancelled", ended_at=now_iso(),
                    message="cancelled locally: the robot is not connected",
                )
        await self.hub.broadcast("run", run)
        return run

    async def _watch_pending(self, run_id: int) -> None:
        """Resend the start command until the robot answers; fail the run after the timeout.

        patrol_node ignores a start command for a run it has already seen, so repeats are safe.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.settings.pending_timeout_s
        resend = max(0.1, self.settings.command_resend_s)
        while True:
            await asyncio.sleep(max(0.0, min(resend, deadline - loop.time())))
            try:
                run = self.store.get_run(run_id)
            except NotFound:
                return
            if run.state != "pending" or loop.time() >= deadline:
                break
            if self.bridge.connected:
                try:
                    await self.bridge.publish_command(self.build_start_command(run))
                except BridgeUnavailable:
                    pass
        if run.state == "pending":
            run = self.store.update_run(
                run_id,
                state="failed",
                ended_at=now_iso(),
                message=(
                    f"no answer from the robot within {self.settings.pending_timeout_s:.0f} s "
                    "(is patrol_node running?)"
                ),
            )
            await self.hub.broadcast("run", run)

    async def shutdown(self) -> None:
        for task in list(self._watchdogs):
            task.cancel()

    # ---- robot -> backend

    async def handle_status(self, payload: dict[str, Any]) -> None:
        try:
            status = StatusMessage.model_validate(payload)
        except ValidationError as exc:
            log.warning("invalid /patrol/status message: %s", exc.errors()[:2])
            return
        try:
            run = self.store.get_run(status.run_id)
        except NotFound:
            log.warning("status for unknown run %s", status.run_id)
            return

        await self.hub.broadcast("status", payload)

        if status.result is not None:
            if status.result not in RESULT_VALUES:
                log.warning("unknown checkpoint result %r", status.result)
            area_id, area_name = self._area_for_checkpoint(status.checkpoint_id)
            self.store.add_result(
                run.id, status.checkpoint_id, area_id, area_name, status.result, status.detail
            )

        if status.state not in ROBOT_STATES:
            log.warning("unknown robot state %r", status.state)
        elif run.state not in TERMINAL_STATES:
            fields: dict[str, Any] = {
                "state": status.state,
                "checkpoint_id": status.checkpoint_id,
                "message": status.message,
            }
            if status.index is not None:
                fields["index"] = status.index
            if status.total is not None:
                fields["total"] = status.total
            dock_check = status.detail.get("dock_check")
            if isinstance(dock_check, dict):
                fields["dock_check"] = dock_check
            if status.state in TERMINAL_STATES:
                fields["ended_at"] = now_iso()
                docked = status.detail.get("docked")
                if isinstance(docked, bool):
                    fields["docked"] = docked
            self.store.update_run(run.id, **fields)

        await self.hub.broadcast("run", self.store.get_run(run.id))

    def _area_for_checkpoint(self, checkpoint_id: int | None) -> tuple[int | None, str | None]:
        if checkpoint_id is None:
            return None, None
        try:
            checkpoint = self.maps.get_checkpoint(checkpoint_id)
            area = self.maps.get_area(checkpoint.area_id)
        except NotFound:
            return None, None
        return area.id, area.name

    async def record_event(self, meta: EventMeta, photo: bytes | None) -> Event:
        map_id = None
        if meta.run_id is not None:
            try:
                map_id = self.store.get_run(meta.run_id).map_id
            except NotFound:
                raise BadRequest(f"run {meta.run_id} does not exist")
        area_id, area_name = self._area_for_checkpoint(meta.checkpoint_id)
        if area_id is None:
            area_id = meta.area_id
        if map_id is None and meta.checkpoint_id is not None:
            try:
                map_id = self.maps.get_checkpoint(meta.checkpoint_id).map_id
            except NotFound:
                pass
        path = None
        if photo:
            path = str(save_photo(self.settings.photos_dir, f"event_run{meta.run_id}", photo))
        event = self.store.create_event(
            meta, map_id=map_id, area_id=area_id, area_name=area_name, photo=path
        )
        await self.hub.broadcast("alert", event)
        return event

    async def save_observation_photo(self, run_id: int, checkpoint_id: int, photo: bytes) -> str:
        self.store.get_run(run_id)  # 404 for an unknown run
        path = await run_in_threadpool(
            save_photo, self.settings.photos_dir, f"observation_run{run_id}_cp{checkpoint_id}", photo
        )
        old = self.store.set_observation_photo(run_id, checkpoint_id, str(path))
        if old and old != str(path):
            Path(old).unlink(missing_ok=True)
        # Results already shown (the photo may arrive after the result) pick up the URL.
        run = self.store.get_run(run_id)
        if any(r.checkpoint_id == checkpoint_id for r in run.results):
            await self.hub.broadcast("run", run)
        return f"/api/runs/{run_id}/checkpoints/{checkpoint_id}/photo"

    async def bridge_changed(self, connected: bool) -> None:
        await self.hub.broadcast("bridge", {"connected": connected})
