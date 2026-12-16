"""Ingress-only authorized acquisition job controls."""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field

from ..acquisition import JobError
from ..identity import require_admin
from ..models import JobIntent, MediaRef

router = APIRouter(prefix="/api/jobs")
JobId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ref: MediaRef
    source_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    intent: JobIntent = "watch_and_save"


@router.get("")
def list_jobs(request: Request):
    return request.app.state.job_service.list_jobs()


@router.post("", status_code=201)
async def enqueue_job(request: Request, payload: JobRequest):
    try:
        return await request.app.state.job_service.enqueue(payload.ref, payload.source_id, payload.intent)
    except JobError as error:
        raise HTTPException(409, str(error)) from None


@router.post("/{job_id}/cancel", dependencies=[Depends(require_admin)])
async def cancel_job(job_id: JobId, request: Request):
    try:
        request.app.state.job_service.cancel(job_id)
        return {"id": job_id}
    except JobError as error:
        raise HTTPException(409, str(error)) from None


@router.post("/{job_id}/retry", dependencies=[Depends(require_admin)])
async def retry_job(job_id: JobId, request: Request):
    try:
        return await request.app.state.job_service.retry(job_id)
    except JobError as error:
        raise HTTPException(409, str(error)) from None
