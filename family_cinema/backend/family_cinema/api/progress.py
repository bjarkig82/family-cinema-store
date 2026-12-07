"""Household-scoped progress, explicit manual correction, read-only cleanup preview."""
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..library import REF
from ..models import MediaRef
from ..progress import HOUSEHOLD, ProgressError, ProgressService, clock

router = APIRouter(prefix="/api")


class ManualProgress(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ref: MediaRef
    watched: bool = Field(strict=True)


@router.get("/progress")
def get_progress(request: Request, ref: str = Query(max_length=1024)):
    try:
        value = REF.validate_json(ref)
        with request.app.state.session_factory() as db:
            return ProgressService(db).get(HOUSEHOLD, value)
    except (ValidationError, ProgressError):
        raise HTTPException(422, "Choose an exact movie or episode") from None


@router.put("/progress")
def put_progress(request: Request, payload: ManualProgress):
    try:
        with request.app.state.session_factory() as db:
            return ProgressService(db).manual_mark(HOUSEHOLD, payload.ref, payload.watched)
    except ProgressError:
        raise HTTPException(422, "Choose an exact movie or episode") from None


@router.get("/retention/preview")
def preview(request: Request):
    return request.app.state.retention_service.candidates(clock())
