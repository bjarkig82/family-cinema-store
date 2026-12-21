"""Household Plex settings and provider links for a film, series, or episode."""
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import BaseModel, Field
from sqlalchemy import text, update
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from ..catalogue import CatalogueService, ProviderError
from ..identity import Admin, account
from ..models import EpisodeRef, TitleKind, TitleRef
from ..plex_account import (
    PlexAccount, PlexCredentialError, PlexStatus, expire_plex_token, plex_client_id, read_plex_token, save_plex_token,
)
from ..providers.budget import ProviderBudget, QUEUE_SECONDS
from ..relay_discovery import RelayProblem
from ..providers.plex import PlexAuthorizationExpired, PlexMatch, PlexPin, PlexUnauthorized, PlexUnavailable
from .catalogue import AgePolicy, Service, TMDBID

router = APIRouter(prefix="/api")
SETTINGS = "/settings/plex"
CAST_SETTINGS = SETTINGS + "/cast"
Season = Annotated[int, Path(ge=0, le=2**31 - 1)]
Episode = Annotated[int, Path(gt=0, le=2**31 - 1)]


class PlexSettings(BaseModel):
    status: PlexStatus = "disconnected"
    can_manage: bool
    authorization_url: str | None = None


class PlexCastSettings(BaseModel):
    configured: bool
    relay_problem: RelayProblem | None = None
    enabled: bool = False
    assigned: bool = False
    authorization_url: str | None = None


class PlexLookup(BaseModel):
    status: Literal["found", "not_found", "disconnected", "unavailable"]
    matches: list[PlexMatch] = Field(default_factory=list)


@dataclass(frozen=True)
class Authorization:
    owner: str
    client_id: str
    pin: PlexPin
    cast: bool = False


class PlexAuthorization:
    def __init__(self):
        self.lock = Lock()
        self.pending: Authorization | None = None

    def active(self) -> Authorization | None:
        if self.pending and self.pending.pin.expires <= monotonic():
            self.pending = None
        return self.pending


def _settings(state, owner: str | None, active: Authorization | None) -> PlexSettings:
    with state.session_factory() as session:
        row = session.get(PlexAccount, 1)
        return PlexSettings(
            status=row.status if row else "disconnected",
            can_manage=owner is not None,
            authorization_url=(active.pin.url(active.client_id)
                               if active and not active.cast and active.owner == owner else None),
        )


def _cast_settings(state, owner: str | None, active: Authorization | None) -> PlexCastSettings:
    if owner is None:
        return PlexCastSettings(configured=False)
    with state.session_factory() as session:
        row = session.get(PlexAccount, 1)
        assigned = row.cast_profile_id if row else None
        return PlexCastSettings(
            configured=state.plex_relay.origin is not None,
            relay_problem=None if state.plex_relay.origin else state.plex_relay.problem or "relay_unavailable",
            enabled=assigned == owner and row.status == "connected",
            assigned=assigned is not None,
            authorization_url=(active.pin.url(active.client_id)
                               if active and active.cast and active.owner == owner else None),
        )


@router.get(SETTINGS, response_model=PlexSettings)
def settings(request: Request, admin: Admin):
    if not admin:
        return PlexSettings(can_manage=False)
    state = request.app.state
    try:
        with state.plex_authorization.lock:
            return _settings(state, account(request).id, state.plex_authorization.active())
    except SQLAlchemyError:
        raise HTTPException(503, "Plex credential storage is unavailable.") from None


@router.get(CAST_SETTINGS, response_model=PlexCastSettings)
async def cast_settings(request: Request, admin: Admin):
    state = request.app.state
    await state.plex_relay.resolve()

    def read():
        with state.plex_authorization.lock:
            return _cast_settings(state, account(request).id if admin else None, state.plex_authorization.active())

    try:
        return await run_in_threadpool(read)
    except SQLAlchemyError:
        raise HTTPException(503, "Plex credential storage is unavailable.") from None


def _change_settings(state, owner: str, method: str, cast: bool = False):
    flow = state.plex_authorization
    if not flow.lock.acquire(timeout=QUEUE_SECONDS):
        raise HTTPException(503, "Another Plex settings request is still running. Try again shortly.")
    try:
        active = flow.active()
        if method == "DELETE":
            with state.session_factory.begin() as session:
                if cast:
                    session.execute(update(PlexAccount).where(PlexAccount.cast_profile_id == owner)
                                    .values(cast_profile_id=None))
                else:
                    session.execute(update(PlexAccount).values(
                        token_ciphertext=None, reauthorization_required=False, cast_profile_id=None,
                    ))
            if not cast or (active and active.cast and active.owner == owner):
                flow.pending = None
        elif method == "POST":
            if active and (active.owner != owner or active.cast != cast):
                raise HTTPException(409, "Finish the current Plex sign-in before starting another one.")
            if cast:
                view = _cast_settings(state, owner, active)
                if not view.configured or (view.assigned and not view.enabled):
                    raise HTTPException(409, "Plex casting is unavailable for this profile.")
            if not active:
                with state.session_factory.begin() as session:
                    client_id = plex_client_id(session)
                flow.pending = Authorization(owner, client_id, state.plex.start(client_id), cast)
        elif active and active.owner == owner and active.cast == cast:
            try:
                token = state.plex.token(active.client_id, active.pin)
            except PlexAuthorizationExpired:
                flow.pending = None
            else:
                if token is not None:
                    with state.session_factory.begin() as session:
                        session.execute(text("BEGIN IMMEDIATE"))
                        row = session.get(PlexAccount, 1)
                        if row is None or row.client_id != active.client_id:
                            raise HTTPException(409, "The Plex settings changed. Start a new connection.")
                        save_plex_token(session, state.settings.data_dir, row, token)
                        row.cast_profile_id = owner if cast else None
                    flow.pending = None
        return (_cast_settings if cast else _settings)(state, owner, flow.pending)
    except (PlexCredentialError, SQLAlchemyError):
        raise HTTPException(503, "Plex credential storage is unavailable.") from None
    except PlexUnavailable:
        raise HTTPException(503, "Plex sign-in is temporarily unavailable. Try again shortly.") from None
    finally:
        flow.lock.release()


@router.api_route(SETTINGS, methods=["POST", "PUT", "DELETE"], response_model=PlexSettings)
async def change_settings(request: Request, admin: Admin):
    return await _apply_settings(request, admin, cast=False)


@router.api_route(CAST_SETTINGS, methods=["POST", "PUT", "DELETE"], response_model=PlexCastSettings)
async def change_cast_settings(request: Request, admin: Admin):
    return await _apply_settings(request, admin, cast=True)


async def _apply_settings(request: Request, admin: bool, cast: bool):
    if not admin or request.headers.get("x-family-cinema-plex") != "1":
        raise HTTPException(403, "Use Family Cinema Settings as an administrator to manage Plex.")
    if request.query_params:
        raise HTTPException(422, "Plex settings actions take no parameters.")
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(422, "Plex settings actions take no parameters.")
    state = request.app.state
    if cast:
        await state.plex_relay.resolve()
    result = await run_in_threadpool(_change_settings, state, account(request).id, request.method, cast)
    await state.plex_relay.revoke_invalid()
    return result


def lookup_plex(state, service: CatalogueService, ref: TitleRef, episode: EpisodeRef | None = None, *,
                budget: ProviderBudget | None = None) -> PlexLookup:
    try:
        with state.session_factory() as session:
            row = session.get(PlexAccount, 1)
            if row is None or row.token_ciphertext is None:
                return PlexLookup(status="disconnected")
            token = read_plex_token(row, state.settings.data_dir)
        detail = service.get_cached_detail(ref) or service.detail(ref)
        try:
            matches, incomplete = state.plex.lookup(row.client_id, token, detail, episode, budget=budget)
        except PlexUnauthorized:
            with state.session_factory.begin() as session:
                expire_plex_token(session, row.token_ciphertext)
            return PlexLookup(status="disconnected")
        with state.session_factory() as session:
            current = session.get(PlexAccount, 1)
            if current is None or current.token_ciphertext != row.token_ciphertext:
                return PlexLookup(status="disconnected")
        if matches:
            return PlexLookup(status="found", matches=matches)
        return PlexLookup(status="unavailable" if incomplete else "not_found")
    except (PlexCredentialError, PlexUnavailable, ProviderError, SQLAlchemyError):
        return PlexLookup(status="unavailable")


@router.get("/plex/title/{kind}/{tmdb_id}", response_model=PlexLookup)
def title(request: Request, kind: TitleKind, tmdb_id: TMDBID, service: Service, age: AgePolicy):
    ref = TitleRef(kind=kind, tmdb_id=tmdb_id)
    age.require(ref)
    return lookup_plex(request.app.state, service, ref)


@router.get("/plex/title/tv/{tmdb_id}/{season}/{episode}", response_model=PlexLookup)
def episode_title(request: Request, tmdb_id: TMDBID, season: Season, episode: Episode, service: Service, age: AgePolicy):
    ref = TitleRef(kind="tv", tmdb_id=tmdb_id)
    age.require(ref)
    return lookup_plex(request.app.state, service, ref, EpisodeRef(series=ref, season=season, episode=episode))
