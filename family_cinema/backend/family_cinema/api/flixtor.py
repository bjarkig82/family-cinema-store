"""Resolve Flixtor watch pages and request experimental direct movie and episode casting."""
import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import SQLAlchemyError

from ..catalogue import CatalogueService, ProviderError
from ..flixtor_account import FlixtorAccount, FlixtorCredentialError
from ..ha import HACommandUncertain, HAError
from ..identity import CurrentProfile, account
from ..models import EpisodeRef, TitleKind, TitleRef
from ..playback import PlaybackError, PlaybackService, RemoteRestart
from ..plex_relay import RELAY_REQUIRED, PlexRelayError
from ..providers.budget import ProviderBudget
from ..providers.flixtor_subtitles import CaptionChoice, choose_caption, subtitle_master, subtitle_playlist
from ..providers.flixtor import FlixtorLookup, FlixtorUnavailable, RESOLUTION_SECONDS, load_credentials
from ..providers.tmdb import TMDBProvider
from ..remote_cast import RemoteCastView, RemoteControl, SubtitleState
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
    # A caption label from the subtitle list. Optional means "use it if still offered".
    subtitles: str | None = Field(default=None, min_length=1, max_length=64)
    subtitles_optional: bool = False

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


class SubtitleOptions(BaseModel):
    available: bool
    choices: list[CaptionChoice]


class SubtitleChange(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    # A caption label from the session's choices, or null for Off.
    subtitles: str | None = Field(min_length=1, max_length=64)


NO_SUBTITLES = "These subtitles are no longer offered. Choose again."
SUBTITLES_UNSUPPORTED = "These subtitles can't be added to this stream. Cast without subtitles."


def _imdb_id(state, session, ref: TitleRef, *, deadline: float | None = None,
             required: bool = False) -> str | None:
    token = get_provider_key(session, "tmdb")
    budget = ProviderBudget()
    if deadline is not None:
        budget.deadline = deadline
    provider = (TMDBProvider(token, transport=state.tmdb_transport,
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

            return request.app.state.flixtor.lookup(ref, _imdb_id(request.app.state, session, ref), credentials,
                                                    _sign_in_recorder(session))
    except (FlixtorCredentialError, SQLAlchemyError):
        # This optional shortcut must never prevent the manual browser handoff.
        return FlixtorLookup(status="unavailable")


async def _resolve_media(state, query: FlixtorCast):
    """Resolve the stream for a cast and, with a caption chosen, issue its relay playlists.

    Returns (account revision, media, lease revoke or None, subtitle state).
    """
    ref = query.ref()
    relay = state.plex_relay
    if query.subtitles:
        await relay.resolve()

    def resolve():
        deadline = monotonic() + RESOLUTION_SECONDS
        with state.session_factory() as session:
            credentials = load_credentials(session, state.settings)
            if credentials is None:
                raise HTTPException(409, "Save and enable a Flixtor account before casting")
            title = ref.series if isinstance(ref, EpisodeRef) else ref
            stream = state.flixtor.cast_stream(
                ref, _imdb_id(state, session, title, deadline=deadline, required=True), credentials,
                _sign_in_recorder(session), deadline=deadline, native_player=query.native_player)
            if stream is None:
                raise HTTPException(
                    409, "Flixtor did not provide a compatible Cast-enabled stream. Use its own player.")
            track = None
            if query.subtitles:
                track = choose_caption(list(stream.captions), query.subtitles)
                if track is None and not query.subtitles_optional:
                    raise HTTPException(409, NO_SUBTITLES)
                if track is not None and relay.origin is None:
                    if not query.subtitles_optional:
                        raise HTTPException(409, RELAY_REQUIRED)
                    track = None
                if track is not None and stream.duration is None:
                    # The subtitle playlist needs the video's length; Off still casts.
                    if not query.subtitles_optional:
                        raise HTTPException(409, SUBTITLES_UNSUPPORTED)
                    track = None
            return credentials.revision, stream, track

    try:
        revision, stream, track = await asyncio.to_thread(resolve)
    except FlixtorUnavailable:
        raise HTTPException(
            503, "Flixtor or its media host is temporarily unavailable. Try again later or use its own player.") from None
    except (FlixtorCredentialError, SQLAlchemyError):
        raise HTTPException(503, "Flixtor account storage is unavailable") from None

    def valid() -> bool:
        try:
            with state.session_factory() as session:
                current = load_credentials(session, state.settings)
                return current is not None and current.revision == revision
        except Exception:
            return False

    media, revoke = stream.media, None
    if track is not None:
        try:
            media, revoke = await relay.issue_playlists(
                subtitle_master(stream.playlist, stream.media.url, track.label),
                subtitle_playlist(track.url, stream.duration), query.native_player, valid)
        except PlexRelayError as error:
            if not query.subtitles_optional:
                raise HTTPException(409, str(error)) from None
            # A remembered choice never blocks a resume; no lease was issued.
            track = None
    subtitles = SubtitleState(available=relay.origin is not None, active=track.label if track else None,
                              choices=tuple(item.label for item in stream.captions))
    return revision, media, revoke, subtitles


async def _request_cast(state, query: FlixtorCast, owner: str, *, check: Callable[[], None],
                        restart: RemoteRestart | None = None, previous_id: str | None = None) -> str:
    """Resolve and cast. check runs just before the TV is sent anything and raises to refuse."""
    revision, media, revoke, subtitles = await _resolve_media(state, query)

    def revalidate_account():
        check()
        with state.session_factory() as session:
            current = load_credentials(session, state.settings)
            if current is None or current.revision != revision:
                raise HTTPException(409, "The Flixtor account changed. Choose the receiver again.")

    keep_lease = False
    try:
        result = await state.playback_service.request_remote(
            query.receiver_id, query.registry_id, media, replace_playback=query.replace_playback,
            owner=owner, ref=query.ref(), before_send=revalidate_account, resume=query.resume,
            revoke=revoke, subtitles=subtitles,
            session_id=restart.cast.view.id if restart is not None else None,
            restart_at=restart.point if restart is not None else None,
            replaces=restart.cast if restart is not None else None, previous_id=previous_id)
        keep_lease = True
    except HACommandUncertain:
        # The receiver may already have received the command.
        keep_lease = True
        raise HTTPException(
            502, "Home Assistant could not confirm the request. Check the TV before retrying.") from None
    except HAError as error:
        detail = str(error) if query.replace_playback else "This receiver is unavailable or cannot accept this stream"
        raise HTTPException(409, detail) from None
    except PlaybackError as error:
        raise HTTPException(409, str(error)) from None
    except (FlixtorCredentialError, SQLAlchemyError):
        raise HTTPException(503, "Flixtor account storage is unavailable") from None
    finally:
        if not keep_lease and revoke is not None:
            revoke()
    return result


@router.post("/cast")
async def cast(request: Request, body: LaunchBody, age: AgePolicy, profile_id: CurrentProfile):
    query = _parse(FlixtorCast, body)
    await asyncio.to_thread(age.require, query.ref())
    session_id = await _request_cast(request.app.state, query, profile_id,
                                     check=partial(recheck_age_limit, request, age))
    return {"status": "requested", "session_id": session_id}


@router.get("/subtitles/{kind}/{tmdb_id}", response_model=SubtitleOptions)
def subtitle_options(kind: TitleKind, tmdb_id: TMDBID, request: Request, age: AgePolicy,
                     season: Annotated[int | None, Query(ge=0, le=2**31 - 1)] = None,
                     episode: Annotated[int | None, Query(gt=0, le=2**31 - 1)] = None):
    if (kind == "movie") != (season is None and episode is None) or (kind == "tv" and (season is None or episode is None)):
        raise HTTPException(422, "Select an exact episode for a series; movies have no season or episode")
    item = TitleRef(kind=kind, tmdb_id=tmdb_id)
    ref = EpisodeRef(series=item, season=season, episode=episode) if kind == "tv" else item
    age.require(ref)
    available = request.app.state.plex_relay.origin is not None
    try:
        with request.app.state.session_factory() as session:
            credentials = load_credentials(session, request.app.state.settings)
            if credentials is None:
                return SubtitleOptions(available=False, choices=[])
            deadline = monotonic() + RESOLUTION_SECONDS
            choices = request.app.state.flixtor.caption_choices(
                ref, _imdb_id(request.app.state, session, item, deadline=deadline, required=True), credentials,
                _sign_in_recorder(session), deadline=deadline)
    except FlixtorUnavailable:
        raise HTTPException(
            503, "Flixtor or its media host is temporarily unavailable. Try again later or use its own player.") from None
    except (FlixtorCredentialError, SQLAlchemyError):
        raise HTTPException(503, "Flixtor account storage is unavailable") from None
    return SubtitleOptions(available=available, choices=choices)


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


@router.post("/now-playing/{session_id}/subtitles")
async def change_subtitles(session_id: ItemId, request: Request, body: LaunchBody, age: AgePolicy,
                           profile_id: CurrentProfile):
    """Restart a running Flixtor cast on the same receiver with other subtitles, at the current spot."""
    change = _parse(SubtitleChange, body)
    try:
        restart = await request.app.state.playback_service.remote_restart(profile_id, session_id)
    except PlaybackError as error:
        raise HTTPException(409, str(error)) from None
    # remote_restart claimed the cast: release it on every failure before the replacing cast exists.
    try:
        ref = restart.ref
        await asyncio.to_thread(age.require, ref)
        title = ref.series if isinstance(ref, EpisodeRef) else ref
        query = FlixtorCast(
            kind=title.kind, id=title.tmdb_id,
            season=ref.season if isinstance(ref, EpisodeRef) else None,
            episode=ref.episode if isinstance(ref, EpisodeRef) else None,
            receiver_id=restart.receiver_id, registry_id=restart.registry_id, native_player=restart.native_player,
            replace_playback=True, resume=restart.resume, subtitles=change.subtitles)
        session_id = await _request_cast(request.app.state, query, profile_id,
                                         check=partial(recheck_age_limit, request, age), restart=restart)
    except BaseException:
        PlaybackService.release_restart(restart)
        raise
    return {"status": "requested", "session_id": session_id}
