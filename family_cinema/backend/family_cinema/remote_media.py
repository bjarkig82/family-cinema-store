"""Backend-owned remote media and exact Cast observation identity."""
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Network
import re
from typing import Literal
from urllib.parse import urlsplit


RemoteMime = Literal["video/mp4", "video/webm", "application/x-mpegURL"]
MIMES: dict[str, RemoteMime] = {".mp4": "video/mp4", ".webm": "video/webm"}
HLS: RemoteMime = "application/x-mpegURL"
HOST = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")
LAN_NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")))


@dataclass(frozen=True)
class RemoteMedia:
    """A sensitive URL whose CDN and container were approved by a resolver.

    The URL is necessarily shared with Home Assistant Core and the selected
    receiver. It is never a client input; Family Cinema must not log or persist it.
    """

    url: str = field(repr=False)
    media_type: RemoteMime
    allowed_hosts: tuple[str, ...] = field(repr=False)
    native_player: bool = False

    def __post_init__(self):
        self.validate()

    @property
    def cast_content_type(self) -> str:
        # OpenChromecast selects video output only for a video content type.
        # mpv/VLC still detect the HLS format from the validated URL response.
        return "video" if self.native_player and self.media_type == HLS else self.media_type

    def validate(self) -> None:
        invalid = ValueError("Unsupported remote media target")
        if not isinstance(self.url, str) or not 1 <= len(self.url) <= 8192 or not self.url.isascii():
            raise invalid
        if re.search(r"[\x00-\x20\x7f\\#]", self.url):
            raise invalid
        if (not isinstance(self.allowed_hosts, tuple) or not 1 <= len(self.allowed_hosts) <= 8
                or any(not isinstance(host, str) or HOST.fullmatch(host) is None
                       for host in self.allowed_hosts)):
            raise invalid
        try:
            parsed = urlsplit(self.url)
            port = parsed.port
        except (ValueError, TypeError):
            raise invalid from None
        host = parsed.hostname
        if (parsed.scheme != "https" or not parsed.netloc or parsed.username is not None
                or parsed.password is not None or parsed.fragment or port not in (None, 443)
                or host is None or HOST.fullmatch(host) is None):
            raise invalid
        if not any(host == allowed or host.endswith("." + allowed) for allowed in self.allowed_hosts):
            raise invalid
        if self.media_type == HLS:
            return
        suffix = next((extension for extension in MIMES if parsed.path.lower().endswith(extension)), None)
        if suffix is None or self.media_type != MIMES[suffix]:
            raise invalid


def plex_relay_origin(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
        host = IPv4Address(parts.hostname or "")
        if (parts.scheme == "http" and any(host in network for network in LAN_NETWORKS)
                and parts.netloc == f"{host}:{parts.port}" and parts.port
                and parts.path in ("", "/") and not parts.query and not parts.fragment):
            return f"http://{parts.netloc}"
    except ValueError:
        pass
    return None


@dataclass(frozen=True)
class PlexRelayMedia:
    """An item capability issued by this app's dedicated LAN relay."""

    url: str = field(repr=False)
    media_type: Literal["video/mp4", "video/webm", "video/x-matroska"]
    native_player: bool = False

    def validate(self) -> None:
        parts = urlsplit(self.url)
        if (plex_relay_origin(f"{parts.scheme}://{parts.netloc}") is None
                or not re.fullmatch(r"/plex-media/[A-Za-z0-9_-]{43}", parts.path)
                or parts.query or parts.fragment or parts.username or parts.password
                or self.media_type not in ("video/mp4", "video/webm", "video/x-matroska")
                or (self.media_type == "video/x-matroska" and not self.native_player)):
            raise ValueError("Unsupported Plex relay media target")

    @property
    def cast_content_type(self) -> str:
        return "video" if self.native_player else self.media_type


@dataclass(frozen=True)
class RelayPlaylistMedia:
    """An HLS master capability whose playlists are served from this app's LAN relay."""

    url: str = field(repr=False)
    native_player: bool = False
    media_type: RemoteMime = field(default=HLS, init=False)

    def validate(self) -> None:
        parts = urlsplit(self.url)
        if (plex_relay_origin(f"{parts.scheme}://{parts.netloc}") is None
                or not re.fullmatch(r"/cast-hls/[A-Za-z0-9_-]{43}/master\.m3u8", parts.path)
                or parts.query or parts.fragment or parts.username or parts.password):
            raise ValueError("Unsupported relay playlist target")

    @property
    def cast_content_type(self) -> str:
        return "video" if self.native_player else self.media_type


@dataclass(frozen=True)
class RelayHlsMedia:
    """A converted Jellyfin stream whose playlists and segments the LAN relay proxies."""

    url: str = field(repr=False)
    native_player: bool = False
    media_type: RemoteMime = field(default=HLS, init=False)

    def validate(self) -> None:
        parts = urlsplit(self.url)
        if (plex_relay_origin(f"{parts.scheme}://{parts.netloc}") is None
                or not re.fullmatch(r"/relay-hls/[A-Za-z0-9_-]{43}/main\.m3u8", parts.path)
                or parts.query or parts.fragment or parts.username or parts.password):
            raise ValueError("Unsupported relay HLS target")

    @property
    def cast_content_type(self) -> str:
        return "video" if self.native_player else self.media_type


def media_digest(media_id: str) -> bytes:
    return sha256(media_id.encode("utf-8", errors="surrogatepass")).digest()


@dataclass(frozen=True)
class RemoteCastIdentity:
    registry_id: str
    digest: bytes = field(repr=False)
    requested_at: datetime

    def matches(self, registry_id: str | None, media_id: str | None, updated_at: datetime | None) -> bool:
        return (registry_id == self.registry_id and media_id is not None and
                updated_at is not None and updated_at > self.requested_at and
                media_digest(media_id) == self.digest)
