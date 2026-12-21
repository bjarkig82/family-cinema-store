"""Start and control Plex Cast playback for the explicitly bound profile."""
from collections.abc import Callable
from functools import partial

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from ..catalogue import ProviderError
from ..ha import HACommandUncertain, HAError
from ..identity import Admin, CurrentProfile, account
from ..models import EpisodeRef, TitleRef
from ..playback import PlaybackError
from ..plex_account import PlexAccount, PlexCredentialError, expire_plex_token, read_plex_token
from ..plex_relay import PlexRelayError
from ..providers.plex import PlexCastUnsupported, PlexUnauthorized, PlexUnavailable
from ..remote_cast import RemoteCastView, RemoteControl
from ..providers.budget import ProviderBudget
from .catalogue import AgePolicy, catalogue_for, recheck_age_limit
from .playback import ItemId, ReceiverId
from .streaming import LaunchBody, _parse


router = APIRouter(prefix="/api/plex")


class PlexCast(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    ref: TitleRef | EpisodeRef
    server_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    rating_key: str = Field(pattern=r"^[1-9][0-9]{0,19}$")
    receiver_id: ReceiverId
    registry_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    native_player: bool = False
    replace_playback: bool = False
    resume: bool = False

    @model_validator(mode="after")
    def exact_item(self):
        if isinstance(self.ref, TitleRef) and self.ref.kind != "movie":
            raise ValueError("Select an exact episode before casting a series.")
        return self


def _allows(row: PlexAccount | None, owner: str) -> bool:
    return bool(row and row.cast_profile_id == owner and row.status == "connected")


def _profile_blocker(state, owner: str) -> str | None:
    with state.session_factory() as session:
        row = session.get(PlexAccount, 1)
        if _allows(row, owner):
            return None
        if not row or row.status != "connected":
            return "plex_connection_required"
        if row.cast_profile_id is None:
            return "authorization_required"
        return "another_profile"


async def _cast_blocker(state, owner: str) -> str | None:
    if not await state.plex_relay.resolve():
        return state.plex_relay.problem or "relay_unavailable"
    return await run_in_threadpool(_profile_blocker, state, owner)


async def _can_cast(state, owner: str) -> bool:
    try:
        return await _cast_blocker(state, owner) is None
    except SQLAlchemyError:
        return False


@router.get("/cast-access")
async def cast_access(request: Request, admin: Admin):
    try:
        reason = await _cast_blocker(request.app.state, account(request).id)
    except SQLAlchemyError:
        raise HTTPException(503, "Could not check Plex casting access.") from None
    if reason and admin:
        return {"can_cast": False, "reason": reason}
    return {"can_cast": reason is None}


def _resolve(state, owner: str, selection: PlexCast):
    if not state.plex_relay.origin:
        raise HTTPException(409, "Configure the Cast media relay in the Home Assistant app settings.")
    with state.session_factory() as session:
        row = session.get(PlexAccount, 1)
        if not _allows(row, owner):
            raise HTTPException(403, "Plex casting is unavailable for this profile.")
        client_id, ciphertext = row.client_id, row.token_ciphertext
        token = read_plex_token(row, state.settings.data_dir)

    def valid():
        try:
            with state.session_factory() as session:
                current = session.get(PlexAccount, 1)
                return _allows(current, owner) and current.token_ciphertext == ciphertext
        except SQLAlchemyError:
            return False

    episode = selection.ref if isinstance(selection.ref, EpisodeRef) else None
    title = episode.series if episode else selection.ref
    with state.session_factory() as session:
        service = catalogue_for(state, session, ProviderBudget())
        detail = service.get_cached_detail(title) or service.detail(title)
    try:
        source = state.plex.cast_stream(client_id, token, detail, episode, selection.server_id,
                                        selection.rating_key, selection.native_player)
    except PlexUnauthorized:
        with state.session_factory.begin() as session:
            expire_plex_token(session, ciphertext)
        raise
    return source, valid


async def _request_cast(state, owner: str, selection: PlexCast, *, check: Callable[[], None],
                        previous_id: str | None = None) -> str:
    """Resolve and cast. check runs just before the TV is sent anything and raises to refuse."""
    await state.plex_relay.resolve()
    try:
        source, valid = await run_in_threadpool(_resolve, state, owner, selection)
        media, revoke = await state.plex_relay.issue(source, selection.native_player, valid)
    except PlexCastUnsupported:
        raise HTTPException(409, "Plex has no compatible direct-play file for this receiver. Use Open in Plex.") from None
    except PlexUnauthorized:
        await state.plex_relay.revoke_invalid()
        raise HTTPException(409, "Plex needs to be reconnected before casting.") from None
    except PlexRelayError as error:
        raise HTTPException(409, str(error)) from None
    except (PlexUnavailable, PlexCredentialError, ProviderError, SQLAlchemyError):
        raise HTTPException(503, "Could not prepare this Plex item. Use Open in Plex or try again.") from None

    def before_send():
        check()
        if not valid():
            raise HTTPException(409, "The Plex connection changed. Choose the receiver again.")

    keep_lease = False
    try:
        session_id = await state.playback_service.request_remote(
            selection.receiver_id, selection.registry_id, media, owner=owner, ref=selection.ref,
            provider="plex", replace_playback=selection.replace_playback, resume=selection.resume,
            before_send=before_send, revoke=revoke, source_id=selection.server_id, previous_id=previous_id,
        )
        keep_lease = True
    except HACommandUncertain:
        # The receiver may already have received the command.
        keep_lease = True
        raise HTTPException(502, "Home Assistant could not confirm the request. Check the TV before retrying.") from None
    except (HAError, PlaybackError) as error:
        raise HTTPException(409, str(error)) from None
    except SQLAlchemyError:
        raise HTTPException(503, "Could not read Plex watch progress. Try again.") from None
    finally:
        if not keep_lease:
            revoke()
    return session_id


@router.post("/cast")
async def cast(request: Request, body: LaunchBody, age: AgePolicy, owner: CurrentProfile):
    selection = _parse(PlexCast, body)
    await run_in_threadpool(age.require, selection.ref)
    session_id = await _request_cast(request.app.state, owner, selection,
                                     check=partial(recheck_age_limit, request, age))
    return {"status": "requested", "session_id": session_id}


@router.get("/now-playing", response_model=list[RemoteCastView])
async def now_playing(request: Request, age: AgePolicy):
    state, owner = request.app.state, account(request).id
    if not await _can_cast(state, owner):
        return []
    casts = await state.playback_service.remote_casts(owner, provider="plex")
    return await run_in_threadpool(age.filter, casts)


@router.post("/now-playing/{session_id}/control", status_code=204)
async def control_cast(session_id: ItemId, request: Request, body: LaunchBody, age: AgePolicy):
    command = _parse(RemoteControl, body)
    state, owner = request.app.state, account(request).id
    if not await _can_cast(state, owner):
        raise HTTPException(403, "Plex casting is unavailable for this profile.")
    try:
        if age.limit is not None:
            await run_in_threadpool(age.require, state.playback_service.remote_ref(owner, session_id, provider="plex"))
        await state.playback_service.control_remote(owner, session_id, command.action, command.position, provider="plex")
    except PlaybackError as error:
        raise HTTPException(409, str(error)) from None
    return Response(status_code=204)
