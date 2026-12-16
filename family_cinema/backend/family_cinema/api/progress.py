"""Personal watch progress and administrator cleanup controls."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..library import REF
from ..identity import CurrentProfile, require_admin
from ..models import MediaRef
from ..progress import HOUSEHOLD, ProgressError, ProgressService, clock
from ..storage import STORAGE_LOCK

router = APIRouter(prefix="/api")


class ManualProgress(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ref: MediaRef
    watched: bool = Field(strict=True)


@router.get("/progress")
def get_progress(request: Request, profile_id: CurrentProfile, ref: str = Query(max_length=1024)):
    try:
        value = REF.validate_json(ref)
        with request.app.state.session_factory() as db:
            return ProgressService(db).get(profile_id, value)
    except (ValidationError, ProgressError):
        raise HTTPException(422, "Choose an exact movie or episode") from None


@router.put("/progress")
def put_progress(request: Request, payload: ManualProgress, profile_id: CurrentProfile):
    try:
        with request.app.state.session_factory() as db:
            return ProgressService(db).manual_mark(profile_id, payload.ref, payload.watched)
    except ProgressError:
        raise HTTPException(422, "Choose an exact movie or episode") from None


@router.get("/retention/preview", dependencies=[Depends(require_admin)])
def preview(request: Request):
    return request.app.state.retention_service.candidates(clock())


@router.get("/retention/household-protection", dependencies=[Depends(require_admin)])
def household_protection(request: Request, ref: str = Query(max_length=1024)):
    try:
        with request.app.state.session_factory() as db:
            row = ProgressService(db).record(HOUSEHOLD, REF.validate_json(ref))
            return {"protected": bool(row and row.status == "partial" and not row.legacy_protection_cleared)}
    except (ValidationError, ProgressError):
        raise HTTPException(422, "Choose an exact movie or episode") from None


@router.delete("/retention/household-protection", status_code=204, dependencies=[Depends(require_admin)])
def clear_household_protection(request: Request, ref: str = Query(max_length=1024)):
    try:
        with STORAGE_LOCK, request.app.state.session_factory.begin() as db:
            row = ProgressService(db).record(HOUSEHOLD, REF.validate_json(ref))
            if row and row.status == "partial":
                row.legacy_protection_cleared = True
        return Response(status_code=204)
    except (ValidationError, ProgressError):
        raise HTTPException(422, "Choose an exact movie or episode") from None
