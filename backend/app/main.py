"""Aisle Guard backend.

Run from the `backend/` folder:

    ../.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings
from .db import Database
from .deps import Services
from .errors import BadRequest, Conflict, NotFound, Unavailable
from .floorplan import FloorPlanStore
from .map_service import MapService
from .maps_object import MapsObject
from .notify import Hub
from .patrol import PatrolService
from .patrol_store import PatrolStore
from .rosbridge import BridgeUnavailable, RosbridgeClient
from .routers import events, floorplan, maps, runs

log = logging.getLogger("aisle_guard")


class OfflineBridge:
    """Used when rosbridge is disabled: never connected."""

    connected = False

    async def publish_command(self, payload: dict[str, Any]) -> None:
        raise BridgeUnavailable("rosbridge is disabled (AISLE_GUARD_ROSBRIDGE_ENABLED=0)")


def create_app(settings: Settings | None = None, bridge: Any | None = None) -> FastAPI:
    """Build the app. Tests pass their own `settings` and a fake `bridge`."""
    settings = settings or Settings()
    settings.ensure_dirs()
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(settings.db_path)
        maps_object = MapsObject(db)
        store = PatrolStore(db)
        map_service = MapService(settings, maps_object)
        hub = Hub()
        holder: dict[str, PatrolService] = {}

        async def on_status(payload: dict[str, Any]) -> None:
            await holder["patrol"].handle_status(payload)

        async def on_connection(connected: bool) -> None:
            await holder["patrol"].bridge_changed(connected)

        client = None
        active_bridge = bridge
        if active_bridge is None:
            if settings.rosbridge_enabled:
                client = RosbridgeClient(settings.rosbridge_url, on_status, on_connection)
                active_bridge = client
            else:
                active_bridge = OfflineBridge()

        patrol = PatrolService(settings, maps_object, store, map_service, hub, active_bridge)
        holder["patrol"] = patrol
        app.state.services = Services(
            settings=settings, db=db, maps=maps_object,
            floorplans=FloorPlanStore(settings, db, maps_object), store=store,
            map_service=map_service, hub=hub, bridge=active_bridge, patrol=patrol,
        )
        if client is not None:
            await client.start()
        try:
            yield
        finally:
            await patrol.shutdown()
            if client is not None:
                await client.stop()
            db.close()

    app = FastAPI(title="Aisle Guard API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    def _error(status: int):
        async def handler(request: Request, exc: Exception) -> JSONResponse:
            return JSONResponse(status_code=status, content={"detail": str(exc)})
        return handler

    app.add_exception_handler(NotFound, _error(404))
    app.add_exception_handler(BadRequest, _error(400))
    app.add_exception_handler(Conflict, _error(409))
    app.add_exception_handler(Unavailable, _error(503))

    @app.get("/api/health", tags=["health"])
    def health(request: Request) -> dict[str, Any]:
        s: Services = request.app.state.services
        return {
            "status": "ok",
            "rosbridge": {
                "connected": bool(s.bridge.connected),
                "url": settings.rosbridge_url if settings.rosbridge_enabled else None,
            },
        }

    @app.websocket("/ws")
    async def dashboard_ws(websocket: WebSocket) -> None:
        s: Services = websocket.app.state.services
        await s.hub.add(websocket)
        try:
            await s.hub.send(websocket, "bridge", {"connected": bool(s.bridge.connected)})
            while True:
                await websocket.receive_text()  # clients send nothing; this waits for close
        except WebSocketDisconnect:
            pass
        finally:
            s.hub.remove(websocket)

    app.include_router(maps.router)
    app.include_router(floorplan.router)
    app.include_router(runs.router)
    app.include_router(events.router)

    if settings.frontend_dist.is_dir():
        app.mount("/", StaticFiles(directory=settings.frontend_dist, html=True), name="dashboard")

    return app


app = create_app()
