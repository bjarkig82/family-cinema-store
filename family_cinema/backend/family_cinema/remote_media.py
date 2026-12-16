"""Backend-owned remote media and exact Cast observation identity."""
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
import re
from typing import Literal
from urllib.parse import urlsplit


RemoteMime = Literal["video/mp4", "video/webm", "application/x-mpegURL"]
MIMES: dict[str, RemoteMime] = {".mp4": "video/mp4", ".webm": "video/webm"}
HLS: RemoteMime = "application/x-mpegURL"
HOST = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$")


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
