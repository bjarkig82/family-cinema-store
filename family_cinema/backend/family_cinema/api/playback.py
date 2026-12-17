"""Ingress-only playback endpoints; no arbitrary service, URL or credential access."""
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from starlette.concurrency import run_in_threadpool
from .catalogue import AgePolicy, recheck_age_limit
from ..age_policy import unavailable_title
from ..ha import HAError
from ..identity import CurrentProfile, account
from ..models import CastSessionRecord, DownloadJobRecord, LibraryRecord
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
    action: Literal['pause','play','stop','seek','volume']
    position: float | None = Field(default=None,ge=0,strict=True)
    volume_level: float | None = Field(default=None, ge=0, le=1, strict=True)

    @model_validator(mode='after')
    def control_arguments(self):
        if (self.volume_level is not None) != (self.action == 'volume'):
            raise ValueError('A volume level is required only for volume control')
        if self.position is not None and self.action != 'seek':
            raise ValueError('A position is only allowed for seek')
        return self


@router.get('/receivers')
async def receivers(request: Request):
    try:
        return await request.app.state.playback_service.ha.list_receivers()
    except HAError as error:
        raise HTTPException(503,str(error)) from None


@router.post('/playback/start',status_code=201)
async def start(request: Request,payload: StartRequest,profile_id: CurrentProfile, age: AgePolicy):
    expected = await run_in_threadpool(age.require_record, LibraryRecord, payload.item_id)
    try:
        return await request.app.state.playback_service.start(payload.item_id,payload.receiver_id,
            registry_id=payload.registry_id,resume=payload.resume,profile_id=profile_id,
            authorize=_authorize(request, age, expected))
    except PlaybackError as error:
        raise HTTPException(409,str(error)) from None


@router.post('/playback/jobs/{job_id}/start',status_code=201)
async def start_job(job_id: ItemId,request: Request,payload: ReceiverRequest,profile_id: CurrentProfile, age: AgePolicy):
    expected = await run_in_threadpool(age.require_record, DownloadJobRecord, job_id)
    try:
        return await request.app.state.playback_service.start_job(job_id,payload.receiver_id,
            registry_id=payload.registry_id,resume=payload.resume,profile_id=profile_id,
            authorize=_authorize(request, age, expected))
    except PlaybackError as error:
        raise HTTPException(409,str(error)) from None


def _authorize(request, age, expected):
    def authorize(ref):
        if expected is not None and ref != expected:
            raise unavailable_title()
        recheck_age_limit(request, age)
    return authorize


@router.get('/playback')
def sessions(request: Request, age: AgePolicy):
    return age.filter(request.app.state.playback_service.list_sessions(viewer=account(request).id))


@router.get('/playback/{session_id}')
def status(session_id: ItemId,request: Request, age: AgePolicy):
    age.require_record(CastSessionRecord, session_id)
    try:
        return request.app.state.playback_service.get(session_id, viewer=account(request).id)
    except PlaybackError as error:
        raise HTTPException(404,str(error)) from None


@router.post('/playback/{session_id}/release-idle')
async def release_idle(session_id: ItemId, request: Request, age: AgePolicy):
    await run_in_threadpool(age.require_record, CastSessionRecord, session_id)
    try:
        return await request.app.state.playback_service.release_idle(session_id)
    except PlaybackError as error:
        raise HTTPException(409, str(error)) from None


@router.post('/playback/{session_id}/control')
async def control(session_id: ItemId,request: Request,payload: ControlRequest, age: AgePolicy):
    expected = await run_in_threadpool(age.require_record, CastSessionRecord, session_id)
    try:
        return await request.app.state.playback_service.control(session_id,payload.action,
            payload.volume_level if payload.action == 'volume' else payload.position,
            authorize=_authorize(request, age, expected))
    except PlaybackError as error:
        raise HTTPException(409,str(error)) from None
