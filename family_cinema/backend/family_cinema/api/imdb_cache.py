"""Administrator controls for the fixed-source, opt-in IMDb dataset cache."""
from datetime import datetime
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from .connections import Admin
from ..imdb_cache import CacheActionError


async def authorize(request: Request, admin: Admin):
    if not admin:
        raise HTTPException(403, "Administrator access required")
    if request.method == "POST" and request.headers.get("x-family-cinema-imdb") != "1":
        raise HTTPException(403, "Use Family Cinema Settings to manage the IMDb ratings cache")
    if request.query_params or request.headers.get("content-encoding", "identity") != "identity":
        raise HTTPException(400, "This IMDb cache action takes no parameters")
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(400, "This IMDb cache action takes no parameters")


router = APIRouter(prefix="/api/settings/imdb-cache", dependencies=[Depends(authorize)])


class CacheStatus(BaseModel):
    enabled: bool
    status: Literal["disabled", "scheduled", "refreshing", "ready", "error"]
    rows: int
    updated_at: datetime | None
    last_checked_at: datetime | None
    next_refresh_at: datetime | None
    error: Literal["unavailable", "invalid_dataset", "insufficient_space", "interrupted", "busy"] | None
    can_manage: bool


def _status(service, action=None):
    try:
        if action == "refresh":
            service.request_refresh()
        elif action:
            service.set_enabled(action == "enable")
        return service.status()
    except CacheActionError as exc:
        raise HTTPException(exc.status_code, str(exc)) from None
    except (OSError, sqlite3.Error):
        raise HTTPException(503, "IMDb cache controls are temporarily unavailable") from None


@router.get("", response_model=CacheStatus)
def status(request: Request):
    return _status(request.app.state.imdb_cache)


@router.post("/{action}", response_model=CacheStatus)
def change(request: Request, action: Literal["enable", "disable", "refresh"]):
    return _status(request.app.state.imdb_cache, action)
