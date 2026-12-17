"""Resolve Flixtor watch pages and request experimental direct movie and episode casting."""
import asyncio
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import SQLAlchemyError

from ..catalogue import CatalogueService, ProviderError
from ..flixtor_account import FlixtorAccount, FlixtorCredentialError
from ..ha import HACommandUncertain, HAError
from ..identity import CurrentProfile, account
from ..models import EpisodeRef, TitleKind, TitleRef
from ..playback import PlaybackError
from ..providers.budget import ProviderBudget
from ..providers.flixtor import FlixtorLookup, FlixtorUnavailable, RESOLUTION_SECONDS, load_credentials
from ..providers.tmdb import TMDBProvider
from ..remote_cast import RemoteCastView, RemoteControl
from ..settings import get_provider_key
from .catalogue import AgePolicy, recheck_age_limit
from .playback import ItemId, ReceiverId
from .streaming import LaunchBody, _parse

router = APIRouter(prefix="/api/flixtor")
TMDBID = Annotated[int, Path(gt=0, le=2**31 - 1)]


class FlixtorCast(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    kind: TitleKind
    id: int = Field(gt=0, le=2**31 - 1)
    # A series cast names one exact episode; a movie names neither.
    season: int | None = Field(default=None, ge=0, le=2**31 - 1)
    episode: int | None = Field(default=None, gt=0, le=2**31 - 1)
    receiver_id: ReceiverId
    registry_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    native_player: bool = False
    replace_playback: bool = False
    # Omission keeps ordinary Cast's automatic resume when a checkpoint exists.
    # An explicit resume request must have a checkpoint for this source.
    resume: bool | None = None

    @model_validator(mode="after")
    def exact_item(self):
        exact = self.season is not None and self.episode is not None
        if self.kind == "movie" and (self.season is not None or self.episode is not None):
            raise ValueError("Movies have no season or episode")
        if self.kind == "tv" and not exact:
            raise ValueError("Select an exact episode before casting a series.")
        return self

    def ref(self) -> TitleRef | EpisodeRef:
        title = TitleRef(kind=self.kind, tmdb_id=self.id)
        if self.kind == "tv":
            return EpisodeRef(series=title, season=self.season, episode=self.episode)
        return title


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
def title_link(kind: TitleKind, tmdb_id: TMDBID, request: Request, age: AgePolicy):
    ref = TitleRef(kind=kind, tmdb_id=tmdb_id)
    age.require(ref)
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
async def cast(request: Request, body: LaunchBody, age: AgePolicy, profile_id: CurrentProfile):
    query = _parse(FlixtorCast, body)
    ref = query.ref()
    await asyncio.to_thread(age.require, ref)

    def resolve():
        deadline = monotonic() + RESOLUTION_SECONDS
        with request.app.state.session_factory() as session:
            credentials = load_credentials(session, request.app.state.settings)
            if credentials is None:
                raise HTTPException(409, "Save and enable a Flixtor account before casting")
            title = ref.series if isinstance(ref, EpisodeRef) else ref
            media = request.app.state.flixtor.playback(
                ref, _imdb_id(request, session, title, deadline=deadline, required=True), credentials,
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
        recheck_age_limit(request, age)
        with request.app.state.session_factory() as session:
            current = load_credentials(session, request.app.state.settings)
            if current is None or current.revision != revision:
                raise HTTPException(409, "The Flixtor account changed. Choose the receiver again.")

    try:
        session_id = await request.app.state.playback_service.request_remote(
            query.receiver_id, query.registry_id, media, replace_playback=query.replace_playback,
            owner=profile_id, ref=ref, before_send=revalidate_account, resume=query.resume)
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
    return {"status": "requested", "session_id": session_id}


@router.get("/now-playing", response_model=list[RemoteCastView])
async def now_playing(request: Request, age: AgePolicy):
    casts = await request.app.state.playback_service.remote_casts(account(request).id)
    return await asyncio.to_thread(age.filter, casts)


@router.post("/now-playing/{session_id}/control", status_code=204)
async def control_cast(session_id: ItemId, request: Request, body: LaunchBody, age: AgePolicy):
    command = _parse(RemoteControl, body)
    playback, owner = request.app.state.playback_service, account(request).id
    try:
        if age.limit is not None:
            await asyncio.to_thread(age.require, playback.remote_ref(owner, session_id))
        await playback.control_remote(owner, session_id, command.action, command.position)
    except PlaybackError as error:
        raise HTTPException(409, str(error)) from None
    return Response(status_code=204)
