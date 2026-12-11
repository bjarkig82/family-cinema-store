"""Administrator-managed local Flixtor account settings."""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError

from ..flixtor_account import (
    FlixtorAccount, FlixtorCredentialError, FlixtorSettings, FlixtorSettingsError,
    FlixtorUpdate, public_settings, remove_flixtor_settings, save_flixtor_settings,
)
from .connections import Admin

router = APIRouter(prefix="/api/settings/flixtor")


def authorize_write(request: Request, admin: Admin) -> None:
    if not admin or request.headers.get("x-family-cinema-flixtor") != "1":
        raise HTTPException(403, "Use Family Cinema Settings as an administrator to manage Flixtor.")
    if request.query_params:
        raise HTTPException(422, "Flixtor settings take no query parameters.")


@router.get("", response_model=FlixtorSettings)
def read_settings(request: Request, admin: Admin):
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
            return save_flixtor_settings(session, request.app.state.settings.data_dir, update)
    except FlixtorSettingsError as error:
        raise HTTPException(422, str(error)) from None
    except (SQLAlchemyError, FlixtorCredentialError):
        raise HTTPException(503, "Flixtor credential storage is unavailable.") from None


@router.delete("", response_model=FlixtorSettings, dependencies=[Depends(authorize_write)])
def delete_settings(request: Request):
    try:
        with request.app.state.session_factory.begin() as session:
            remove_flixtor_settings(session)
    except SQLAlchemyError:
        raise HTTPException(503, "Flixtor credential storage is unavailable.") from None
    return public_settings(None)
