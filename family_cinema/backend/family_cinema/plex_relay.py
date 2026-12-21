"""Serve one authorized Plex item over a short-lived LAN media capability."""
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, field
import logging
import re
from secrets import token_urlsafe
import socket
from time import monotonic
from typing import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import StreamingResponse
import httpx
from uvicorn import Config, Server

from .providers.plex import PlexStream
from .providers.private_http import private_http
from .relay_discovery import UNAVAILABLE, RelayProbe, RelayProblem
from .remote_media import PlexRelayMedia, RelayPlaylistMedia, plex_relay_origin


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
# Plex media and Flixtor subtitle playlists share one lease cap.
TOO_MANY = "Too many Cast streams are active."


class PlexRelayError(Exception):
    pass


class MediaServer(Server):
    @contextmanager
    def capture_signals(self):
        # Main uvicorn owns process signals.
        yield


@dataclass
class Lease:
    source: PlexStream = field(repr=False)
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
        self.app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        self.app.add_api_route("/plex-media/{capability}", self.stream, methods=["GET", "HEAD", "OPTIONS"])
        self.app.add_api_route("/cast-hls/{capability}/{name}", self.playlist, methods=["GET", "HEAD", "OPTIONS"])
        self.leases: dict[str, Lease | PlaylistLease] = {}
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
        for lease in self.leases.values():
            lease.revoked = True
        self.leases.clear()

    async def revoke_invalid(self):
        for key, lease in list(self.leases.items()):
            if not lease.available() or not await asyncio.to_thread(lease.valid):
                lease.revoked = True
                self.leases.pop(key, None)

    async def monitor(self, playback):
        while True:
            await asyncio.sleep(4)
            await self.monitor_step(playback)

    async def monitor_step(self, playback):
        await self.revoke_invalid()
        await playback.observe_relay_casts()

    async def issue(self, source: PlexStream, native_player: bool, valid: Callable[[], bool]):
        if not self.origin:
            raise PlexRelayError("Configure the Cast media relay in the Home Assistant app settings.")
        for key, lease in list(self.leases.items()):
            if not lease.available():
                self.leases.pop(key)
        try:
            with private_http():
                async with self.client.stream("GET", source.url, params={"download": 0}, headers={
                    **source.headers(), "Range": "bytes=0-0", "Accept-Encoding": "identity",
                }) as upstream:
                    size = SIZE.fullmatch(upstream.headers.get("Content-Range", ""))
                    if upstream.status_code != 206 or not size:
                        raise PlexRelayError("Plex could not start a seekable direct stream. Use Open in Plex.")
        except (httpx.HTTPError, ValueError):
            raise PlexRelayError("Could not reach Plex to prepare playback.") from None
        if len(self.leases) >= MAX_LEASES:
            raise PlexRelayError(TOO_MANY)
        capability = token_urlsafe(32)
        lease = Lease(source, size[1], valid, monotonic() + START_LEASE)
        self.leases[capability] = lease

        def revoke():
            lease.revoked = True
            self.leases.pop(capability, None)

        return PlexRelayMedia(f"{self.origin}/plex-media/{capability}", source.mime, native_player), revoke

    async def issue_playlists(self, master: str, subtitles: str, native_player: bool,
                              valid: Callable[[], bool]):
        if not self.origin:
            raise PlexRelayError(RELAY_REQUIRED)
        for key, lease in list(self.leases.items()):
            if not lease.available():
                self.leases.pop(key)
        if len(self.leases) >= MAX_LEASES:
            raise PlexRelayError(TOO_MANY)
        capability = token_urlsafe(32)
        lease = PlaylistLease(master, subtitles, valid, monotonic() + START_LEASE)
        self.leases[capability] = lease

        def revoke():
            lease.revoked = True
            self.leases.pop(capability, None)

        return RelayPlaylistMedia(f"{self.origin}/cast-hls/{capability}/master.m3u8", native_player), revoke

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
        if lease.requests.locked():
            return Response(status_code=429, headers=headers)
        await lease.requests.acquire()
        upstream_headers = {**lease.source.headers(), "Accept-Encoding": "identity"}
        if byte_range:
            upstream_headers["Range"] = byte_range
        try:
            with private_http():
                upstream = await self.client.send(self.client.build_request(
                    "GET", lease.source.url, params={"download": 0}, headers=upstream_headers,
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

        async def body():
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

        return StreamingResponse(body(), status_code=upstream.status_code, headers=headers)
