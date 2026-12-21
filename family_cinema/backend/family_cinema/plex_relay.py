"""Serve authorized Plex and Jellyfin media over short-lived LAN media capabilities.

Upstream credentials stay here: receivers only ever see relay URLs.
"""
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, field
import logging
import re
from secrets import token_urlsafe
import socket
from time import monotonic
from typing import Awaitable, Callable
from urllib.parse import urljoin, urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.responses import StreamingResponse
import httpx
from uvicorn import Config, Server

from .providers.jellyfin import (JellyfinAddressError, JellyfinHls, JellyfinStream, require_allowed, same_server,
                                 without_secret_params)
from .providers.plex import PlexStream
from .providers.private_http import private_http
from .relay_discovery import UNAVAILABLE, RelayProbe, RelayProblem
from .remote_media import PlexRelayMedia, RelayHlsMedia, RelayPlaylistMedia, plex_relay_origin


CAST_PORT = 8100
START_LEASE = 120
ACTIVE_LEASE = 12 * 60 * 60
MAX_LEASES = 16
# Recheck a detected origin now and then, and a failed detection sooner.
SUCCESS_TTL = 5 * 60
FAILURE_TTL = 30
BYTE_RANGE = re.compile(r"bytes=(?:[0-9]{1,20}-[0-9]{0,20}|-[0-9]{1,20})")
SIZE = re.compile(r"bytes 0-0/([1-9][0-9]{0,19})")
LOGGER = logging.getLogger(__name__)


RELAY_REQUIRED = "Subtitles need the Cast media relay. Ask an administrator to set it up."
CONFIGURE = "Configure the Cast media relay in the Home Assistant app settings."
PLEX_UNSUPPORTED = "Plex could not start a seekable direct stream. Use Open in Plex."
# Plex and Jellyfin media and Flixtor subtitle playlists share one lease cap.
TOO_MANY = "Too many Cast streams are active."

# Proxied Jellyfin HLS: how much of an upstream playlist is read, and how many URIs one lease maps.
MAX_PLAYLIST_BYTES = 1024 * 1024
MAX_HLS_PATHS = 50_000
# Jellyfin holds a playlist or segment request until its encoder has produced it.
HLS_TIMEOUT = httpx.Timeout(12, connect=4, read=60)
HLS_NAME = re.compile(r"main\.m3u8|p([0-9]{1,5})\.m3u8|s([0-9]{1,5})\.(ts|mp4|m4s|aac|vtt)")
SEGMENT_TYPES = {"ts": "video/mp2t", "mp4": "video/mp4", "m4s": "video/iso.segment", "aac": "audio/aac",
                 "vtt": "text/vtt"}
URI_ATTRIBUTE = re.compile(r'URI="([^"]*)"')
# Tags whose URI attribute names a playlist rather than a segment.
PLAYLIST_TAGS = ("#EXT-X-MEDIA:", "#EXT-X-I-FRAME-STREAM-INF:")
MPEGURL = "application/vnd.apple.mpegurl"


class PlexRelayError(Exception):
    pass


class MediaServer(Server):
    @contextmanager
    def capture_signals(self):
        # Main uvicorn owns process signals.
        yield


@dataclass
class Lease:
    source: PlexStream | JellyfinStream = field(repr=False)
    size: str
    valid: Callable[[], bool] = field(repr=False)
    expires: float
    active: bool = False
    revoked: bool = False
    requests: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(4))

    def available(self):
        return not self.revoked and monotonic() < self.expires


@dataclass
class PlaylistLease:
    master: str = field(repr=False)
    subtitles: str = field(repr=False)
    valid: Callable[[], bool] = field(repr=False)
    expires: float
    active: bool = False
    revoked: bool = False

    def available(self):
        return not self.revoked and monotonic() < self.expires


PLAYLISTS = ("master.m3u8", "subtitles.m3u8")


class _PathsFull(Exception):
    pass


@dataclass
class HlsProxyLease:
    """A converted Jellyfin stream; on_end runs once whenever the lease leaves the relay."""
    source: JellyfinHls = field(repr=False)
    valid: Callable[[], bool] = field(repr=False)
    expires: float
    on_end: Callable[[], None] = field(repr=False)
    # Upstream absolute URLs by served number, "" for a dropped URI; names[n] is what the relay serves.
    paths: list[str] = field(default_factory=list, repr=False)
    active: bool = False
    revoked: bool = False
    ended: bool = False
    names: list[str] = field(default_factory=list, repr=False)
    known: dict[str, int] = field(default_factory=dict, repr=False)
    requests: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(4))

    def available(self):
        return not self.revoked and monotonic() < self.expires

    def allows(self, url: str) -> bool:
        """Same scheme, host and port as the master playlist, and no token anywhere in the URL."""
        return (bool(url) and same_server(self.source.url, url)
                and self.source.token.get_secret_value() not in url)

    def name_for(self, uri: str, base: str, playlist: bool) -> str:
        """The relay name for an upstream URI, reusing the number of a URI seen before."""
        try:
            resolved = without_secret_params(urljoin(base, uri.strip()))
            path = urlsplit(resolved).path
        except ValueError:
            resolved, path = uri, ""
        last = path.rsplit("/", 1)[-1]
        extension = last.rsplit(".", 1)[-1].lower() if "." in last else ""
        if playlist or extension == "m3u8":
            kind = "m3u8"
        elif extension in SEGMENT_TYPES:
            kind = extension
        else:
            kind = None  # a type the relay doesn't serve, such as a key file
        key = f"{kind} {resolved}"
        if key not in self.known:
            if len(self.paths) >= MAX_HLS_PATHS:
                raise _PathsFull
            number = self.known[key] = len(self.paths)
            self.paths.append(resolved if kind and self.allows(resolved) else "")
            self.names.append(f"p{number}.m3u8" if kind == "m3u8" else f"s{number}.{kind or 'ts'}")
        return self.names[self.known[key]]

    def leaks(self, line: str) -> bool:
        lowered = line.lower()
        secrets = ("://", "apikey", "api_key", self.source.token.get_secret_value().lower())
        # The host as a whole name, so a server called "media" doesn't drop #EXT-X-MEDIA lines.
        host = (urlsplit(self.source.url).hostname or "").lower()
        return (any(secret in lowered for secret in secrets) or not host
                or re.search(rf"(?<![a-z0-9.-]){re.escape(host)}(?![a-z0-9-])", lowered) is not None)

    def rewrite(self, text: str, base: str) -> str | None:
        """Every URI becomes a relay name; tag lines that could still reveal the server are dropped."""
        lines, playlist_next = [], False
        try:
            for line in text.splitlines():
                line = line.strip()
                if not line.startswith("#"):
                    if line:
                        line = self.name_for(line, base, playlist_next)
                        playlist_next = False
                    lines.append(line)
                    continue
                playlist = line.startswith(PLAYLIST_TAGS)
                line = URI_ATTRIBUTE.sub(lambda found: f'URI="{self.name_for(found[1], base, playlist)}"', line)
                playlist_next = playlist_next or line.startswith("#EXT-X-STREAM-INF:")
                if not self.leaks(line):
                    lines.append(line)
        except _PathsFull:
            return None
        return "\n".join(lines) + "\n"


def _params(source: PlexStream | JellyfinStream) -> dict | None:
    # httpx replaces the URL's own query with an empty params dict, so pass None instead.
    return source.params() or None


def _end(lease: Lease | PlaylistLease | HlsProxyLease):
    lease.revoked = True
    if isinstance(lease, HlsProxyLease) and not lease.ended:
        lease.ended = True
        try:
            lease.on_end()
        except Exception:
            LOGGER.warning("Could not stop a Jellyfin conversion")


async def _pipe(lease: Lease | HlsProxyLease, upstream: httpx.Response):
    """Relay an upstream body while the lease lasts, then free its request slot."""
    try:
        with private_http():
            async for chunk in upstream.aiter_raw():
                if not lease.available():
                    break
                yield chunk
    except httpx.HTTPError:
        pass
    finally:
        try:
            await upstream.aclose()
        finally:
            lease.requests.release()


class PlexRelay:
    """The LAN relay. Its origin is the plex_cast_url override, else detected and rechecked."""

    def __init__(self, address: str | None, transport: httpx.AsyncBaseTransport | None = None):
        self.override = plex_relay_origin(address)
        self.origin = self.override
        self.problem: RelayProblem | None = None if self.override else UNAVAILABLE
        self.detect: Callable[[], Awaitable[RelayProbe]] | None = None
        self.failed = False
        self.expires = 0.0
        self.lock = asyncio.Lock()
        self.client = httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False,
                                        timeout=httpx.Timeout(12, connect=4))
        # Checks that a plain-http Jellyfin host is still local before every upstream fetch.
        self.jellyfin_resolve: Callable = socket.getaddrinfo
        self.app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        self.app.add_api_route("/plex-media/{capability}", self.stream, methods=["GET", "HEAD", "OPTIONS"])
        self.app.add_api_route("/cast-hls/{capability}/{name}", self.playlist, methods=["GET", "HEAD", "OPTIONS"])
        self.app.add_api_route("/relay-hls/{capability}/{name}", self.hls, methods=["GET", "HEAD", "OPTIONS"])
        self.leases: dict[str, Lease | PlaylistLease | HlsProxyLease] = {}
        self.server: Server | None = None
        self.task: asyncio.Task | None = None
        self.listener: socket.socket | None = None

    @property
    def enabled(self) -> bool:
        """Whether the relay can have an origin at all, so its lease monitor is worth running."""
        return not self.failed and (self.override is not None or self.detect is not None)

    async def resolve(self) -> str | None:
        """Refresh the origin when its last check has expired, and return it."""
        if self.failed:
            return None
        if self.override or self.detect is None:
            return self.origin
        async with self.lock:
            if monotonic() < self.expires:
                return self.origin
            try:
                probe = await self.detect()
            except Exception:
                LOGGER.warning("Cast media relay detection failed")
                probe = RelayProbe(None, UNAVAILABLE)
            self.origin, self.problem = probe.origin, probe.problem
            self.expires = monotonic() + (SUCCESS_TTL if probe.origin else FAILURE_TTL)
            return self.origin

    async def discover(self):
        """Keep the detected origin current for code that reads it without awaiting."""
        while not self.failed and self.override is None and self.detect is not None:
            await self.resolve()
            await asyncio.sleep(max(self.expires - monotonic(), 1))

    async def start(self, port: int | None):
        if port is None:
            return
        try:
            self.listener = socket.create_server(("0.0.0.0", port))
        except OSError:
            self.failed = True
            self.origin, self.problem = None, UNAVAILABLE
            LOGGER.warning("Cast media relay could not start")
            return
        self.server = MediaServer(Config(self.app, proxy_headers=False, access_log=False,
                                         lifespan="off", log_config=None, timeout_graceful_shutdown=3))
        self.task = asyncio.create_task(self.server.serve(sockets=[self.listener]))

    async def close(self):
        self.revoke_all()
        if self.server and self.task:
            self.server.should_exit = True
            await self.task
        if self.listener:
            self.listener.close()
        await self.client.aclose()

    def revoke_all(self):
        leases = list(self.leases.values())
        self.leases.clear()
        for lease in leases:
            _end(lease)

    async def revoke_invalid(self):
        for key, lease in list(self.leases.items()):
            if not lease.available() or not await asyncio.to_thread(lease.valid):
                self._remove(key, lease)

    def _remove(self, capability: str, lease: Lease | PlaylistLease | HlsProxyLease):
        if self.leases.get(capability) is lease:
            del self.leases[capability]
        _end(lease)

    def _prune(self):
        for key, lease in list(self.leases.items()):
            if not lease.available():
                self._remove(key, lease)

    async def _require_allowed(self, url: str):
        """Raise JellyfinAddressError (a ValueError) unless the Jellyfin address may be contacted."""
        await asyncio.to_thread(require_allowed, url, self.jellyfin_resolve)

    async def monitor(self, playback):
        while True:
            await asyncio.sleep(4)
            await self.monitor_step(playback)

    async def monitor_step(self, playback):
        await self.revoke_invalid()
        await playback.observe_relay_casts()

    async def issue(self, source: PlexStream | JellyfinStream, native_player: bool, valid: Callable[[], bool],
                    unsupported_message: str = PLEX_UNSUPPORTED):
        if not self.origin:
            raise PlexRelayError(CONFIGURE)
        self._prune()
        jellyfin = isinstance(source, JellyfinStream)
        unreachable = f"Could not reach {'Jellyfin' if jellyfin else 'Plex'} to prepare playback."
        try:
            if jellyfin:
                await self._require_allowed(source.url)
            with private_http():
                async with self.client.stream("GET", source.url, params=_params(source), headers={
                    **source.headers(), "Range": "bytes=0-0", "Accept-Encoding": "identity",
                }) as upstream:
                    size = SIZE.fullmatch(upstream.headers.get("Content-Range", ""))
                    if upstream.status_code != 206 or not size:
                        raise PlexRelayError(unsupported_message)
        except JellyfinAddressError as error:
            raise PlexRelayError(str(error)) from None
        except (httpx.HTTPError, ValueError):
            raise PlexRelayError(unreachable) from None
        if len(self.leases) >= MAX_LEASES:
            raise PlexRelayError(TOO_MANY)
        capability = token_urlsafe(32)
        lease = Lease(source, size[1], valid, monotonic() + START_LEASE)
        self.leases[capability] = lease

        def revoke():
            self._remove(capability, lease)

        return PlexRelayMedia(f"{self.origin}/plex-media/{capability}", source.mime, native_player), revoke

    async def issue_playlists(self, master: str, subtitles: str, native_player: bool,
                              valid: Callable[[], bool]):
        if not self.origin:
            raise PlexRelayError(RELAY_REQUIRED)
        self._prune()
        if len(self.leases) >= MAX_LEASES:
            raise PlexRelayError(TOO_MANY)
        capability = token_urlsafe(32)
        lease = PlaylistLease(master, subtitles, valid, monotonic() + START_LEASE)
        self.leases[capability] = lease

        def revoke():
            self._remove(capability, lease)

        return RelayPlaylistMedia(f"{self.origin}/cast-hls/{capability}/master.m3u8", native_player), revoke

    async def issue_hls(self, source: JellyfinHls, native_player: bool, valid: Callable[[], bool],
                        on_end: Callable[[], None]) -> tuple[RelayHlsMedia, Callable[[], None]]:
        """Proxy a converted Jellyfin stream; on_end runs once when the lease ends, however it ends."""
        if not self.origin:
            raise PlexRelayError(CONFIGURE)
        self._prune()
        if len(self.leases) >= MAX_LEASES:
            raise PlexRelayError(TOO_MANY)
        capability = token_urlsafe(32)
        lease = HlsProxyLease(source, valid, monotonic() + START_LEASE, on_end)
        self.leases[capability] = lease

        def revoke():
            self._remove(capability, lease)

        return RelayHlsMedia(f"{self.origin}/relay-hls/{capability}/main.m3u8", native_player), revoke

    async def playlist(self, capability: str, name: str, request: Request):
        lease = self.leases.get(capability)
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        }
        if (name not in PLAYLISTS or request.url.query or not isinstance(lease, PlaylistLease)
                or not lease.available() or not await asyncio.to_thread(lease.valid)):
            return Response(status_code=404, headers=headers)
        if request.method == "OPTIONS":
            return Response(status_code=204, headers={
                **headers, "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
                "Access-Control-Allow-Headers": "Range",
                "Access-Control-Allow-Private-Network": "true",
            })
        body = (lease.master if name == PLAYLISTS[0] else lease.subtitles).encode()
        headers["Content-Type"] = "application/vnd.apple.mpegurl"
        if request.method == "HEAD":
            return Response(headers={**headers, "Content-Length": str(len(body))})
        if name == PLAYLISTS[0] and not lease.active:
            lease.active = True
            lease.expires = monotonic() + ACTIVE_LEASE
        return Response(body, headers=headers)

    async def stream(self, capability: str, request: Request):
        lease = self.leases.get(capability)
        if not isinstance(lease, Lease):
            lease = None
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Expose-Headers": "Accept-Ranges, Content-Length, Content-Range",
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        }
        if (request.url.query or not lease or not lease.available()
                or not await asyncio.to_thread(lease.valid)):
            return Response(status_code=404, headers=headers)
        if request.method == "OPTIONS":
            return Response(status_code=204, headers={
                **headers, "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
                "Access-Control-Allow-Headers": "Range",
                "Access-Control-Allow-Private-Network": "true",
            })
        headers.update({"Content-Type": lease.source.mime, "Accept-Ranges": "bytes"})
        if request.method == "HEAD":
            return Response(headers={**headers, "Content-Length": lease.size})
        byte_range = request.headers.get("Range")
        if byte_range and not BYTE_RANGE.fullmatch(byte_range):
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{lease.size}"})
        if isinstance(lease.source, JellyfinStream):
            try:
                await self._require_allowed(lease.source.url)
            except ValueError:
                return Response(status_code=502, headers=headers)
        if lease.requests.locked():
            return Response(status_code=429, headers=headers)
        await lease.requests.acquire()
        upstream_headers = {**lease.source.headers(), "Accept-Encoding": "identity"}
        if byte_range:
            upstream_headers["Range"] = byte_range
        try:
            with private_http():
                upstream = await self.client.send(self.client.build_request(
                    "GET", lease.source.url, params=_params(lease.source), headers=upstream_headers,
                ), stream=True)
        except (httpx.HTTPError, ValueError):
            lease.requests.release()
            return Response(status_code=502, headers=headers)
        except BaseException:
            lease.requests.release()
            raise
        if not lease.available() or upstream.status_code not in (200, 206, 416):
            await upstream.aclose()
            lease.requests.release()
            return Response(status_code=502, headers=headers)
        for name in ("Content-Length", "Content-Range"):
            if name in upstream.headers:
                headers[name] = upstream.headers[name]
        if upstream.status_code == 416:
            await upstream.aclose()
            lease.requests.release()
            headers.pop("Content-Length", None)
            return Response(status_code=416, headers=headers)
        if not lease.active:
            lease.active = True
            lease.expires = monotonic() + ACTIVE_LEASE
        return StreamingResponse(_pipe(lease, upstream), status_code=upstream.status_code, headers=headers)

    async def hls(self, capability: str, name: str, request: Request):
        lease = self.leases.get(capability)
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Expose-Headers": "Accept-Ranges, Content-Length, Content-Range",
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        }
        found = HLS_NAME.fullmatch(name)
        if (not found or request.url.query or not isinstance(lease, HlsProxyLease)
                or not lease.available() or not await asyncio.to_thread(lease.valid)):
            return Response(status_code=404, headers=headers)
        if name == "main.m3u8":
            upstream = lease.source.url
        else:
            number = int(found[1] or found[2])
            if number >= len(lease.names) or lease.names[number] != name:
                return Response(status_code=404, headers=headers)
            upstream = lease.paths[number]
        if request.method == "OPTIONS":
            return Response(status_code=204, headers={
                **headers, "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
                "Access-Control-Allow-Headers": "Range",
                "Access-Control-Allow-Private-Network": "true",
            })
        if not await self._upstream_allowed(lease, upstream):
            return Response(status_code=502, headers=headers)
        if found[3] is None:
            return await self._hls_playlist(lease, upstream, name == "main.m3u8", request, headers)
        return await self._hls_segment(lease, upstream, found[3], request, headers)

    async def _upstream_allowed(self, lease: HlsProxyLease, url: str) -> bool:
        if not lease.allows(url):
            return False
        try:
            await self._require_allowed(url)
        except ValueError:
            return False
        return True

    async def _hls_playlist(self, lease: HlsProxyLease, url: str, main: bool, request: Request, headers: dict):
        body = bytearray()
        try:
            with private_http():
                async with self.client.stream("GET", url, headers=lease.source.headers(),
                                              timeout=HLS_TIMEOUT) as upstream:
                    if upstream.status_code != 200:
                        return Response(status_code=502, headers=headers)
                    async for chunk in upstream.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_PLAYLIST_BYTES:
                            return Response(status_code=502, headers=headers)
            text = body.decode("utf-8-sig")
        except (httpx.HTTPError, ValueError):
            return Response(status_code=502, headers=headers)
        rewritten = lease.rewrite(text, url) if text.lstrip().startswith("#EXTM3U") else None
        if rewritten is None or not lease.available():
            return Response(status_code=502, headers=headers)
        content = rewritten.encode()
        headers["Content-Type"] = MPEGURL
        if request.method == "HEAD":
            return Response(headers={**headers, "Content-Length": str(len(content))})
        if main and not lease.active:
            lease.active = True
            lease.expires = monotonic() + ACTIVE_LEASE
        return Response(content, headers=headers)

    async def _hls_segment(self, lease: HlsProxyLease, url: str, extension: str, request: Request,
                           headers: dict):
        headers["Content-Type"] = SEGMENT_TYPES[extension]
        if request.method == "HEAD":
            return Response(headers=headers)
        byte_range = request.headers.get("Range")
        if byte_range and not BYTE_RANGE.fullmatch(byte_range):
            return Response(status_code=416, headers=headers)
        if lease.requests.locked():
            return Response(status_code=429, headers=headers)
        await lease.requests.acquire()
        upstream_headers = {**lease.source.headers(), "Accept-Encoding": "identity"}
        if byte_range:
            upstream_headers["Range"] = byte_range
        try:
            with private_http():
                upstream = await self.client.send(self.client.build_request(
                    "GET", url, headers=upstream_headers, timeout=HLS_TIMEOUT), stream=True)
        except (httpx.HTTPError, ValueError):
            lease.requests.release()
            return Response(status_code=502, headers=headers)
        except BaseException:
            lease.requests.release()
            raise
        if not lease.available() or upstream.status_code not in (200, 206):
            await upstream.aclose()
            lease.requests.release()
            return Response(status_code=502, headers=headers)
        for header in ("Content-Length", "Content-Range"):
            if header in upstream.headers:
                headers[header] = upstream.headers[header]
        return StreamingResponse(_pipe(lease, upstream), status_code=upstream.status_code, headers=headers)
