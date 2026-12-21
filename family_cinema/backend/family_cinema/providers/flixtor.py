"""Authenticated Flixtor title-page lookup for the household's saved account.

Flixtor hides its catalogue search from signed-out visitors. This adapter signs
in with the backend-only account credentials, searches by the exact IMDb title
ID and returns only a validated Flixtor watch URL. Credentials, cookies and
provider HTML never leave the backend.
"""
from __future__ import annotations

import base64
import binascii
import codecs
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import html
from html.parser import HTMLParser
import json
import logging
import re
from threading import RLock
from time import monotonic
from typing import Callable, Literal
from urllib.parse import parse_qsl, urljoin, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, SecretStr
from sqlalchemy.orm import Session

from ..flixtor_account import FlixtorAccount, load_flixtor_credentials
from ..models import EpisodeRef, TitleRef
from ..remote_media import HLS, RemoteMedia
from .flixtor_subtitles import CaptionCache, CaptionChoice, CaptionTrack, caption_tracks, extinf
from .flixtor_tracks import address_summary, summarize_player, summarize_playlist
from .private_http import private_http

logger = logging.getLogger(__name__)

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
    def __init__(self, code: str = "unsupported"):
        super().__init__()
        self.code = code


class _SessionExpired(_FlixtorFailure):
    pass


class _FlixtorUnavailable(_FlixtorFailure):
    pass


class FlixtorUnavailable(RuntimeError):
    """A temporary provider or transport failure, safe to report publicly."""


MEDIA_HOSTS = ("xcdn.to",)
PLAYER_ID = re.compile(r"[1-9][0-9]{0,9}")
INLINE_PLAYER = re.compile(r"\bplayVid\(\s*(['\"])m\1\s*,\s*([1-9][0-9]{0,9})\s*\)")
# Episode watch pages call playVid('e', series_pid, season, episode[, resume]).
INLINE_EPISODE = re.compile(
    r"\bplayVid\(\s*(['\"])e\1\s*,\s*([1-9][0-9]{0,9})\s*,\s*(0|[1-9][0-9]{0,9})\s*,"
    r"\s*([1-9][0-9]{0,9})\s*(?:,\s*(?:true|false|!0|!1)\s*)?\)")
EPISODE_NUMBER = re.compile(r"0|[1-9][0-9]{0,9}")
MAX_PLAYER_BYTES = 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_MANIFESTS = 8
RESOLUTION_SECONDS = 45
MANIFEST_MIMES = {
    "application/x-mpegurl", "application/vnd.apple.mpegurl",
    "application/mpegurl", "text/plain",
}


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and monotonic() >= deadline:
        raise TimeoutError("Flixtor playback resolution deadline reached")


def _request_timeout(deadline: float | None) -> httpx.Timeout:
    if deadline is None:
        return httpx.Timeout(10, connect=5)
    _check_deadline(deadline)
    remaining = min(10, deadline - monotonic())
    if remaining <= 0:
        raise TimeoutError("Flixtor playback resolution deadline reached")
    return httpx.Timeout(remaining, connect=min(5, remaining))


def _read_bounded(response: httpx.Response, limit: int, deadline: float | None, *,
                  code: str = "player_response") -> bytes:
    body = bytearray()
    _check_deadline(deadline)
    for chunk in response.iter_bytes():
        _check_deadline(deadline)
        if len(body) + len(chunk) > limit:
            raise _FlixtorFailure(code)
        body.extend(chunk)
    _check_deadline(deadline)
    return bytes(body)


def _attribute_list(line: str) -> dict[str, list[str]]:
    if ":" not in line:
        raise _FlixtorFailure("manifest_format")
    parts: list[str] = []
    current: list[str] = []
    quoted = False
    for char in line.split(":", 1)[1]:
        if char == '"':
            quoted = not quoted
        if char == "," and not quoted:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    if quoted:
        raise _FlixtorFailure("manifest_format")
    parts.append("".join(current).strip())
    result: dict[str, list[str]] = {}
    for part in parts:
        name, separator, value = part.partition("=")
        name = name.strip().upper()
        value = value.strip()
        if not separator or re.fullmatch(r"[A-Z0-9-]+", name) is None:
            raise _FlixtorFailure("manifest_format")
        if value.startswith('"'):
            if len(value) < 2 or not value.endswith('"') or '"' in value[1:-1]:
                raise _FlixtorFailure("manifest_format")
            value = value[1:-1]
        elif '"' in value:
            raise _FlixtorFailure("manifest_format")
        result.setdefault(name, []).append(value)
    return result


class _MoviePlayers(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids: list[str] = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if ("rowclick" in values.get("class", "").split() and values.get("data-typ") == "m"
                and PLAYER_ID.fullmatch(values.get("data-pid", ""))):
            self.ids.append(values["data-pid"])


class _EpisodePlayers(HTMLParser):
    """Collect player IDs from clickable listing rows for one exact episode."""

    def __init__(self, season: int, episode: int):
        super().__init__()
        self.season = season
        self.episode = episode
        self.ids: list[str] = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if ("rowclick" not in values.get("class", "").split() or values.get("data-typ") != "e"
                or not PLAYER_ID.fullmatch(values.get("data-pid") or "")):
            return
        season, episode = values.get("data-pes") or "", values.get("data-pep") or ""
        if (EPISODE_NUMBER.fullmatch(season) and EPISODE_NUMBER.fullmatch(episode)
                and (int(season), int(episode)) == (self.season, self.episode)):
            self.ids.append(values["data-pid"])


def _episode_pid(page: str, ref: EpisodeRef) -> str | None:
    # Series pages list every season's rows. An episode deep link also starts
    # an inline player; both must agree, and other episodes are ignored.
    found = {match.group(2) for match in INLINE_EPISODE.finditer(page)
             if (int(match.group(3)), int(match.group(4))) == (ref.season, ref.episode)}
    parser = _EpisodePlayers(ref.season, ref.episode)
    parser.feed(page)
    parser.close()
    found.update(parser.ids)
    return found.pop() if len(found) == 1 else None


def _cast_subject(ref: TitleRef | EpisodeRef) -> str:
    if isinstance(ref, EpisodeRef):
        return f"tmdb_id={ref.series.tmdb_id} season={ref.season} episode={ref.episode}"
    return f"tmdb_id={ref.tmdb_id}"


def _movie_pid(page: str) -> str | None:
    # Watch pages normally auto-start one inline player. Other rows can be
    # alternate sources, so the provider's explicit inline choice wins.
    inline = {match.group(2) for match in INLINE_PLAYER.finditer(page)}
    if inline:
        return inline.pop() if len(inline) == 1 else None
    parser = _MoviePlayers()
    parser.feed(page)
    parser.close()
    found = set(parser.ids)
    return found.pop() if len(found) == 1 else None


def _rot47(value: str) -> str:
    return "".join(chr(33 + (ord(char) + 14) % 94) if 33 <= ord(char) <= 126 else char
                   for char in value)


def _player_json(raw: str):
    """Decode the public web player's documented obfuscation, then raw JSON."""
    try:
        rotated = codecs.decode(raw, "rot13")
        compact = "".join(rotated.split())
        decoded = base64.b64decode(compact + "=" * (-len(compact) % 4), validate=True)
        if len(decoded) > MAX_PLAYER_BYTES:
            raise ValueError("Player response too large")
        return json.loads(_rot47(decoded.decode("utf-8")))
    except (ValueError, UnicodeError, binascii.Error):
        return json.loads(raw)


def _hls_url(raw: str, base: str | None = None, *, cast_enabled: bool = False) -> RemoteMedia:
    try:
        media = RemoteMedia(urljoin(base, raw) if base else raw, HLS, MEDIA_HOSTS)
    except ValueError:
        raise _FlixtorFailure("manifest_resource_url" if base else "stream_url") from None
    if cast_enabled:
        try:
            params = parse_qsl(urlsplit(media.url).query, keep_blank_values=True,
                               strict_parsing=True, max_num_fields=32)
        except ValueError:
            raise _FlixtorFailure("stream_url") from None
        if [value for key, value in params if key == "vp"] != ["1"]:
            raise _FlixtorFailure("cast_flag")
    return media


def _read_manifest(client: httpx.Client, url: str, deadline: float | None, *, require_cors: bool) -> str:
    with private_http():
        with client.stream("GET", url, headers={
            "Accept": "application/x-mpegURL,application/vnd.apple.mpegurl,text/plain",
        }, timeout=_request_timeout(deadline)) as response:
            if response.status_code != 200:
                raise _FlixtorUnavailable()
            mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
            if mime not in MANIFEST_MIMES:
                raise _FlixtorFailure("manifest_content_type")
            if require_cors and response.headers.get("access-control-allow-origin", "").strip() != "*":
                raise _FlixtorFailure("manifest_cors")
            body = _read_bounded(response, MAX_MANIFEST_BYTES, deadline, code="manifest_limit")
    try:
        text = body.decode("utf-8-sig")
    except UnicodeError:
        raise _FlixtorFailure("manifest_format") from None
    if not text.startswith("#EXTM3U"):
        raise _FlixtorFailure("manifest_format")
    return text


@dataclass(frozen=True)
class ValidatedHls:
    playlist: str = field(repr=False)
    duration: float | None  # None when the video playlist gives no usable #EXTINF sum


@dataclass(frozen=True)
class FlixtorStream:
    media: RemoteMedia
    playlist: str = field(repr=False)
    duration: float | None
    captions: tuple[CaptionTrack, ...]


def _validate_hls(client: httpx.Client, media: RemoteMedia, deadline: float | None = None, *,
                  require_cors: bool = True) -> ValidatedHls:
    """Bound playlists, reject encryption and approve every referenced host.

    Returns the top-level playlist text and, best effort, the total duration of the video
    media playlist. The duration only enables subtitles, so it never refuses a stream.
    """
    top: str | None = None
    duration: float | None = None
    video_url: str | None = media.url  # the playlist whose #EXTINF sum is the duration
    pending = [(media.url, 0)]
    seen: set[str] = set()
    resource_tags = (
        "#EXT-X-KEY:", "#EXT-X-MAP:", "#EXT-X-MEDIA:", "#EXT-X-I-FRAME-STREAM-INF:",
        "#EXT-X-PART:", "#EXT-X-PRELOAD-HINT:", "#EXT-X-SESSION-DATA:",
    )
    playlist_tags = ("#EXT-X-MEDIA:", "#EXT-X-I-FRAME-STREAM-INF:")
    while pending:
        _check_deadline(deadline)
        url, depth = pending.pop(0)
        if url in seen:
            continue
        if len(seen) >= MAX_MANIFESTS:
            raise _FlixtorFailure("manifest_limit")
        seen.add(url)
        text = _read_manifest(client, url, deadline, require_cors=require_cors)
        if top is None:
            top = text
        total: float | None = 0.0
        variants: list[str] = []
        first_video: str | None = None
        expect_variant = False
        ended = False
        for raw_line in text.splitlines():
            _check_deadline(deadline)
            line = raw_line.strip()
            if not line:
                continue
            upper = line.upper()
            if upper.startswith("#EXT-X-STREAM-INF:"):
                expect_variant = True
                continue
            if line.startswith("#"):
                if upper.startswith("#EXT-X-ENDLIST"):
                    ended = True
                if upper.startswith("#EXTINF:") and total is not None:
                    try:
                        total += extinf(line)
                    except ValueError:
                        total = None
                if upper.startswith("#EXT-X-SESSION-KEY:"):
                    raise _FlixtorFailure("manifest_encryption")
                if upper.startswith(("#EXT-X-CONTENT-STEERING:", "#EXT-X-RENDITION-REPORT:")):
                    raise _FlixtorFailure("manifest_format")
                if upper.startswith(resource_tags):
                    attributes = _attribute_list(line)
                    if upper.startswith("#EXT-X-KEY:") and attributes.get("METHOD") != ["NONE"]:
                        raise _FlixtorFailure("manifest_encryption")
                    resources = attributes.get("URI", [])
                    if len(resources) > 1 or (not resources and upper.startswith(
                            ("#EXT-X-MAP:", "#EXT-X-I-FRAME-STREAM-INF:"))):
                        raise _FlixtorFailure("manifest_format")
                    if resources:
                        resource = _hls_url(html.unescape(resources[0]), url).url
                        if upper.startswith(playlist_tags):
                            variants.append(resource)
                elif "URI=" in upper or "SERVER-URI=" in upper:
                    raise _FlixtorFailure("manifest_format")
                continue
            resource = _hls_url(html.unescape(line), url).url
            if expect_variant:
                variants.append(resource)
                if first_video is None:
                    first_video = resource
                expect_variant = False
        if expect_variant or (not variants and not ended):
            raise _FlixtorFailure("manifest_format")
        if variants and depth >= 2:
            raise _FlixtorFailure("manifest_limit")
        if url == video_url:
            if variants:
                video_url = first_video
            else:
                duration = total
        pending.extend((variant, depth + 1) for variant in variants)
    if top is None:
        raise _FlixtorFailure("manifest_format")
    return ValidatedHls(top, duration if duration is not None and duration > 0 else None)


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
        self._captions = CaptionCache(self._clock)

    def lookup(self, ref: TitleRef, imdb_id: str | None, credentials: FlixtorCredentials,
               on_signed_in: Callable[[], None] | None = None, *,
               deadline: float | None = None, force_refresh: bool = False) -> FlixtorLookup:
        key = (ref.kind, ref.tmdb_id, credentials.revision)
        deadline = monotonic() + RESOLUTION_SECONDS if deadline is None else deadline
        if not imdb_id or not IMDB_ID.fullmatch(imdb_id):
            return FlixtorLookup(status="not_found")
        if not self._lock.acquire(timeout=max(0, deadline - monotonic())):
            return FlixtorLookup(status="unavailable")
        try:
            cached = self._cache.get(key)
            now = self._clock()
            if cached is not None and cached[0] > now and (not force_refresh or cached[1].status == "unavailable"):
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
        finally:
            self._lock.release()

    def playback(self, ref: TitleRef | EpisodeRef, imdb_id: str | None, credentials: FlixtorCredentials,
                 on_signed_in: Callable[[], None] | None = None, *,
                 deadline: float | None = None, native_player: bool = False) -> RemoteMedia | None:
        """Resolve one cast-enabled movie or exact-episode HLS URL without caching its signature."""
        stream = self.cast_stream(ref, imdb_id, credentials, on_signed_in,
                                  deadline=deadline, native_player=native_player)
        return stream.media if stream else None

    def cast_stream(self, ref: TitleRef | EpisodeRef, imdb_id: str | None, credentials: FlixtorCredentials,
                    on_signed_in: Callable[[], None] | None = None, *,
                    deadline: float | None = None, native_player: bool = False) -> FlixtorStream | None:
        """Resolve the validated stream with its top-level playlist, duration and caption tracks.

        For an episode, ``imdb_id`` identifies the series.
        """
        episode = ref if isinstance(ref, EpisodeRef) else None
        title = episode.series if episode else ref
        if episode is None and title.kind != "movie":
            return None
        subject = _cast_subject(ref)
        deadline = monotonic() + RESOLUTION_SECONDS if deadline is None else deadline
        with self._lock:
            found = self._found_url(title, imdb_id, credentials, on_signed_in, deadline)
            if found is None:
                logger.warning("Flixtor Cast rejected %s reason=title_lookup", subject)
                return None
            try:
                client, payload = self._player(found, credentials, on_signed_in, deadline, episode)
                media = _hls_url(payload["file"], cast_enabled=True)
                checked = _validate_hls(client, media, deadline, require_cors=not native_player)
                return FlixtorStream(
                    replace(media, native_player=True) if native_player else media,
                    checked.playlist, checked.duration, tuple(caption_tracks(payload, self.base_url)))
            except (_FlixtorUnavailable, _SessionExpired, httpx.HTTPError, TimeoutError, OSError):
                raise FlixtorUnavailable() from None
            except _FlixtorFailure as error:
                logger.warning("Flixtor Cast rejected %s reason=%s", subject, error.code)
                return None
            except (ValueError, RecursionError):
                logger.warning("Flixtor Cast rejected %s reason=unsupported", subject)
                return None

    def caption_choices(self, ref: TitleRef | EpisodeRef, imdb_id: str | None, credentials: FlixtorCredentials,
                        on_signed_in: Callable[[], None] | None = None, *,
                        deadline: float | None = None) -> list[CaptionChoice]:
        """List caption labels from the player response only; cached for five minutes."""
        episode = ref if isinstance(ref, EpisodeRef) else None
        title = episode.series if episode else ref
        key = (_cast_subject(ref), credentials.revision)
        deadline = monotonic() + RESOLUTION_SECONDS if deadline is None else deadline
        with self._lock:
            cached = self._captions.get(key)
            if cached is not None:
                return cached
            found = self._found_url(title, imdb_id, credentials, on_signed_in, deadline)
            choices: list[CaptionChoice] = []
            if found is not None:
                try:
                    _, payload = self._player(found, credentials, on_signed_in, deadline, episode)
                    choices = [CaptionChoice(label=track.label, default=track.default)
                               for track in caption_tracks(payload, self.base_url)]
                except (_FlixtorUnavailable, _SessionExpired, httpx.HTTPError, TimeoutError, OSError):
                    raise FlixtorUnavailable() from None
                except _FlixtorFailure as error:
                    logger.warning("Flixtor captions rejected %s reason=%s", key[0], error.code)
                    return []
                except (ValueError, RecursionError):
                    logger.warning("Flixtor captions rejected %s reason=unsupported", key[0])
                    return []
            self._captions.put(key, choices)
            return choices

    def track_report(self, ref: TitleRef | EpisodeRef, imdb_id: str | None, credentials: FlixtorCredentials, *,
                     deadline: float | None = None) -> dict:
        """Describe the audio and subtitle tracks Flixtor offers for one movie or episode.

        Reads the player response and only the top-level playlist. The report
        holds no URL, signature, cookie or provider ID. For an episode,
        ``imdb_id`` identifies the series.
        """
        episode = ref if isinstance(ref, EpisodeRef) else None
        title = episode.series if episode else ref
        deadline = monotonic() + RESOLUTION_SECONDS if deadline is None else deadline
        with self._lock:
            found = self._found_url(title, imdb_id, credentials, None, deadline)
            if found is None:
                return {"status": "not_found"}
            try:
                client, payload = self._player(found, credentials, None, deadline, episode)
                stream = address_summary(payload["file"]) or {}
                stream = {"host": stream.get("host"), "cast_flag": False, "playlist": None}
                try:
                    media = _hls_url(payload["file"])
                except _FlixtorFailure as error:
                    return {"status": "found", "player": summarize_player(payload),
                            "stream": {**stream, "reason": error.code}}
                params = parse_qsl(urlsplit(media.url).query, keep_blank_values=True)
                stream["cast_flag"] = [value for key, value in params if key == "vp"] == ["1"]
                stream["playlist"] = summarize_playlist(
                    _read_manifest(client, media.url, deadline, require_cors=False))
                return {"status": "found", "player": summarize_player(payload), "stream": stream}
            except (_FlixtorUnavailable, _SessionExpired, httpx.HTTPError, TimeoutError, OSError):
                raise FlixtorUnavailable() from None
            except _FlixtorFailure as error:
                return {"status": "unsupported", "reason": error.code}

    def close(self) -> None:
        with self._lock:
            self._close_client()

    def _found_url(self, title: TitleRef, imdb_id: str | None, credentials: FlixtorCredentials,
                   on_signed_in: Callable[[], None] | None, deadline: float) -> str | None:
        found = self.lookup(title, imdb_id, credentials, on_signed_in, deadline=deadline)
        if found.status == "unavailable":
            raise FlixtorUnavailable()
        return found.url if found.status == "found" and found.url else None

    def _player(self, watch_url: str, credentials: FlixtorCredentials,
                on_signed_in: Callable[[], None] | None, deadline: float,
                episode: EpisodeRef | None) -> tuple[httpx.Client, dict]:
        """Return the signed-in client and the decoded player response with its ``file``."""
        client = self._client_for(credentials)
        try:
            raw = self._playback_resources(client, watch_url, credentials, on_signed_in, deadline, episode)
        except _SessionExpired:
            client = self._client_for(credentials, relogin=True)
            raw = self._playback_resources(client, watch_url, credentials, on_signed_in, deadline, episode)
        try:
            payload = _player_json(raw)
        except (ValueError, RecursionError):
            raise _FlixtorFailure("player_response") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("file"), str):
            raise _FlixtorFailure("player_response")
        return client, payload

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
                body = _read_bounded(response, MAX_PAGE_BYTES, deadline)
                return body.decode(response.encoding or "utf-8", errors="replace")

    def _search(self, client: httpx.Client, credentials: FlixtorCredentials, imdb_id: str,
                on_signed_in: Callable[[], None] | None = None, *,
                deadline: float | None = None) -> str:
        return self._authorized_get(client, credentials, on_signed_in, f"/search/{imdb_id}",
                                    "text/html,application/xhtml+xml", deadline=deadline)

    def _playback_resources(self, client: httpx.Client, watch_url: str,
                            credentials: FlixtorCredentials,
                            on_signed_in: Callable[[], None] | None,
                            deadline: float | None, episode: EpisodeRef | None = None) -> str:
        page = self._authorized_get(client, credentials, on_signed_in, watch_url,
                                    "text/html,application/xhtml+xml", deadline=deadline)
        if episode is not None:
            pid = _episode_pid(page, episode)
            if pid is None:
                raise _FlixtorFailure("episode_player")
            path = f"/ajax/v4/e/{pid}/{episode.season}/{episode.episode}"
        else:
            pid = _movie_pid(page)
            if pid is None:
                raise _FlixtorFailure("movie_player")
            path = f"/ajax/v4/m/{pid}"
        return self._authorized_get(client, credentials, on_signed_in, path,
                                    "text/plain,application/json", deadline=deadline)

    def _sign_in(self, client: httpx.Client, credentials: FlixtorCredentials,
                 on_signed_in: Callable[[], None] | None = None, *,
                 deadline: float | None = None) -> None:
        with private_http():
            with client.stream("GET", "/", timeout=_request_timeout(deadline)) as home:
                if home.status_code != 200:
                    raise _FlixtorUnavailable()
                text = _read_bounded(home, MAX_PAGE_BYTES, deadline).decode(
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
                text = _read_bounded(response, MAX_PAGE_BYTES, deadline).decode(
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
