"""Cast matched Jellyfin items through the Cast media relay, and control them from Now Playing.

Any signed-in profile may cast from the household Jellyfin connection; the profile's age limit applies.
"""
import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from ..catalogue import ProviderError
from ..ha import HACommandUncertain, HAError
from ..identity import Admin, CurrentProfile, account
from ..jellyfin_account import JellyfinAccount, JellyfinCredentialError, expire_jellyfin_token, read_jellyfin_token
from ..models import EpisodeRef, TitleRef
from ..playback import PlaybackError
from ..plex_library import token_revision
from ..plex_relay import CONFIGURE, PlexRelayError
from ..providers.budget import ProviderBudget
from ..providers.jellyfin import (JellyfinAddressError, JellyfinCastUnsupported, JellyfinHls, JellyfinStream,
                                  JellyfinTranscodingDenied, JellyfinUnauthorized, JellyfinUnavailable)
from ..remote_cast import RemoteCastView, RemoteControl
from .catalogue import AgePolicy, catalogue_for, recheck_age_limit
from .playback import ItemId, ReceiverId
from .streaming import LaunchBody, _parse


router = APIRouter(prefix="/api/jellyfin")
UNAVAILABLE = "Jellyfin casting is unavailable."
SIGN_IN_AGAIN = "Jellyfin needs you to sign in again before casting."
MISMATCH = "This Jellyfin item doesn't match the title. Choose it again."
UNSUPPORTED_STREAM = "Jellyfin couldn't start a seekable stream. Use Open in Jellyfin."
TRANSCODING_DENIED = ("This file needs converting, and the Jellyfin user isn't allowed transcoding. "
                      "Turn it on in Jellyfin or use Open in Jellyfin.")
NO_STREAM = "Jellyfin has no stream this TV can play. Use Open in Jellyfin."
PREPARE_FAILED = "Could not prepare this Jellyfin item. Use Open in Jellyfin or try again."


class JellyfinCast(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    ref: TitleRef | EpisodeRef
    item_id: str = Field(pattern=r"^[0-9a-f]{32}$")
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


def _connected(row: JellyfinAccount | None) -> bool:
    return bool(row and row.status == "connected" and row.server_url and row.server_id and row.user_id)


def _account_blocker(state) -> str | None:
    with state.session_factory() as session:
        return None if _connected(session.get(JellyfinAccount, 1)) else "jellyfin_connection_required"


async def _cast_blocker(state) -> str | None:
    if not await state.plex_relay.resolve():
        return state.plex_relay.problem or "relay_unavailable"
    return await run_in_threadpool(_account_blocker, state)


async def _can_cast(state) -> bool:
    try:
        return await _cast_blocker(state) is None
    except SQLAlchemyError:
        return False


@router.get("/cast-access")
async def cast_access(request: Request, admin: Admin):
    try:
        reason = await _cast_blocker(request.app.state)
    except SQLAlchemyError:
        raise HTTPException(503, "Could not check Jellyfin casting access.") from None
    if reason and admin:
        return {"can_cast": False, "reason": reason}
    return {"can_cast": reason is None}


def _stopper(state, url: str, device_id: str, token: SecretStr) -> Callable[[str], None]:
    """Ask Jellyfin to stop a conversion without blocking the event loop; never raises."""
    def stop(play_session_id: str) -> None:
        call = partial(state.jellyfin.stop_encoding, url, device_id, token, play_session_id)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            call()  # Already off the event loop.
            return
        task = loop.create_task(asyncio.to_thread(call))
        state.jellyfin_stops.add(task)
        task.add_done_callback(state.jellyfin_stops.discard)
    return stop


@dataclass(frozen=True)
class _Prepared:
    source: JellyfinStream | JellyfinHls = field(repr=False)
    valid: Callable[[], bool] = field(repr=False)
    stop: Callable[[str], None] = field(repr=False)
    server_id: str


def _resolve(state, selection: JellyfinCast) -> _Prepared:
    if not state.plex_relay.origin:
        raise HTTPException(409, CONFIGURE)
    with state.session_factory() as session:
        row = session.get(JellyfinAccount, 1)
        if not _connected(row):
            if row is not None and row.status == "reauthorization_required":
                raise HTTPException(409, SIGN_IN_AGAIN)
            raise HTTPException(403, UNAVAILABLE)
        token = read_jellyfin_token(row, state.settings.data_dir)
        session.expunge(row)

    def valid():
        try:
            with state.session_factory() as session:
                current = session.get(JellyfinAccount, 1)
                return (_connected(current) and current.token_ciphertext == row.token_ciphertext
                        and current.server_id == row.server_id)
        except SQLAlchemyError:
            return False

    episode = selection.ref if isinstance(selection.ref, EpisodeRef) else None
    title = episode.series if episode else selection.ref
    with state.session_factory() as session:
        service = catalogue_for(state, session, ProviderBudget())
        detail = service.get_cached_detail(title) or service.detail(title)
    candidates = state.jellyfin_library.candidates(title, detail, token_revision(row.token_ciphertext))
    client = state.jellyfin
    try:
        # Confirm the item belongs to this title, so a request can't cast another item by its ID.
        items, incomplete = client.lookup(row.server_url, row.device_id, token, row.user_id, detail, episode,
                                          candidates, ProviderBudget())
        if selection.item_id not in {item.item_id for item in items}:
            if incomplete:
                raise JellyfinUnavailable
            raise HTTPException(409, MISMATCH)
        source = client.cast_stream(row.server_url, row.device_id, token, row.user_id, selection.item_id,
                                    selection.native_player, ProviderBudget())
    except JellyfinUnauthorized:
        with state.session_factory.begin() as session:
            expire_jellyfin_token(session, row.token_ciphertext)
        raise
    return _Prepared(source, valid, _stopper(state, row.server_url, row.device_id, token), row.server_id)


async def _issue(relay, prepared: _Prepared, native_player: bool):
    source = prepared.source
    if isinstance(source, JellyfinStream):
        return await relay.issue(source, native_player, prepared.valid, unsupported_message=UNSUPPORTED_STREAM)
    try:
        return await relay.issue_hls(source, native_player, prepared.valid,
                                     partial(prepared.stop, source.play_session_id))
    except BaseException:
        # No lease holds the conversion, so nothing else will stop it.
        prepared.stop(source.play_session_id)
        raise


async def _request_cast(state, owner: str, selection: JellyfinCast, *, check: Callable[[], None],
                        previous_id: str | None = None) -> str:
    """Resolve and cast. check runs just before the TV is sent anything and raises to refuse."""
    await state.plex_relay.resolve()
    try:
        prepared = await run_in_threadpool(_resolve, state, selection)
        media, revoke = await _issue(state.plex_relay, prepared, selection.native_player)
    except JellyfinTranscodingDenied:
        raise HTTPException(409, TRANSCODING_DENIED) from None
    except JellyfinCastUnsupported:
        raise HTTPException(409, NO_STREAM) from None
    except JellyfinUnauthorized:
        await state.plex_relay.revoke_invalid()
        raise HTTPException(409, SIGN_IN_AGAIN) from None
    except PlexRelayError as error:
        raise HTTPException(409, str(error)) from None
    except (JellyfinUnavailable, JellyfinAddressError, JellyfinCredentialError, ProviderError, SQLAlchemyError):
        raise HTTPException(503, PREPARE_FAILED) from None

    def before_send():
        check()
        if not prepared.valid():
            raise HTTPException(409, "The Jellyfin connection changed. Choose the receiver again.")

    keep_lease = False
    try:
        session_id = await state.playback_service.request_remote(
            selection.receiver_id, selection.registry_id, media, owner=owner, ref=selection.ref,
            provider="jellyfin", replace_playback=selection.replace_playback, resume=selection.resume,
            before_send=before_send, revoke=revoke, source_id=prepared.server_id, previous_id=previous_id,
        )
        keep_lease = True
    except HACommandUncertain:
        # The receiver may already have received the command.
        keep_lease = True
        raise HTTPException(502, "Home Assistant could not confirm the request. Check the TV before retrying.") from None
    except (HAError, PlaybackError) as error:
        raise HTTPException(409, str(error)) from None
    except SQLAlchemyError:
        raise HTTPException(503, "Could not read Jellyfin watch progress. Try again.") from None
    finally:
        if not keep_lease:
            revoke()
    return session_id


@router.post("/cast")
async def cast(request: Request, body: LaunchBody, age: AgePolicy, owner: CurrentProfile):
    selection = _parse(JellyfinCast, body)
    await run_in_threadpool(age.require, selection.ref)
    session_id = await _request_cast(request.app.state, owner, selection,
                                     check=partial(recheck_age_limit, request, age))
    return {"status": "requested", "session_id": session_id}


@router.get("/now-playing", response_model=list[RemoteCastView])
async def now_playing(request: Request, age: AgePolicy):
    state, owner = request.app.state, account(request).id
    if not await _can_cast(state):
        return []
    casts = await state.playback_service.remote_casts(owner, provider="jellyfin")
    return await run_in_threadpool(age.filter, casts)


@router.post("/now-playing/{session_id}/control", status_code=204)
async def control_cast(session_id: ItemId, request: Request, body: LaunchBody, age: AgePolicy):
    command = _parse(RemoteControl, body)
    state, owner = request.app.state, account(request).id
    if not await _can_cast(state):
        raise HTTPException(403, UNAVAILABLE)
    try:
        if age.limit is not None:
            await run_in_threadpool(age.require,
                                    state.playback_service.remote_ref(owner, session_id, provider="jellyfin"))
        await state.playback_service.control_remote(owner, session_id, command.action, command.position,
                                                    provider="jellyfin")
    except PlaybackError as error:
        raise HTTPException(409, str(error)) from None
    return Response(status_code=204)
