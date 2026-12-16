"""Resolve Flixtor watch pages and request experimental direct movie casting."""
import asyncio
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import SQLAlchemyError

from ..catalogue import CatalogueService, ProviderError
from ..flixtor_account import FlixtorAccount, FlixtorCredentialError
from ..ha import HACommandUncertain, HAError
from ..identity import account
from ..models import TitleKind, TitleRef
from ..playback import PlaybackError
from ..providers.budget import ProviderBudget
from ..providers.flixtor import FlixtorLookup, FlixtorUnavailable, RESOLUTION_SECONDS, load_credentials
from ..providers.tmdb import TMDBProvider
from ..remote_cast import RemoteAction, RemoteCastView
from ..settings import get_provider_key
from .playback import ItemId, ReceiverId
from .streaming import LaunchBody, _parse

router = APIRouter(prefix="/api/flixtor")
TMDBID = Annotated[int, Path(gt=0, le=2**31 - 1)]


class FlixtorCast(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    kind: Literal["movie"]
    id: int = Field(gt=0, le=2**31 - 1)
    receiver_id: ReceiverId
    registry_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    native_player: bool = False
    replace_playback: bool = False

    def ref(self) -> TitleRef:
        return TitleRef(kind=self.kind, tmdb_id=self.id)


class FlixtorControl(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    action: RemoteAction
    position: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def seek_position(self):
        if (self.position is not None) != (self.action == "seek"):
            raise ValueError("A position is required only for seek")
        return self


def _imdb_id(request: Request, session, ref: TitleRef, *, deadline: float | None = None,
             required: bool = False) -> str | None:
    token = get_provider_key(session, "tmdb")
    budget = ProviderBudget()
    if deadline is not None:
        budget.deadline = deadline
    provider = (TMDBProvider(token, transport=request.app.state.tmdb_transport,
                             budget=budget) if token else None)
    service = CatalogueService(session, provider)
    cached = service.get_cached_detail(ref)
    if cached is not None and cached.external_ids.imdb_id:
        return cached.external_ids.imdb_id
    if provider is None:
        return None
    try:
        return service.detail(ref).external_ids.imdb_id
    except ProviderError:
        if required:
            raise FlixtorUnavailable() from None
        return None


def _sign_in_recorder(session):
    def record():
        try:
            account = session.get(FlixtorAccount, 1)
            if account is not None:
                account.last_successful_connection_at = datetime.now(UTC).replace(tzinfo=None)
                session.commit()
        except SQLAlchemyError:
            session.rollback()
    return record


@router.get("/title/{kind}/{tmdb_id}", response_model=FlixtorLookup)
def title_link(kind: TitleKind, tmdb_id: TMDBID, request: Request):
    ref = TitleRef(kind=kind, tmdb_id=tmdb_id)
    try:
        with request.app.state.session_factory() as session:
            credentials = load_credentials(session, request.app.state.settings)
            if credentials is None:
                return FlixtorLookup(status="not_configured")

            return request.app.state.flixtor.lookup(ref, _imdb_id(request, session, ref), credentials,
                                                    _sign_in_recorder(session))
    except (FlixtorCredentialError, SQLAlchemyError):
        # This optional shortcut must never prevent the manual browser handoff.
        return FlixtorLookup(status="unavailable")


@router.post("/cast")
async def cast(request: Request, body: LaunchBody):
    query = _parse(FlixtorCast, body)
    ref = query.ref()

    def resolve():
        deadline = monotonic() + RESOLUTION_SECONDS
        with request.app.state.session_factory() as session:
            credentials = load_credentials(session, request.app.state.settings)
            if credentials is None:
                raise HTTPException(409, "Save and enable a Flixtor account before casting")
            media = request.app.state.flixtor.playback(
                ref, _imdb_id(request, session, ref, deadline=deadline, required=True), credentials,
                _sign_in_recorder(session), deadline=deadline, native_player=query.native_player)
            if media is None:
                raise HTTPException(
                    409, "Flixtor did not provide a compatible Cast-enabled stream. Use its own player.")
            return credentials.revision, media

    try:
        revision, media = await asyncio.to_thread(resolve)
    except FlixtorUnavailable:
        raise HTTPException(
            503, "Flixtor or its media host is temporarily unavailable. Try again later or use its own player.") from None
    except (FlixtorCredentialError, SQLAlchemyError):
        raise HTTPException(503, "Flixtor account storage is unavailable") from None

    def revalidate_account():
        with request.app.state.session_factory() as session:
            current = load_credentials(session, request.app.state.settings)
            if current is None or current.revision != revision:
                raise HTTPException(409, "The Flixtor account changed. Choose the receiver again.")

    try:
        await request.app.state.playback_service.request_remote(
            query.receiver_id, query.registry_id, media, replace_playback=query.replace_playback,
            owner=account(request).id, ref=ref, before_send=revalidate_account)
    except HACommandUncertain:
        raise HTTPException(
            502, "Home Assistant could not confirm the request. Check the TV before retrying.") from None
    except HAError as error:
        detail = str(error) if query.replace_playback else "This receiver is unavailable or cannot accept this stream"
        raise HTTPException(409, detail) from None
    except PlaybackError as error:
        raise HTTPException(409, str(error)) from None
    except (FlixtorCredentialError, SQLAlchemyError):
        raise HTTPException(503, "Flixtor account storage is unavailable") from None
    return {"status": "requested"}


@router.get("/now-playing", response_model=list[RemoteCastView])
async def now_playing(request: Request):
    return await request.app.state.playback_service.remote_casts(account(request).id)


@router.post("/now-playing/{session_id}/control", status_code=204)
async def control_cast(session_id: ItemId, request: Request, body: LaunchBody):
    command = _parse(FlixtorControl, body)
    try:
        await request.app.state.playback_service.control_remote(account(request).id, session_id,
                                                                command.action, command.position)
    except PlaybackError as error:
        raise HTTPException(409, str(error)) from None
    return Response(status_code=204)
