"""Obstruction events (docs/interfaces.md §2 and §3.6)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import ValidationError

from ..deps import Services, get_services
from ..patrol_store import Event, EventMeta

router = APIRouter(prefix="/api", tags=["events"])


@router.post("/events", status_code=201, response_model=Event)
async def report_event(
    meta: str = Form(...),
    photo: UploadFile | None = File(default=None),
    s: Services = Depends(get_services),
):
    try:
        parsed = EventMeta.model_validate_json(meta)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors(include_url=False)) from exc
    data = await photo.read() if photo is not None else None
    return await s.patrol.record_event(parsed, data)


@router.get("/events", response_model=list[Event])
def list_events(
    map_id: int | None = None,
    run_id: int | None = None,
    unacked: bool = False,
    s: Services = Depends(get_services),
):
    return s.store.list_events(map_id=map_id, run_id=run_id, unacked=unacked)


@router.get("/events/{event_id}/photo")
def event_photo(event_id: int, s: Services = Depends(get_services)):
    path = s.store.event_photo_path(event_id)
    if not path or not Path(path).exists():
        raise HTTPException(status_code=404, detail="this event has no photo")
    return FileResponse(path, media_type="image/jpeg")


@router.post("/events/{event_id}/ack", response_model=Event)
def ack_event(event_id: int, s: Services = Depends(get_services)):
    return s.store.ack_event(event_id)
