from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import Request

from .config import Settings
from .db import Database
from .floorplan import FloorPlanStore
from .map_service import MapService
from .maps_object import MapsObject
from .notify import Hub
from .patrol import PatrolService
from .patrol_store import PatrolStore


@dataclass
class Services:
    settings: Settings
    db: Database
    maps: MapsObject
    floorplans: FloorPlanStore
    store: PatrolStore
    map_service: MapService
    hub: Hub
    bridge: Any
    patrol: PatrolService


def get_services(request: Request) -> Services:
    return request.app.state.services
