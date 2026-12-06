"""Patrol runs, ground truth and metrics (docs/interfaces.md §3.5, §3.7)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse

from ..deps import Services, get_services
from ..evaluation import compute_metrics
from ..patrol_store import CheckpointResult, GroundTruth, Run, RunCreate

router = APIRouter(prefix="/api", tags=["runs"])


@router.post("/runs", status_code=201, response_model=Run)
async def start_run(body: RunCreate, s: Services = Depends(get_services)):
    return await s.patrol.start_run(body)


@router.get("/runs", response_model=list[Run])
def list_runs(map_id: int | None = None, s: Services = Depends(get_services)):
    return s.store.list_runs(map_id)


@router.get("/runs/{run_id}", response_model=Run)
def get_run(run_id: int, s: Services = Depends(get_services)):
    return s.store.get_run(run_id)


@router.post("/runs/{run_id}/cancel", response_model=Run)
async def cancel_run(run_id: int, s: Services = Depends(get_services)):
    return await s.patrol.cancel_run(run_id)


@router.post("/runs/{run_id}/checkpoints/{checkpoint_id}/photo", status_code=201)
async def upload_observation_photo(
    run_id: int,
    checkpoint_id: int,
    photo: UploadFile = File(...),
    s: Services = Depends(get_services),
):
    """The camera photo the robot took while observing this checkpoint in this run."""
    data = await photo.read()
    url = await s.patrol.save_observation_photo(run_id, checkpoint_id, data)
    return {"photo_url": url}


@router.get("/runs/{run_id}/checkpoints/{checkpoint_id}/photo")
def observation_photo(run_id: int, checkpoint_id: int, s: Services = Depends(get_services)):
    path = s.store.observation_photo_path(run_id, checkpoint_id)
    if not path or not Path(path).exists():
        raise HTTPException(status_code=404, detail="no photo for this checkpoint in this run")
    return FileResponse(path, media_type="image/jpeg")


@router.put("/results/{result_id}/ground_truth", response_model=CheckpointResult)
def set_ground_truth(result_id: int, body: GroundTruth, s: Services = Depends(get_services)):
    return s.store.set_ground_truth(result_id, body)


@router.get("/metrics")
def metrics(map_id: int | None = None, s: Services = Depends(get_services)):
    return compute_metrics(s.store, map_id)
