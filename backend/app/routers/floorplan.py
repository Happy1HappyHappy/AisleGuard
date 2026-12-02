"""Floor plan layer for a map (docs/interfaces.md §3.8)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Response, UploadFile
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from ..deps import Services, get_services
from ..floorplan import FloorPlan, FloorPlanUpdate

router = APIRouter(prefix="/api/maps/{map_id}/floorplan", tags=["floorplan"])

# The file is served from the API origin; an uploaded SVG must not be able to run script
# if someone opens it directly. The dashboard draws it through <image>, which never does.
SAFE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:",
    "X-Content-Type-Options": "nosniff",
}


@router.get("", response_model=FloorPlan)
def get_floorplan(map_id: int, s: Services = Depends(get_services)):
    return s.floorplans.get(map_id)


@router.put("", response_model=FloorPlan)
async def upload_floorplan(map_id: int, file: UploadFile = File(...), s: Services = Depends(get_services)):
    data = await file.read()
    return await run_in_threadpool(s.floorplans.save, map_id, file.filename or "", data)


@router.patch("", response_model=FloorPlan)
def update_floorplan(map_id: int, body: FloorPlanUpdate, s: Services = Depends(get_services)):
    return s.floorplans.update(map_id, body)


@router.delete("", status_code=204)
def delete_floorplan(map_id: int, s: Services = Depends(get_services)):
    s.floorplans.delete(map_id)
    return Response(status_code=204)


@router.get("/file")
def floorplan_file(map_id: int, s: Services = Depends(get_services)):
    path, media_type, filename = s.floorplans.file(map_id)
    return FileResponse(path, media_type=media_type, headers=SAFE_HEADERS, filename=filename,
                        content_disposition_type="inline")
