"""Notify: push live updates to every open dashboard over WebSocket."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import WebSocket
from fastapi.encoders import jsonable_encoder

log = logging.getLogger("aisle_guard.notify")


class Hub:
    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def add(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._clients.add(websocket)

    def remove(self, websocket: WebSocket) -> None:
        self._clients.discard(websocket)

    async def send(self, websocket: WebSocket, kind: str, data: Any) -> None:
        await websocket.send_json({"type": kind, "data": jsonable_encoder(data)})

    async def broadcast(self, kind: str, data: Any) -> None:
        message = {"type": kind, "data": jsonable_encoder(data)}
        for websocket in list(self._clients):
            try:
                await websocket.send_json(message)
            except Exception:
                log.debug("dropping a closed dashboard connection")
                self._clients.discard(websocket)
