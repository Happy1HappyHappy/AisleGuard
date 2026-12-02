"""Minimal asyncio client for the rosbridge v2 protocol.

We only need one publisher (/patrol/command) and one subscriber (/patrol/status), both
std_msgs/String, so a small client on the FastAPI event loop is simpler than running
roslibpy's Twisted reactor in a background thread.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import Any, Awaitable, Callable

from websockets.asyncio.client import connect

log = logging.getLogger("aisle_guard.rosbridge")

COMMAND_TOPIC = "/patrol/command"
STATUS_TOPIC = "/patrol/status"
STRING_TYPE = "std_msgs/msg/String"

StatusCallback = Callable[[dict[str, Any]], Awaitable[None]]
ConnectionCallback = Callable[[bool], Awaitable[None]]


class BridgeUnavailable(Exception):
    """The rosbridge connection is down."""


class RosbridgeClient:
    def __init__(
        self,
        url: str,
        on_status: StatusCallback,
        on_connection: ConnectionCallback | None = None,
        max_backoff_s: float = 5.0,
    ):
        self.url = url
        self._on_status = on_status
        self._on_connection = on_connection
        self._max_backoff = max_backoff_s
        self._ws = None
        self._task: asyncio.Task | None = None
        self._connected = False
        self._send_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._connected

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="rosbridge-client")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def publish_command(self, payload: dict[str, Any]) -> None:
        ws = self._ws
        if ws is None or not self._connected:
            raise BridgeUnavailable(f"rosbridge at {self.url} is not connected")
        message = {"op": "publish", "topic": COMMAND_TOPIC, "msg": {"data": json.dumps(payload)}}
        try:
            async with self._send_lock:
                await ws.send(json.dumps(message))
        except Exception as exc:
            raise BridgeUnavailable(f"sending to rosbridge failed: {exc}") from exc

    async def _set_connected(self, value: bool) -> None:
        if value == self._connected:
            return
        self._connected = value
        log.info("rosbridge %s (%s)", "connected" if value else "disconnected", self.url)
        if self._on_connection is not None:
            try:
                await self._on_connection(value)
            except Exception:
                log.exception("connection callback failed")

    async def _run(self) -> None:
        backoff = 1.0
        while True:
            try:
                async with connect(
                    self.url, open_timeout=3, ping_interval=10, ping_timeout=10, max_size=2**22
                ) as ws:
                    await ws.send(json.dumps({
                        "op": "advertise", "id": "aisle_guard_command",
                        "topic": COMMAND_TOPIC, "type": STRING_TYPE,
                    }))
                    await ws.send(json.dumps({
                        "op": "subscribe", "id": "aisle_guard_status",
                        "topic": STATUS_TOPIC, "type": STRING_TYPE,
                    }))
                    self._ws = ws
                    await self._set_connected(True)
                    backoff = 1.0
                    async for raw in ws:
                        await self._handle(raw)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # connection refused, closed, timeout, ...
                log.debug("rosbridge connection error: %s", exc)
            finally:
                self._ws = None
                await self._set_connected(False)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, self._max_backoff)

    async def _handle(self, raw: str | bytes) -> None:
        try:
            message = json.loads(raw)
        except (TypeError, ValueError):
            log.warning("ignoring non-JSON rosbridge message")
            return
        op = message.get("op")
        if op == "publish" and message.get("topic") == STATUS_TOPIC:
            data = (message.get("msg") or {}).get("data")
            try:
                payload = json.loads(data) if isinstance(data, str) else None
            except ValueError:
                payload = None
            if not isinstance(payload, dict):
                log.warning("ignoring /patrol/status message that is not a JSON object")
                return
            try:
                await self._on_status(payload)
            except Exception:
                log.exception("status handler failed")
        elif op == "status":
            log.info("rosbridge: %s", message.get("msg"))
