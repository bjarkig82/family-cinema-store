"""Ingress-only playback endpoints; no arbitrary service, URL or credential access."""
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field

from ..ha import HAError
from ..playback import PlaybackError

router = APIRouter(prefix='/api')
ItemId = Annotated[str, Path(pattern=r'^[0-9a-f]{32}$')]
ReceiverId = Annotated[str, Field(pattern=r'^media_player\.[a-z0-9_]+$',max_length=255)]


class ReceiverRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    receiver_id: ReceiverId | None = None
    registry_id: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9_-]{1,128}$')
    resume: bool = Field(default=False, strict=True)


class StartRequest(ReceiverRequest):
    item_id: str = Field(pattern=r'^[0-9a-f]{32}$')


class ControlRequest(BaseModel):
    model_config = ConfigDict(extra='forbid',allow_inf_nan=False)
    action: Literal['pause','play','stop','seek']
    position: float | None = Field(default=None,ge=0,strict=True)


@router.get('/receivers')
async def receivers(request: Request):
    try:
        return await request.app.state.playback_service.ha.list_receivers()
    except HAError as error:
        raise HTTPException(503,str(error)) from None


@router.post('/playback/start',status_code=201)
async def start(request: Request,payload: StartRequest):
    try:
        return await request.app.state.playback_service.start(payload.item_id,payload.receiver_id,registry_id=payload.registry_id,resume=payload.resume)
    except PlaybackError as error:
        raise HTTPException(409,str(error)) from None


@router.post('/playback/jobs/{job_id}/start',status_code=201)
async def start_job(job_id: ItemId,request: Request,payload: ReceiverRequest):
    try:
        return await request.app.state.playback_service.start_job(job_id,payload.receiver_id,registry_id=payload.registry_id,resume=payload.resume)
    except PlaybackError as error:
        raise HTTPException(409,str(error)) from None


@router.get('/playback')
async def sessions(request: Request):
    return request.app.state.playback_service.list_sessions()


@router.get('/playback/{session_id}')
async def status(session_id: ItemId,request: Request):
    try:
        return request.app.state.playback_service.get(session_id)
    except PlaybackError as error:
        raise HTTPException(404,str(error)) from None


@router.post('/playback/{session_id}/release-idle')
async def release_idle(session_id: ItemId, request: Request):
    try:
        return await request.app.state.playback_service.release_idle(session_id)
    except PlaybackError as error:
        raise HTTPException(409, str(error)) from None


@router.post('/playback/{session_id}/control')
async def control(session_id: ItemId,request: Request,payload: ControlRequest):
    try:
        return await request.app.state.playback_service.control(session_id,payload.action,payload.position)
    except PlaybackError as error:
        raise HTTPException(409,str(error)) from None
