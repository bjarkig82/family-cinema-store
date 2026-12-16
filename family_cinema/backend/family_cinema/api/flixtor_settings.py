"""Administrator-managed local Flixtor account settings."""
import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from httpx import Client, HTTPError
from sqlalchemy.exc import SQLAlchemyError

from ..flixtor_account import (
    FlixtorAccount, FlixtorCredentialError, FlixtorRevisionError, FlixtorSettings, FlixtorSettingsError,
    FlixtorUpdate, public_settings, remove_flixtor_settings, save_flixtor_settings,
)
from .connections import Admin

router = APIRouter(prefix="/api/settings/flixtor")
# Account access first passes the application's Supervisor version and role check.
MINIMUM_SUPERVISOR = (2026, 10, 2)


def can_manage_flixtor(request: Request, admin: Admin) -> bool:
    token = request.app.state.settings.supervisor_token
    if not admin or not token:
        return False
    try:
        # /info is available to installed apps without extra Supervisor API
        # permissions. Route access depends on the installed stable version.
        with Client(timeout=2, trust_env=False, follow_redirects=False) as client:
            response = client.get("http://supervisor/info",
                                  headers={"Authorization": f"Bearer {token.get_secret_value()}"})
            response.raise_for_status()
            payload = response.json()
        if payload["result"] != "ok":
            return False
        match = re.fullmatch(r"([0-9]{4})\.(1[0-2]|[1-9])\.(0|[1-9][0-9]{0,2})", payload["data"]["supervisor"])
        return match is not None and tuple(map(int, match.groups())) >= MINIMUM_SUPERVISOR
    except (HTTPError, ValueError, TypeError, KeyError):
        return False


FlixtorAdmin = Annotated[bool, Depends(can_manage_flixtor)]


def authorize_write(request: Request, admin: FlixtorAdmin) -> None:
    if not admin or request.headers.get("x-family-cinema-flixtor") != "1":
        raise HTTPException(403, "Use Family Cinema Settings as an administrator to manage Flixtor.")
    if request.query_params:
        raise HTTPException(422, "Flixtor settings take no query parameters.")


@router.get("", response_model=FlixtorSettings)
def read_settings(request: Request, admin: FlixtorAdmin):
    if not admin:
        return FlixtorSettings(can_manage=False)
    try:
        with request.app.state.session_factory() as session:
            return public_settings(session.get(FlixtorAccount, 1))
    except SQLAlchemyError:
        raise HTTPException(503, "Flixtor credential storage is unavailable.") from None


@router.put("", response_model=FlixtorSettings, dependencies=[Depends(authorize_write)])
def update_settings(request: Request, update: FlixtorUpdate):
    try:
        with request.app.state.session_factory.begin() as session:
            return save_flixtor_settings(session, request.app.state.settings.data_dir, update,
                                         request.headers.get("if-match"))
    except FlixtorRevisionError:
        raise HTTPException(412, "Reload Flixtor settings before trying again.") from None
    except FlixtorSettingsError as error:
        raise HTTPException(422, str(error)) from None
    except (SQLAlchemyError, FlixtorCredentialError):
        raise HTTPException(503, "Flixtor credential storage is unavailable.") from None


@router.delete("", response_model=FlixtorSettings, dependencies=[Depends(authorize_write)])
def delete_settings(request: Request):
    try:
        with request.app.state.session_factory.begin() as session:
            remove_flixtor_settings(session, request.headers.get("if-match"))
    except FlixtorRevisionError:
        raise HTTPException(412, "Reload Flixtor settings before trying again.") from None
    except SQLAlchemyError:
        raise HTTPException(503, "Flixtor credential storage is unavailable.") from None
    return public_settings(None)
