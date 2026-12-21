"""Caption tracks from a Flixtor player response and the HLS text that serves them.

Pure functions: no network or storage. Caption URLs stay inside CaptionTrack.url
(hidden from repr) and are only written into the subtitle playlist.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable
from urllib.parse import urljoin, urlsplit

from pydantic import BaseModel, ConfigDict

from .flixtor_tracks import clean_text

SUBTITLE_PLAYLIST = "subtitles.m3u8"
GROUP_ID = "fc-subs"
URI_ATTRIBUTE = re.compile(r'URI="([^"]*)"', re.IGNORECASE)
SUBTITLES_ATTRIBUTE = re.compile(r',SUBTITLES=("[^"]*"|[^,]*)', re.IGNORECASE)


@dataclass(frozen=True)
class CaptionTrack:
    label: str
    default: bool
    url: str = field(repr=False)


class CaptionChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    default: bool


CAPTION_TTL = timedelta(minutes=5)
CAPTION_CACHE_MAX = 512


def extinf(line: str) -> float:
    """Seconds from an #EXTINF line; ValueError when malformed or out of range."""
    value = float(line.partition(":")[2].partition(",")[0])
    if not 0 <= value < 1e7:
        raise ValueError("EXTINF out of range")
    return value


class CaptionCache:
    """Short-lived cache of caption choices keyed by (subject, credentials revision)."""

    def __init__(self, clock: Callable[[], datetime]):
        self._clock = clock
        self._items: dict[tuple[str, str], tuple[datetime, list[CaptionChoice]]] = {}

    def get(self, key: tuple[str, str]) -> list[CaptionChoice] | None:
        cached = self._items.get(key)
        return list(cached[1]) if cached is not None and cached[0] > self._clock() else None

    def put(self, key: tuple[str, str], choices: list[CaptionChoice]) -> None:
        now = self._clock()
        if len(self._items) >= CAPTION_CACHE_MAX:
            self._items = {k: v for k, v in self._items.items() if v[0] > now}
            if len(self._items) >= CAPTION_CACHE_MAX:
                self._items.clear()
        self._items[key] = (now + CAPTION_TTL, list(choices))


def _allowed_url(value: object, origin: str) -> bool:
    if not isinstance(value, str):
        return False
    if re.search(r"[\s\x00-\x1f\x7f]", value):
        return False
    try:
        parts = urlsplit(value)
        host = urlsplit(origin).hostname
        return (
            parts.scheme == "https" and host is not None and parts.hostname == host
            and parts.path.lower().endswith(".vtt") and not parts.username and not parts.password
            and not parts.query and not parts.fragment and "?" not in value and "#" not in value
        )
    except ValueError:
        return False


def caption_tracks(payload: dict, origin: str) -> list[CaptionTrack]:
    tracks: list[CaptionTrack] = []
    seen: set[str] = set()
    items = payload.get("tracks")
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or item.get("kind") != "captions":
            continue
        label = clean_text(item.get("label"))
        url = item.get("file")
        if label is None or label in seen or not _allowed_url(url, origin):
            continue
        seen.add(label)
        tracks.append(CaptionTrack(label=label, default=item.get("default") is True, url=url))
    return tracks


def choose_caption(tracks: list[CaptionTrack], label: str) -> CaptionTrack | None:
    return next((track for track in tracks if track.label == label), None)


def _media_line(label: str) -> str:
    return (f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="{GROUP_ID}",NAME="{label}",'
            f'DEFAULT=YES,AUTOSELECT=YES,URI="{SUBTITLE_PLAYLIST}"')


def subtitle_master(playlist: str, playlist_url: str, label: str) -> str:
    # Defensive: a label from caption_tracks is already clean, but this text is a tag.
    label = clean_text(label) or "Subtitles"
    lines = [line.strip() for line in playlist.splitlines()]
    if not any(line.upper().startswith("#EXT-X-STREAM-INF:") for line in lines):
        return "\n".join(["#EXTM3U", _media_line(label),
                          f'#EXT-X-STREAM-INF:BANDWIDTH=1,SUBTITLES="{GROUP_ID}"', playlist_url]) + "\n"
    out: list[str] = []
    inserted = False
    after_variant = False
    for line in lines:
        upper = line.upper()
        if upper.startswith("#EXT-X-MEDIA:") and "TYPE=SUBTITLES" in upper:
            continue
        if upper.startswith("#EXT-X-STREAM-INF:"):
            if not inserted:
                out.append(_media_line(label))
                inserted = True
            out.append(SUBTITLES_ATTRIBUTE.sub("", line) + f',SUBTITLES="{GROUP_ID}"')
            after_variant = True
            continue
        if after_variant and line and not line.startswith("#"):
            out.append(urljoin(playlist_url, line))
            after_variant = False
            continue
        if line.startswith("#"):
            line = URI_ATTRIBUTE.sub(lambda m: f'URI="{urljoin(playlist_url, m.group(1))}"', line)
        if line or out:
            out.append(line)
    while out and not out[-1]:
        out.pop()
    return "\n".join(out) + "\n"


def subtitle_playlist(vtt_url: str, duration: float) -> str:
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Subtitle playlists need a finite positive duration")
    return "\n".join([
        "#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-PLAYLIST-TYPE:VOD",
        f"#EXT-X-TARGETDURATION:{math.ceil(duration)}", f"#EXTINF:{duration:.3f},", vtt_url, "#EXT-X-ENDLIST",
    ]) + "\n"
