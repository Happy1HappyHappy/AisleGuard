"""Maps, safe areas and checkpoints (docs/interfaces.md §3.2–3.4)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from ..deps import Services, get_services
from ..errors import Conflict
from ..maps_object import (
    AreaCreate,
    AreaUpdate,
    Checkpoint,
    CheckpointPoseUpdate,
    EvaluatePoseRequest,
    MapMeta,
    OrderRequest,
    PatrolRoute,
    Pose2D,
    PoseDiagnostics,
    SafeArea,
)

router = APIRouter(prefix="/api", tags=["maps"])


# ---- maps


@router.post("/maps", status_code=201, response_model=MapMeta)
async def upload_map(
    name: str = Form(...),
    yaml_file: UploadFile = File(..., alias="yaml"),
    image: UploadFile = File(...),
    s: Services = Depends(get_services),
):
    yaml_bytes = await yaml_file.read()
    image_bytes = await image.read()
    record = await run_in_threadpool(
        s.map_service.import_map, name, yaml_bytes, image_bytes, image.filename or ""
    )
    return record.public()


@router.get("/maps", response_model=list[MapMeta])
def list_maps(s: Services = Depends(get_services)):
    return [m.public() for m in s.maps.list_maps()]


@router.get("/maps/{map_id}", response_model=MapMeta)
def get_map(map_id: int, s: Services = Depends(get_services)):
    return s.maps.get_map(map_id).public()


@router.get("/maps/{map_id}/image")
def map_image(map_id: int, s: Services = Depends(get_services)):
    return FileResponse(s.map_service.map_png(map_id), media_type="image/png")


@router.put("/maps/{map_id}/dock_pose", response_model=MapMeta)
async def set_dock_pose(map_id: int, pose: Pose2D, s: Services = Depends(get_services)):
    record = await run_in_threadpool(s.map_service.set_dock_pose, map_id, pose)
    return record.public()


@router.delete("/maps/{map_id}", status_code=204)
def delete_map(map_id: int, s: Services = Depends(get_services)):
    active = s.store.active_run()
    if active is not None and active.map_id == map_id:
        raise Conflict("a patrol run on this map is still active")
    s.map_service.delete_map(map_id)
    return Response(status_code=204)


# ---- safe areas


@router.get("/maps/{map_id}/areas", response_model=list[SafeArea])
def list_areas(map_id: int, s: Services = Depends(get_services)):
    return s.maps.list_areas(map_id)


@router.post("/maps/{map_id}/areas", status_code=201, response_model=SafeArea)
async def create_area(map_id: int, body: AreaCreate, s: Services = Depends(get_services)):
    return await run_in_threadpool(s.map_service.create_area, map_id, body)


@router.put("/areas/{area_id}", response_model=SafeArea)
async def update_area(area_id: int, body: AreaUpdate, s: Services = Depends(get_services)):
    return await run_in_threadpool(s.map_service.update_area, area_id, body)


@router.delete("/areas/{area_id}", status_code=204)
def delete_area(area_id: int, s: Services = Depends(get_services)):
    s.maps.delete_area(area_id)
    return Response(status_code=204)


# ---- checkpoints


@router.get("/maps/{map_id}/checkpoints", response_model=list[Checkpoint])
def list_checkpoints(map_id: int, s: Services = Depends(get_services)):
    s.maps.get_map(map_id)
    return s.maps.list_checkpoints(map_id)


@router.put("/checkpoints/{checkpoint_id}", response_model=Checkpoint)
async def set_checkpoint_pose(
    checkpoint_id: int, body: CheckpointPoseUpdate, s: Services = Depends(get_services)
):
    return await run_in_threadpool(s.map_service.set_manual_pose, checkpoint_id, body.pose)


@router.post("/checkpoints/{checkpoint_id}/auto", response_model=Checkpoint)
async def auto_checkpoint(checkpoint_id: int, s: Services = Depends(get_services)):
    checkpoint = s.maps.get_checkpoint(checkpoint_id)
    return await run_in_threadpool(s.map_service.recompute_checkpoint, checkpoint.area_id)


@router.post("/maps/{map_id}/evaluate_pose", response_model=PoseDiagnostics)
async def evaluate_pose(map_id: int, body: EvaluatePoseRequest, s: Services = Depends(get_services)):
    return await run_in_threadpool(s.map_service.evaluate, map_id, body.area_id, body.pose)


@router.put("/maps/{map_id}/checkpoint_order", response_model=list[Checkpoint])
def set_order(map_id: int, body: OrderRequest, s: Services = Depends(get_services)):
    s.maps.get_map(map_id)
    try:
        return s.maps.set_order(map_id, body.ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/maps/{map_id}/route", response_model=PatrolRoute)
async def patrol_route(map_id: int, s: Services = Depends(get_services)):
    return await run_in_threadpool(s.map_service.patrol_route, map_id)


@router.post("/maps/{map_id}/checkpoint_order/auto", response_model=list[Checkpoint])
async def auto_order(map_id: int, s: Services = Depends(get_services)):
    return await run_in_threadpool(s.map_service.auto_order, map_id)


@router.get("/checkpoints/{checkpoint_id}/reference_photo")
def get_reference_photo(checkpoint_id: int, s: Services = Depends(get_services)):
    path = s.maps.reference_photo_path(checkpoint_id)
    if not path or not Path(path).exists():
        raise HTTPException(status_code=404, detail="no reference photo yet")
    return FileResponse(path, media_type="image/jpeg")


@router.post("/checkpoints/{checkpoint_id}/reference_photo", response_model=Checkpoint)
async def upload_reference_photo(
    checkpoint_id: int,
    photo: UploadFile = File(...),
    run_id: str | None = Form(default=None),
    s: Services = Depends(get_services),
):
    data = await photo.read()
    return await run_in_threadpool(s.map_service.save_reference_photo, checkpoint_id, data)
