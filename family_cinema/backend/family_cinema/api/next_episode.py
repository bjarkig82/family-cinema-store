"""Play the next episode from Now Playing, and the profile's auto-play setting."""
import asyncio
import logging
import re
from collections.abc import Callable
from datetime import date
from functools import partial

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from ..age_policy import TitleAgePolicy
from ..catalogue import ProviderError
from ..identity import CurrentProfile
from ..jellyfin_account import JellyfinAccount
from ..models import EpisodeRef, HouseholdProfile
from ..next_episode import NextEpisode, find_next
from ..playback import PlaybackError
from ..progress import ProgressError, ProgressService
from ..providers.budget import ProviderBudget
from ..remote_cast import RemoteCast, RemoteProvider
from .catalogue import AgePolicy, Service, catalogue_for, provider_http_error, recheck_age_limit
from .flixtor import FlixtorCast, _request_cast as cast_flixtor
from .jellyfin import lookup_jellyfin
from .jellyfin_cast import JellyfinCast, _can_cast as can_cast_jellyfin, _request_cast as cast_jellyfin
from .playback import ItemId
from .plex import lookup_plex
from .plex_cast import PlexCast, _can_cast, _request_cast as cast_plex
from .streaming import LaunchBody

router = APIRouter(prefix="/api")
EPISODE = TypeAdapter(EpisodeRef)
PLEX_ITEM = re.compile(r"/server/([a-zA-Z0-9_-]+)/details\?key=%2Flibrary%2Fmetadata%2F([1-9][0-9]{0,19})$")
PLEX_UNAVAILABLE = "Plex casting is unavailable for this profile."
JELLYFIN_UNAVAILABLE = "Jellyfin casting is unavailable."
log = logging.getLogger(__name__)


class NextEpisodeView(BaseModel):
    ref: EpisodeRef | None
    title: str | None = None
    reason: str | None = None


class AutoplaySetting(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    enabled: bool


def _find(state, ref: EpisodeRef) -> NextEpisode:
    with state.session_factory() as session:
        return find_next(catalogue_for(state, session, ProviderBudget()), ref, date.today())


def _plex_rating_key(state, ref: EpisodeRef, server_id: str | None) -> str:
    """The next episode's item on the same Plex server as the current cast."""
    with state.session_factory() as session:
        result = lookup_plex(state, catalogue_for(state, session, ProviderBudget()), ref.series, ref)
    if result.status == "disconnected":
        raise HTTPException(409, "Plex needs to be reconnected before casting.")
    if result.status == "unavailable":
        raise HTTPException(503, "Could not check Plex for the next episode. Try again.")
    keys = {found.group(2) for match in result.matches
            if (found := PLEX_ITEM.search(match.url)) and found.group(1) == server_id}
    if len(keys) != 1:
        raise HTTPException(409, f"Plex doesn't have one copy of S{ref.season} E{ref.episode} on this server. "
                                 "Choose it from the title page.")
    return keys.pop()


def _jellyfin_item_id(state, ref: EpisodeRef, server_id: str | None) -> str:
    """The next episode's item on the same Jellyfin server as the current cast."""
    with state.session_factory() as session:
        result = lookup_jellyfin(state, catalogue_for(state, session, ProviderBudget()), ref.series, ref)
        account = session.get(JellyfinAccount, 1)
        current = account.server_id if account is not None else None
    if result.status == "disconnected":
        raise HTTPException(409, "Jellyfin needs you to sign in again before casting.")
    if result.status == "unavailable":
        raise HTTPException(503, "Could not check Jellyfin for the next episode. Try again.")
    ids = {match.item_id for match in result.matches}
    if server_id is None or current != server_id or len(ids) != 1:
        raise HTTPException(409, f"Jellyfin doesn't have one copy of S{ref.season} E{ref.episode} on this server. "
                                 "Choose it from the title page.")
    return ids.pop()


async def _start(state, cast: RemoteCast, *, replace: bool, check: Callable[[], None]) -> str:
    """Cast the episode after cast's episode to the same TV from the same service."""
    try:
        found = await run_in_threadpool(_find, state, cast.view.ref)
    except ProviderError:
        raise HTTPException(503, "Could not look up the next episode. Try again.") from None
    if found.ref is None:
        raise HTTPException(409, found.reason or "There is no next episode.")
    ref, series = found.ref, found.ref.series
    if cast.provider == "flixtor":
        subtitles = cast.view.subtitles.active if cast.view.subtitles else None
        query = FlixtorCast(kind="tv", id=series.tmdb_id, season=ref.season, episode=ref.episode,
                            receiver_id=cast.receiver_id, registry_id=cast.identity.registry_id,
                            native_player=cast.native_player, replace_playback=replace, resume=None,
                            # Keep the language the viewer chose, if the next episode offers it.
                            subtitles=subtitles, subtitles_optional=subtitles is not None)
        return await cast_flixtor(state, query, cast.owner, check=check, previous_id=cast.view.id)
    if cast.source_id is None:
        raise HTTPException(409, "Choose the next episode from the title page.")
    if cast.provider == "jellyfin":
        item_id = await run_in_threadpool(_jellyfin_item_id, state, ref, cast.source_id)
        chosen = JellyfinCast(ref=ref, item_id=item_id, receiver_id=cast.receiver_id,
                              registry_id=cast.identity.registry_id, native_player=cast.native_player,
                              replace_playback=replace)
        return await cast_jellyfin(state, cast.owner, chosen, check=check, previous_id=cast.view.id)
    rating_key = await run_in_threadpool(_plex_rating_key, state, ref, cast.source_id)
    selection = PlexCast(ref=ref, server_id=cast.source_id, rating_key=rating_key,
                         receiver_id=cast.receiver_id, registry_id=cast.identity.registry_id,
                         native_player=cast.native_player, replace_playback=replace)
    return await cast_plex(state, cast.owner, selection, check=check, previous_id=cast.view.id)


def _mark_watched(state, owner: str, ref: EpisodeRef) -> None:
    try:
        with state.session_factory() as session:
            ProgressService(session).manual_mark(owner, ref, True)
    except (ProgressError, SQLAlchemyError):
        # The next episode is already starting; a missed mark leaves normal progress in place.
        log.warning("Could not mark the previous episode watched")


def _age_limit(state, owner: str) -> int | None:
    with state.session_factory() as session:
        profile = session.get(HouseholdProfile, owner)
        return profile.age_limit if profile else None


def _require_age(state, owner: str, ref: EpisodeRef) -> int | None:
    """Apply the owner's age limit as a title page would, and return the limit that was applied."""
    budget = ProviderBudget()
    with state.session_factory() as session:
        profile = session.get(HouseholdProfile, owner)
        limit = profile.age_limit if profile else None
        if limit is not None:
            TitleAgePolicy(limit, catalogue_for(state, session, budget), state.screenwise, budget).require(ref)
    return limit


def _same_limit(state, owner: str, limit: int | None) -> None:
    if _age_limit(state, owner) != limit:
        raise HTTPException(409, "This account’s age limit changed. Open the title again.")


def _autoplay_enabled(state, owner: str) -> bool:
    with state.session_factory() as session:
        profile = session.get(HouseholdProfile, owner)
        return bool(profile and profile.autoplay_next_episode)


class AutoPlay:
    """Starts the next episode after an episode cast plays to its end, for profiles that ask for it."""

    def __init__(self, state):
        self.state = state
        self._tasks: set[asyncio.Task] = set()

    def finished(self, cast: RemoteCast) -> None:
        task = asyncio.create_task(self._run(cast))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, cast: RemoteCast) -> None:
        state = self.state
        try:
            if not await run_in_threadpool(_autoplay_enabled, state, cast.owner):
                return
        except SQLAlchemyError:
            return
        if not state.playback_service.is_current(cast) or not cast.claim_next():
            return
        cast.autoplay_message = "Starting the next episode…"
        try:
            if cast.provider == "plex" and not await _can_cast(state, cast.owner):
                raise HTTPException(403, PLEX_UNAVAILABLE)
            if cast.provider == "jellyfin" and not await can_cast_jellyfin(state):
                raise HTTPException(403, JELLYFIN_UNAVAILABLE)
            limit = await run_in_threadpool(_require_age, state, cast.owner, cast.view.ref)
            await _start(state, cast, replace=False, check=partial(_same_limit, state, cast.owner, limit))
        except HTTPException as error:
            detail = error.detail if isinstance(error.detail, str) else "Try again from the title page."
            cast.autoplay_message = f"Couldn't start the next episode. {detail}"
            cast.release_next()
        except Exception:
            log.exception("Auto-play could not start the next episode")
            cast.autoplay_message = "Couldn't start the next episode. Try again."
            cast.release_next()

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


@router.get("/next-episode", response_model=NextEpisodeView)
def next_episode(service: Service, age: AgePolicy, ref: str = Query(max_length=1024)):
    try:
        value = EPISODE.validate_json(ref)
    except ValidationError:
        raise HTTPException(422, "Choose an exact episode") from None
    age.require(value)
    try:
        found = find_next(service, value, date.today())
    except ProviderError as error:
        raise provider_http_error(error) from None
    return NextEpisodeView(ref=found.ref, title=found.title, reason=found.reason)


@router.post("/{provider}/now-playing/{session_id}/next")
async def play_next(provider: RemoteProvider, session_id: ItemId, request: Request, body: LaunchBody,
                    age: AgePolicy, profile_id: CurrentProfile):
    """Stop this episode cast and cast the next episode to the same TV."""
    if body:
        raise HTTPException(422, "Playing the next episode takes no options.")
    state = request.app.state
    if provider == "plex" and not await _can_cast(state, profile_id):
        raise HTTPException(403, PLEX_UNAVAILABLE)
    if provider == "jellyfin" and not await can_cast_jellyfin(state):
        raise HTTPException(403, JELLYFIN_UNAVAILABLE)
    try:
        cast = state.playback_service.claim_next(profile_id, session_id, provider)
    except PlaybackError as error:
        raise HTTPException(409, str(error)) from None
    try:
        await run_in_threadpool(age.require, cast.view.ref)
        next_id = await _start(state, cast, replace=True, check=partial(recheck_age_limit, request, age))
    except BaseException:
        cast.release_next()
        raise
    await run_in_threadpool(_mark_watched, state, profile_id, cast.view.ref)
    return {"status": "requested", "session_id": next_id}


@router.get("/profile/autoplay", response_model=AutoplaySetting)
def get_autoplay(request: Request, profile_id: CurrentProfile):
    try:
        return AutoplaySetting(enabled=_autoplay_enabled(request.app.state, profile_id))
    except SQLAlchemyError:
        raise HTTPException(503, "Could not read the auto-play setting.") from None


@router.put("/profile/autoplay", response_model=AutoplaySetting)
def put_autoplay(request: Request, setting: AutoplaySetting, profile_id: CurrentProfile):
    try:
        with request.app.state.session_factory.begin() as session:
            session.execute(update(HouseholdProfile).where(HouseholdProfile.id == profile_id)
                            .values(autoplay_next_episode=setting.enabled))
    except SQLAlchemyError:
        raise HTTPException(503, "Could not save the auto-play setting.") from None
    return setting
