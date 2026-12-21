"""Household Jellyfin settings: sign-in, Quick Connect, connection check and disconnect."""
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from time import monotonic
from typing import Annotated, Literal

from anyio import from_thread
from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import text, update
from sqlalchemy.exc import SQLAlchemyError

from ..catalogue import CatalogueService, ProviderError
from ..identity import Admin, account
from ..jellyfin_account import (
    JellyfinAccount, JellyfinCredentialError, JellyfinStatus, expire_jellyfin_token, jellyfin_device_id,
    read_jellyfin_token, save_jellyfin_token,
)
from ..models import EpisodeRef, TitleKind, TitleRef
from ..plex_library import token_revision
from ..providers.budget import ProviderBudget, QUEUE_SECONDS
from ..providers.jellyfin import (
    MINIMUM_VERSION, JellyfinAddressError, JellyfinOutdated, JellyfinQuickConnectDisabled,
    JellyfinQuickConnectExpired, JellyfinTimeout, JellyfinUnauthorized, JellyfinUnavailable, QuickConnect,
    ServerInfo, SignedIn, UserPolicy, is_encrypted, normalize_browser_url, normalize_server_url,
)
from .catalogue import AgePolicy, Service, TMDBID

router = APIRouter(prefix="/api")
SETTINGS = "/settings/jellyfin"
STORAGE_UNAVAILABLE = "Jellyfin credential storage is unavailable."
Season = Annotated[int, Path(ge=0, le=2**31 - 1)]
Episode = Annotated[int, Path(gt=0, le=2**31 - 1)]
CheckResult = Literal["ok", "rejected", "unreachable", "timeout", "different_server", "outdated", "address_refused"]


class JellyfinSettingsView(BaseModel):
    status: JellyfinStatus = "disconnected"
    can_manage: bool
    server_url: str | None = None
    browser_url: str | None = None
    server_name: str | None = None
    user_name: str | None = None
    encrypted: bool | None = None
    administrator: bool = False
    transcoding_allowed: bool = True
    checked_at: datetime | None = None
    quick_connect_code: str | None = None


class JellyfinCheck(BaseModel):
    result: CheckResult
    view: JellyfinSettingsView


class SignInRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server_url: str = Field(max_length=2048)
    browser_url: str | None = Field(default=None, max_length=2048)
    username: str = Field(min_length=1, max_length=255)
    password: SecretStr = Field(max_length=1024, repr=False)


class QuickConnectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server_url: str = Field(max_length=2048)
    browser_url: str | None = Field(default=None, max_length=2048)


class BrowserUrlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    browser_url: str | None = Field(max_length=2048)


@dataclass(frozen=True)
class PendingQuickConnect:
    owner: str
    server_url: str
    browser_url: str | None
    code: QuickConnect


class JellyfinFlow:
    def __init__(self):
        self.lock = Lock()
        self.pending: PendingQuickConnect | None = None

    def active(self) -> PendingQuickConnect | None:
        if self.pending and self.pending.code.expires <= monotonic():
            self.pending = None
        return self.pending


def authorize(request: Request, admin: Admin) -> None:
    if not admin or request.headers.get("x-family-cinema-jellyfin") != "1":
        raise HTTPException(403, "Use Family Cinema Settings as an administrator to manage Jellyfin.")
    if request.query_params:
        raise HTTPException(422, "Jellyfin settings actions take no parameters.")


@contextmanager
def _guarded(state):
    """Serialize a change, and turn client and storage failures into user-facing errors."""
    flow: JellyfinFlow = state.jellyfin_flow
    if not flow.lock.acquire(timeout=QUEUE_SECONDS):
        raise HTTPException(503, "Another Jellyfin settings request is still running. Try again shortly.")
    try:
        yield flow
    except JellyfinAddressError as error:
        raise HTTPException(422, str(error)) from None
    except JellyfinUnauthorized:
        raise HTTPException(422, "Jellyfin didn't accept that username or password.") from None
    except JellyfinOutdated:
        raise HTTPException(409, "Update Jellyfin to {}.{}.{} or newer.".format(*MINIMUM_VERSION)) from None
    except JellyfinQuickConnectDisabled:
        raise HTTPException(409, "Turn on Quick Connect in Jellyfin, or sign in with a password.") from None
    except JellyfinUnavailable:
        raise HTTPException(503, "Family Cinema couldn't reach Jellyfin. Check the address and try again.") from None
    except (JellyfinCredentialError, SQLAlchemyError):
        raise HTTPException(503, STORAGE_UNAVAILABLE) from None
    finally:
        flow.lock.release()


def _view(state, owner: str | None, pending: PendingQuickConnect | None) -> JellyfinSettingsView:
    with state.session_factory() as session:
        row = session.get(JellyfinAccount, 1)
        status = row.status if row else "disconnected"
    if owner is None:
        return JellyfinSettingsView(status=status, can_manage=False)
    if row is None:
        return JellyfinSettingsView(
            can_manage=True, quick_connect_code=pending.code.code if pending and pending.owner == owner else None,
        )
    return JellyfinSettingsView(
        status=status, can_manage=True, server_url=row.server_url, browser_url=row.browser_url,
        server_name=row.server_name, user_name=row.user_name,
        encrypted=is_encrypted(row.server_url) if row.server_url else None,
        administrator=row.administrator, transcoding_allowed=row.transcoding_allowed, checked_at=row.checked_at,
        quick_connect_code=pending.code.code if pending and pending.owner == owner else None,
    )


def _browser_url(raw: str | None) -> str | None:
    value = raw.strip() if raw else ""
    return normalize_browser_url(value) if value else None


def _version(info: ServerInfo) -> str:
    return ".".join(str(part) for part in info.version)


def _save_connection(state, device_id: str, url: str, browser_url: str | None, info: ServerInfo,
                     signed_in: SignedIn, policy: UserPolicy) -> None:
    with state.session_factory.begin() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        row = session.get(JellyfinAccount, 1)
        if row is None or row.device_id != device_id:
            raise HTTPException(409, "The Jellyfin settings changed. Try again.")
        row.server_url, row.browser_url = url, browser_url
        row.server_id, row.server_name, row.server_version = info.server_id, info.name[:120], _version(info)
        row.user_id, row.user_name = signed_in.user_id, signed_in.user_name[:120]
        row.administrator, row.transcoding_allowed = policy.administrator, policy.transcoding_allowed
        row.checked_at = _now()
        save_jellyfin_token(session, state.settings.data_dir, row, signed_in.token)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _device_id(state) -> str:
    with state.session_factory.begin() as session:
        return jellyfin_device_id(session)


@router.get(SETTINGS, response_model=JellyfinSettingsView)
def settings(request: Request, admin: Admin):
    state = request.app.state
    owner = account(request).id if admin else None
    try:
        with state.jellyfin_flow.lock:
            return _view(state, owner, state.jellyfin_flow.active())
    except SQLAlchemyError:
        raise HTTPException(503, STORAGE_UNAVAILABLE) from None


@router.post(SETTINGS + "/sign-in", response_model=JellyfinSettingsView, dependencies=[Depends(authorize)])
def sign_in(request: Request, body: SignInRequest):
    state = request.app.state
    owner = account(request).id
    with _guarded(state) as flow:
        url = normalize_server_url(body.server_url.strip())
        browser_url = _browser_url(body.browser_url)
        device_id = _device_id(state)
        budget = ProviderBudget()
        info = state.jellyfin.server_info(url, budget)
        signed_in = state.jellyfin.sign_in(url, device_id, body.username, body.password, budget)
        policy = state.jellyfin.policy(url, device_id, signed_in.token, signed_in.user_id, budget)
        _save_connection(state, device_id, url, browser_url, info, signed_in, policy)
        flow.pending = None
        return _view(state, owner, None)


@router.post(SETTINGS + "/quick-connect", response_model=JellyfinSettingsView, dependencies=[Depends(authorize)])
def start_quick_connect(request: Request, body: QuickConnectRequest):
    state = request.app.state
    owner = account(request).id
    with _guarded(state) as flow:
        active = flow.active()
        if active and active.owner != owner:
            raise HTTPException(409, "Finish the current Jellyfin sign-in before starting another one.")
        url = normalize_server_url(body.server_url.strip())
        browser_url = _browser_url(body.browser_url)
        code = state.jellyfin.quick_connect_start(url, _device_id(state), ProviderBudget())
        flow.pending = PendingQuickConnect(owner, url, browser_url, code)
        return _view(state, owner, flow.pending)


@router.put(SETTINGS + "/quick-connect", response_model=JellyfinSettingsView, dependencies=[Depends(authorize)])
def poll_quick_connect(request: Request):
    state = request.app.state
    owner = account(request).id
    with _guarded(state) as flow:
        active = flow.active()
        if active and active.owner == owner:
            device_id = _device_id(state)
            budget = ProviderBudget()
            try:
                signed_in = state.jellyfin.quick_connect_poll(active.server_url, device_id, active.code, budget)
            except JellyfinQuickConnectExpired:
                flow.pending = None
            else:
                if signed_in is not None:
                    info = state.jellyfin.server_info(active.server_url, budget)
                    policy = state.jellyfin.policy(
                        active.server_url, device_id, signed_in.token, signed_in.user_id, budget)
                    _save_connection(state, device_id, active.server_url, active.browser_url, info, signed_in, policy)
                    flow.pending = None
        return _view(state, owner, flow.pending)


@router.delete(SETTINGS + "/quick-connect", response_model=JellyfinSettingsView, dependencies=[Depends(authorize)])
def cancel_quick_connect(request: Request):
    state = request.app.state
    owner = account(request).id
    with _guarded(state) as flow:
        active = flow.active()
        if active and active.owner == owner:
            flow.pending = None
        return _view(state, owner, flow.pending)


@router.put(SETTINGS + "/browser-url", response_model=JellyfinSettingsView, dependencies=[Depends(authorize)])
def set_browser_url(request: Request, body: BrowserUrlRequest):
    state = request.app.state
    owner = account(request).id
    with _guarded(state) as flow:
        browser_url = _browser_url(body.browser_url)
        with state.session_factory.begin() as session:
            jellyfin_device_id(session)
            session.execute(update(JellyfinAccount).values(browser_url=browser_url))
        return _view(state, owner, flow.active())


async def _end_invalid_leases(state) -> None:
    """Stop relay leases whose Jellyfin connection ended, and wait for the conversions they held to stop."""
    await state.plex_relay.revoke_invalid()
    await asyncio.gather(*list(state.jellyfin_stops), return_exceptions=True)


def _check(state, row: JellyfinAccount) -> CheckResult:
    client, budget = state.jellyfin, ProviderBudget()
    ciphertext = row.token_ciphertext
    try:
        token = read_jellyfin_token(row, state.settings.data_dir)
        info = client.server_info(row.server_url, budget)
        if info.server_id != row.server_id:
            with state.session_factory.begin() as session:
                expire_jellyfin_token(session, ciphertext)
            return "different_server"
        policy = client.policy(row.server_url, row.device_id, token, row.user_id, budget)
    except JellyfinAddressError:
        return "address_refused"
    except JellyfinOutdated:
        return "outdated"
    except JellyfinUnauthorized:
        with state.session_factory.begin() as session:
            expire_jellyfin_token(session, ciphertext)
        return "rejected"
    except JellyfinTimeout:
        return "timeout"
    except JellyfinUnavailable:
        return "unreachable"
    with state.session_factory.begin() as session:
        session.execute(update(JellyfinAccount).where(JellyfinAccount.token_ciphertext == ciphertext).values(
            administrator=policy.administrator, transcoding_allowed=policy.transcoding_allowed,
            server_name=info.name[:120], server_version=_version(info), checked_at=_now(),
        ))
    return "ok"


@router.post(SETTINGS + "/check", response_model=JellyfinCheck, dependencies=[Depends(authorize)])
def check_connection(request: Request):
    state = request.app.state
    owner = account(request).id
    with _guarded(state) as flow:
        with state.session_factory() as session:
            row = session.get(JellyfinAccount, 1)
            if row is None or row.token_ciphertext is None:
                raise HTTPException(409, "Sign in to Jellyfin first.")
            session.expunge(row)
        result = _check(state, row)
        from_thread.run(state.plex_relay.revoke_invalid)
        return JellyfinCheck(result=result, view=_view(state, owner, flow.active()))


@router.delete(SETTINGS, response_model=JellyfinSettingsView, dependencies=[Depends(authorize)])
def disconnect(request: Request):
    state = request.app.state
    owner = account(request).id
    with _guarded(state) as flow:
        with state.session_factory() as session:
            row = session.get(JellyfinAccount, 1)
            if row is not None:
                session.expunge(row)
        token = None
        if row is not None and row.token_ciphertext is not None and row.server_url:
            try:
                token = read_jellyfin_token(row, state.settings.data_dir)
            except JellyfinCredentialError:
                pass
        with state.session_factory.begin() as session:
            session.execute(update(JellyfinAccount).values(
                server_url=None, browser_url=None, server_id=None, server_name=None, server_version=None,
                user_id=None, user_name=None, token_ciphertext=None, reauthorization_required=False,
                administrator=False, transcoding_allowed=True, checked_at=None,
            ))
        # Stop casts and their conversions while the token still works, then sign out.
        from_thread.run(_end_invalid_leases, state)
        if token is not None:
            state.jellyfin.sign_out(row.server_url, row.device_id, token, ProviderBudget())
        flow.pending = None
        return _view(state, owner, None)


class JellyfinMatch(BaseModel):
    item_id: str
    library: str
    url: str


class JellyfinLookup(BaseModel):
    status: Literal["found", "not_found", "disconnected", "unavailable"]
    matches: list[JellyfinMatch] = Field(default_factory=list)


def lookup_jellyfin(state, service: CatalogueService, ref: TitleRef, episode: EpisodeRef | None = None, *,
                    budget: ProviderBudget | None = None) -> JellyfinLookup:
    try:
        with state.session_factory() as session:
            row = session.get(JellyfinAccount, 1)
            if row is None or row.token_ciphertext is None:
                return JellyfinLookup(status="disconnected")
            token = read_jellyfin_token(row, state.settings.data_dir)
            session.expunge(row)
        detail = service.get_cached_detail(ref) or service.detail(ref)
        candidates = state.jellyfin_library.candidates(ref, detail, token_revision(row.token_ciphertext))
        try:
            items, incomplete = state.jellyfin.lookup(
                row.server_url, row.device_id, token, row.user_id, detail, episode, candidates,
                budget or ProviderBudget(),
            )
        except JellyfinUnauthorized:
            with state.session_factory.begin() as session:
                expire_jellyfin_token(session, row.token_ciphertext)
            return JellyfinLookup(status="disconnected")
        with state.session_factory() as session:
            current = session.get(JellyfinAccount, 1)
            if (current is None or current.token_ciphertext != row.token_ciphertext
                    or current.server_id != row.server_id):
                return JellyfinLookup(status="disconnected")
        if items:
            base = (row.browser_url or row.server_url).rstrip("/")
            return JellyfinLookup(status="found", matches=[JellyfinMatch(
                item_id=item.item_id, library=item.library,
                url=f"{base}/web/#/details?id={item.item_id}&serverId={row.server_id}",
            ) for item in items])
        return JellyfinLookup(status="unavailable" if incomplete else "not_found")
    except (JellyfinCredentialError, JellyfinUnavailable, JellyfinAddressError, ProviderError, SQLAlchemyError):
        return JellyfinLookup(status="unavailable")


@router.get("/jellyfin/title/{kind}/{tmdb_id}", response_model=JellyfinLookup)
def title(request: Request, kind: TitleKind, tmdb_id: TMDBID, service: Service, age: AgePolicy):
    ref = TitleRef(kind=kind, tmdb_id=tmdb_id)
    age.require(ref)
    return lookup_jellyfin(request.app.state, service, ref)


@router.get("/jellyfin/title/tv/{tmdb_id}/{season}/{episode}", response_model=JellyfinLookup)
def episode_title(request: Request, tmdb_id: TMDBID, season: Season, episode: Episode,
                  service: Service, age: AgePolicy):
    ref = TitleRef(kind="tv", tmdb_id=tmdb_id)
    age.require(ref)
    return lookup_jellyfin(request.app.state, service, ref, EpisodeRef(series=ref, season=season, episode=episode))
