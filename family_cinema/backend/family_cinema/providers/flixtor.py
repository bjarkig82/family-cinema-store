"""Authenticated Flixtor title-page lookup for the household's saved account.

Flixtor hides its catalogue search from signed-out visitors. This adapter signs
in with the backend-only account credentials, searches by the exact IMDb title
ID and returns only a validated Flixtor watch URL. Credentials, cookies and
provider HTML never leave the backend.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import html
import json
import re
from threading import RLock
from time import monotonic
from typing import Callable, Literal
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, SecretStr
from sqlalchemy.orm import Session

from ..flixtor_account import FlixtorAccount, load_flixtor_credentials
from ..models import TitleRef
from .private_http import private_http

DEFAULT_URL = "https://flixtor.vip"
IMDB_ID = re.compile(r"^tt[0-9]{7,}$")
CSRF_TOKEN = re.compile(r'<meta name="csrf-token" content="([^"]+)"')
RESULT_HREF = re.compile(r'data-href="([^"]+)"')
WATCH_PATH = re.compile(r"^/watch/(movie|tv)/([1-9][0-9]*)/[^/?#\s\"'<>]+$")
MEDIA_FILE = re.compile(
    r"\.(?:mp4|m4v|m4s|mkv|mov|webm|avi|mpeg|mpg|ts|mp3|aac|flac|ogg|m3u8?|mpd|torrent|zip)$",
    re.IGNORECASE,
)
MAX_PAGE_BYTES = 2 * 1024 * 1024
FOUND_TTL = timedelta(hours=6)
MISSING_TTL = timedelta(minutes=15)
UNAVAILABLE_TTL = timedelta(minutes=2)
LOOKUP_SECONDS = 45


class FlixtorLookup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["found", "not_found", "not_configured", "unavailable"]
    url: str | None = None


@dataclass(frozen=True)
class FlixtorCredentials:
    email: str
    password: SecretStr
    revision: str

    @classmethod
    def from_pair(cls, email: str, password: SecretStr) -> "FlixtorCredentials":
        payload = email + "\0" + password.get_secret_value()
        return cls(email, password, sha256(payload.encode("utf-8")).hexdigest())


def load_credentials(session: Session, settings) -> FlixtorCredentials | None:
    """Prefer an explicit account row, then use local development environment values."""
    if session.get(FlixtorAccount, 1) is not None:
        # A disabled saved account must stay disabled even when development
        # environment credentials are present.
        pair = load_flixtor_credentials(session, settings.data_dir)
    elif settings.flixtor_email and settings.flixtor_password:
        pair = (settings.flixtor_email.get_secret_value(), settings.flixtor_password)
    else:
        pair = None
    if pair is None or not pair[0] or not pair[1].get_secret_value():
        return None
    return FlixtorCredentials.from_pair(*pair)


class _FlixtorFailure(Exception):
    pass


class _SessionExpired(_FlixtorFailure):
    pass


class _FlixtorUnavailable(_FlixtorFailure):
    pass


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and monotonic() >= deadline:
        raise TimeoutError("Flixtor lookup deadline reached")


def _request_timeout(deadline: float | None) -> httpx.Timeout:
    if deadline is None:
        return httpx.Timeout(10, connect=5)
    _check_deadline(deadline)
    remaining = min(10, deadline - monotonic())
    if remaining <= 0:
        raise TimeoutError("Flixtor lookup deadline reached")
    return httpx.Timeout(remaining, connect=min(5, remaining))


def _read_bounded(response: httpx.Response, deadline: float | None) -> bytes:
    body = bytearray()
    _check_deadline(deadline)
    for chunk in response.iter_bytes():
        _check_deadline(deadline)
        if len(body) + len(chunk) > MAX_PAGE_BYTES:
            raise _FlixtorFailure()
        body.extend(chunk)
    _check_deadline(deadline)
    return bytes(body)


class FlixtorService:
    def __init__(self, base_url: str = DEFAULT_URL, *, transport: httpx.BaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None):
        parsed = urlsplit(base_url)
        if (parsed.scheme != "https" or not parsed.netloc or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment):
            raise ValueError("Flixtor must use an HTTPS origin")
        self.base_url = f"{parsed.scheme}://{parsed.netloc}"
        self._transport = transport
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = RLock()
        self._client: httpx.Client | None = None
        self._client_revision: str | None = None
        self._signed_in_revision: str | None = None
        self._cache: dict[tuple[str, int, str], tuple[datetime, FlixtorLookup]] = {}

    def lookup(self, ref: TitleRef, imdb_id: str | None, credentials: FlixtorCredentials,
               on_signed_in: Callable[[], None] | None = None, *,
               deadline: float | None = None) -> FlixtorLookup:
        key = (ref.kind, ref.tmdb_id, credentials.revision)
        deadline = monotonic() + LOOKUP_SECONDS if deadline is None else deadline
        if not imdb_id or not IMDB_ID.fullmatch(imdb_id):
            return FlixtorLookup(status="not_found")
        with self._lock:
            cached = self._cache.get(key)
            now = self._clock()
            if cached is not None and cached[0] > now:
                return cached[1]
            try:
                try:
                    text = self._search(self._client_for(credentials), credentials, imdb_id, on_signed_in,
                                        deadline=deadline)
                except _SessionExpired:
                    # Flixtor redirects expired sessions to its homepage. Sign in
                    # once more and retry this lookup only.
                    text = self._search(self._client_for(credentials, relogin=True), credentials, imdb_id,
                                        on_signed_in, deadline=deadline)
                url = self._match(text, ref.kind)
            except (_FlixtorFailure, httpx.HTTPError, TimeoutError, OSError, ValueError):
                return self._remember(key, FlixtorLookup(status="unavailable"), UNAVAILABLE_TTL)
            result = FlixtorLookup(status="found", url=url) if url else FlixtorLookup(status="not_found")
            return self._remember(key, result, FOUND_TTL if url else MISSING_TTL)

    def close(self) -> None:
        with self._lock:
            self._close_client()

    def _client_for(self, credentials: FlixtorCredentials, *, relogin: bool = False) -> httpx.Client:
        if self._client is None or self._client_revision != credentials.revision:
            self._close_client()
            self._client = httpx.Client(
                base_url=self.base_url, transport=self._transport, follow_redirects=False,
                trust_env=False, timeout=httpx.Timeout(10, connect=5),
                headers={
                    "User-Agent": "FamilyCinema/0.1 (Home Assistant app)",
                    "Accept": "text/html,application/xhtml+xml",
                },
            )
            self._client_revision = credentials.revision
            self._signed_in_revision = None
        if relogin:
            self._signed_in_revision = None
        return self._client

    def _authorized_get(self, client: httpx.Client, credentials: FlixtorCredentials,
                        on_signed_in: Callable[[], None] | None, url: str, accept: str, *,
                        deadline: float | None = None) -> str:
        if self._signed_in_revision != credentials.revision:
            self._sign_in(client, credentials, on_signed_in, deadline=deadline)
        with private_http():
            with client.stream("GET", url, headers={"Accept": accept},
                               timeout=_request_timeout(deadline)) as response:
                if response.is_redirect:
                    self._signed_in_revision = None
                    raise _SessionExpired()
                if response.status_code != 200:
                    raise _FlixtorUnavailable()
                body = _read_bounded(response, deadline)
                return body.decode(response.encoding or "utf-8", errors="replace")

    def _search(self, client: httpx.Client, credentials: FlixtorCredentials, imdb_id: str,
                on_signed_in: Callable[[], None] | None = None, *,
                deadline: float | None = None) -> str:
        return self._authorized_get(client, credentials, on_signed_in, f"/search/{imdb_id}",
                                    "text/html,application/xhtml+xml", deadline=deadline)

    def _sign_in(self, client: httpx.Client, credentials: FlixtorCredentials,
                 on_signed_in: Callable[[], None] | None = None, *,
                 deadline: float | None = None) -> None:
        with private_http():
            with client.stream("GET", "/", timeout=_request_timeout(deadline)) as home:
                if home.status_code != 200:
                    raise _FlixtorUnavailable()
                text = _read_bounded(home, deadline).decode(
                    home.encoding or "utf-8", errors="replace")
            token = CSRF_TOKEN.search(text)
            if token is None:
                raise _FlixtorUnavailable()
            with client.stream(
                "POST", "/ajax/viplogin",
                content=json.dumps({
                    "uname": credentials.email,
                    "passw": credentials.password.get_secret_value(),
                }),
                headers={
                    "Content-Type": "application/json",
                    "X-CSRF-TOKEN": token.group(1),
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": self.base_url + "/",
                }, timeout=_request_timeout(deadline),
            ) as response:
                if response.status_code != 200:
                    raise _FlixtorUnavailable()
                text = _read_bounded(response, deadline).decode(
                    response.encoding or "utf-8", errors="replace")
        if '"expired"' in text:
            raise _FlixtorUnavailable()
        self._signed_in_revision = credentials.revision
        if on_signed_in is not None:
            on_signed_in()

    def _match(self, text: str, kind: str) -> str | None:
        found: set[str] = set()
        for raw in RESULT_HREF.findall(text):
            parsed = urlsplit(urljoin(self.base_url + "/", html.unescape(raw).strip()))
            match = WATCH_PATH.fullmatch(parsed.path)
            if (parsed.scheme != "https" or f"{parsed.scheme}://{parsed.netloc}" != self.base_url
                    or parsed.query or parsed.fragment or match is None or match.group(1) != kind
                    or MEDIA_FILE.search(parsed.path)):
                continue
            found.add(self.base_url + parsed.path)
        return found.pop() if len(found) == 1 else None

    def _remember(self, key: tuple[str, int, str], result: FlixtorLookup, ttl: timedelta) -> FlixtorLookup:
        now = self._clock()
        with self._lock:
            if len(self._cache) >= 512:
                self._cache = {item: value for item, value in self._cache.items() if value[0] > now}
                if len(self._cache) >= 512:
                    self._cache.clear()
            self._cache[key] = (now + ttl, result)
        return result

    def _close_client(self) -> None:
        if self._client is not None:
            self._client.close()
        self._client = None
        self._client_revision = None
        self._signed_in_revision = None
