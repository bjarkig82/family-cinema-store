"""Plex-hosted authorization and read-only lookups of library items."""
from collections.abc import Iterator
from dataclasses import dataclass, field
from time import monotonic
import re
from typing import Literal
from urllib.parse import quote, urlencode

import httpx
from pydantic import BaseModel, SecretStr

from ..models import EpisodeRef, TitleDetail
from .budget import ProviderBudget
from .private_http import private_http

WEB = "https://app.plex.tv"
CLOUD = "https://plex.tv/api/v2"
RESOURCES = "https://clients.plex.tv/api/v2/resources"
PAGE_SIZE = 50
LIBRARY_PAGE_SIZE = 200
LIBRARY_PAGE_SECONDS = 10
MAX_STORED_ID = 2**31 - 1
IDENTIFIER = re.compile(r"[a-zA-Z0-9_-]{1,128}")
ACCESS_VALUE = re.compile(r"[a-zA-Z0-9_-]{1,256}")
RATING_KEY = re.compile(r"[1-9][0-9]{0,19}")
PART_KEY = re.compile(r"/library/parts/[1-9][0-9]*/[0-9]+/[A-Za-z0-9_.-]+")
EXTERNAL_GUID = re.compile(
    r"(imdb|tmdb|tvdb|com\.plexapp\.agents\.(?:imdb|themoviedb|thetvdb))://(tt[0-9]+|[0-9]+)(?:\?.*)?"
)
LEGACY_AGENTS = {
    "com.plexapp.agents.imdb": "imdb",
    "com.plexapp.agents.themoviedb": "tmdb",
    "com.plexapp.agents.thetvdb": "tvdb",
}


class PlexUnavailable(Exception):
    """Plex could not answer this request."""


class PlexUnauthorized(PlexUnavailable):
    """Plex rejected the account token."""


class PlexAuthorizationExpired(PlexUnavailable):
    """Plex no longer recognizes this PIN."""


class PlexCastUnsupported(PlexUnavailable):
    """The matched item has no compatible direct-play media."""


@dataclass(frozen=True)
class PlexStream:
    url: str = field(repr=False)
    client_id: str = field(repr=False)
    token: SecretStr = field(repr=False)
    mime: str

    def headers(self):
        return {"X-Plex-Client-Identifier": self.client_id, "X-Plex-Product": "Family Cinema",
                "X-Plex-Token": self.token.get_secret_value()}

    def params(self) -> dict:
        return {"download": 0}


@dataclass(frozen=True)
class PlexPin:
    id: int
    code: str
    expires: float

    def url(self, client_id: str) -> str:
        return WEB + "/auth#?" + urlencode({
            "clientID": client_id, "code": self.code, "context[device][product]": "Family Cinema",
        })


@dataclass(frozen=True)
class PlexServer:
    id: str
    name: str
    token: SecretStr
    origins: tuple[str, ...]


@dataclass(frozen=True)
class LibrarySection:
    key: str
    kind: Literal["movie", "tv"]
    changed_at: int | None


@dataclass(frozen=True)
class LibraryItem:
    rating_key: str
    kind: Literal["movie", "tv"]
    tmdb_id: int | None
    imdb_id: str | None
    tvdb_id: int | None


class PlexMatch(BaseModel):
    url: str
    server: str


def _matches(value, pattern: re.Pattern) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _rating_key(value) -> str | None:
    key = str(value)
    return key if RATING_KEY.fullmatch(key) else None


def _connection(connection: dict) -> tuple[int, str] | None:
    raw = connection.get("uri")
    if not isinstance(raw, str) or not 1 <= len(raw) <= 512 or any(c.isspace() for c in raw):
        return None
    try:
        url = httpx.URL(raw)
    except (httpx.InvalidURL, ValueError):
        return None
    # Send server tokens only to Plex certificate hosts advertised by Plex.
    # Cleartext endpoints and redirects cannot carry credentials.
    if (url.scheme != "https" or url.userinfo or url.path != "/" or url.query or url.fragment
            or not (url.host.endswith(".plex.direct") or url.host == "relay.plex.tv")):
        return None
    priority = 2 if connection.get("relay") is True else 0 if connection.get("local") is True else 1
    return priority, str(url).rstrip("/")


def _servers(payload: list) -> list[PlexServer]:
    servers = {}
    for row in payload:
        if not isinstance(row, dict) or "server" not in str(row.get("provides", "")).split(","):
            continue
        server_id, token = row.get("clientIdentifier"), row.get("accessToken")
        if not _matches(server_id, IDENTIFIER) or not _matches(token, ACCESS_VALUE):
            continue
        connections = row.get("connections", [])
        if not isinstance(connections, list):
            continue
        candidates = (_connection(connection) for connection in connections if isinstance(connection, dict))
        origins = tuple(dict.fromkeys(origin for _, origin in sorted(c for c in candidates if c)))
        name = row.get("name")
        servers[server_id] = PlexServer(
            server_id, name[:120] if isinstance(name, str) and name.strip() else "Plex", SecretStr(token), origins,
        )
    return list(servers.values())


def _container(payload: dict) -> dict:
    node = payload.get("MediaContainer") if isinstance(payload, dict) else None
    if not isinstance(node, dict):
        raise PlexUnavailable
    return node


def _entries(node: dict, field: str) -> list[dict]:
    rows = node.get(field, [])
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise PlexUnavailable
    return rows


def _same_title(item: dict, expected: dict[str, str]) -> bool:
    values = _entries(item, "Guid")
    matched = False
    for value in [item.get("guid"), *(entry.get("id") for entry in values)]:
        guid = EXTERNAL_GUID.fullmatch(value) if isinstance(value, str) else None
        if guid:
            provider = LEGACY_AGENTS.get(guid[1], guid[1])
            if provider in expected:
                if guid[2] != expected[provider]:
                    return False
                matched = True
    return matched


def item_ids(row: dict) -> dict[str, str]:
    """External IDs by provider; a provider with conflicting IDs is left out."""
    found: dict[str, set[str]] = {}
    for value in [row.get("guid"), *(entry.get("id") for entry in _entries(row, "Guid"))]:
        guid = EXTERNAL_GUID.fullmatch(value) if isinstance(value, str) else None
        if guid:
            found.setdefault(LEGACY_AGENTS.get(guid[1], guid[1]), set()).add(guid[2])
    return {provider: next(iter(ids)) for provider, ids in found.items() if len(ids) == 1}


def ids_match(stored: dict[str, str], expected: dict[str, str]) -> bool:
    shared = stored.keys() & expected.keys()
    return bool(shared) and all(stored[provider] == expected[provider] for provider in shared)


def _number(value: str | None) -> int | None:
    """A numeric ID, or None when it is missing or too large to store."""
    if value is None or not value.isdigit() or int(value) > MAX_STORED_ID:
        return None
    return int(value)


class PlexClient:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        self.http = httpx.Client(transport=transport, follow_redirects=False, trust_env=False)

    def close(self):
        self.http.close()

    def _json(self, method: str, url: str, client_id: str, budget: ProviderBudget, *,
              token: SecretStr | None = None, params: dict | None = None, headers: dict | None = None,
              phase_limit: float = 3):
        request_headers = {
            "Accept": "application/json",
            "X-Plex-Client-Identifier": client_id,
            "X-Plex-Product": "Family Cinema",
            **(headers or {}),
        }
        if token is not None:
            request_headers["X-Plex-Token"] = token.get_secret_value()
        try:
            with private_http(), self.http.stream(
                method, url, headers=request_headers, params=params, timeout=budget.timeout(phase_limit),
            ) as response:
                response.raise_for_status()
                return budget.read_json(response)
        except httpx.HTTPStatusError as error:
            if url == RESOURCES and error.response.status_code == 401:
                raise PlexUnauthorized from None
            if url.startswith(CLOUD + "/pins/") and error.response.status_code in (404, 410):
                raise PlexAuthorizationExpired from None
            raise PlexUnavailable from None
        except (httpx.HTTPError, ValueError):
            raise PlexUnavailable from None

    def start(self, client_id: str) -> PlexPin:
        payload = self._json("POST", CLOUD + "/pins", client_id, ProviderBudget(), params={"strong": "true"})
        if not isinstance(payload, dict):
            raise PlexUnavailable
        pin_id, code, seconds = payload.get("id"), payload.get("code"), payload.get("expiresIn")
        if (type(pin_id) is not int or pin_id < 1 or not _matches(code, ACCESS_VALUE)
                or type(seconds) is not int or seconds < 1):
            raise PlexUnavailable
        return PlexPin(pin_id, code, monotonic() + min(seconds, 1800))

    def token(self, client_id: str, pin: PlexPin) -> SecretStr | None:
        if pin.expires <= monotonic():
            raise PlexAuthorizationExpired
        payload = self._json("GET", f"{CLOUD}/pins/{pin.id}", client_id, ProviderBudget())
        if not isinstance(payload, dict) or payload.get("id") != pin.id or payload.get("code") != pin.code:
            raise PlexUnavailable
        token = payload.get("authToken")
        if token is None:
            return None
        if not _matches(token, ACCESS_VALUE):
            raise PlexUnavailable
        return SecretStr(token)

    def _items(self, url: str, client_id: str, server: PlexServer, budget: ProviderBudget, params=None,
               page_size: int = PAGE_SIZE, phase_limit: float = 3):
        offset = 0
        while True:
            node = _container(self._json("GET", url, client_id, budget, token=server.token, params=params, headers={
                "X-Plex-Container-Start": str(offset), "X-Plex-Container-Size": str(page_size),
            }, phase_limit=phase_limit))
            rows = _entries(node, "Metadata")
            if node.get("offset", offset) != offset:
                raise PlexUnavailable
            yield from rows
            offset += len(rows)
            total = node.get("totalSize")
            if not rows or (offset >= total if type(total) is int else len(rows) < page_size):
                return

    def _sections(self, server: PlexServer, client_id: str, budget: ProviderBudget):
        for origin in server.origins:
            try:
                sections = _container(self._json("GET", origin + "/library/sections", client_id, budget,
                                                 token=server.token))
                return origin, _entries(sections, "Directory")
            except PlexUnavailable:
                continue
        raise PlexUnavailable

    def _episode(self, origin: str, client_id: str, server: PlexServer, budget: ProviderBudget,
                 key: str, episode: EpisodeRef) -> str | None:
        for row in self._items(f"{origin}/library/metadata/{key}/allLeaves", client_id, server, budget):
            if (row.get("type") == "episode" and row.get("parentIndex") == episode.season
                    and row.get("index") == episode.episode and str(row.get("grandparentRatingKey", key)) == key):
                if episode_key := _rating_key(row.get("ratingKey")):
                    return episode_key
        return None

    def _server_matches(self, server: PlexServer, client_id: str, budget: ProviderBudget,
                        detail: TitleDetail, episode: EpisodeRef | None) -> tuple[set[str], bool]:
        origin, sections = self._sections(server, client_id, budget)
        kind = "movie" if detail.ref.kind == "movie" else "show"
        ids = {"tmdb": str(detail.ref.tmdb_id)}
        if detail.external_ids.imdb_id:
            ids["imdb"] = detail.external_ids.imdb_id
        if detail.external_ids.tvdb_id and kind == "show":
            ids["tvdb"] = str(detail.external_ids.tvdb_id)
        titles = list(dict.fromkeys(title for title in (detail.title, detail.original_title) if title))
        items = set()
        incomplete = False
        for section in sections:
            key = _rating_key(section.get("key"))
            if section.get("type") != kind or not key:
                continue
            try:
                for title in titles:
                    for row in self._items(f"{origin}/library/sections/{key}/all", client_id, server, budget,
                                           {"title": title, "includeGuids": 1}):
                        if row.get("type") == kind and _same_title(row, ids):
                            if item := _rating_key(row.get("ratingKey")):
                                items.add(item)
            except PlexUnavailable:
                incomplete = True
        if episode is None:
            return items, incomplete
        episodes = set()
        for show in sorted(items):
            try:
                if key := self._episode(origin, client_id, server, budget, show, episode):
                    episodes.add(key)
            except PlexUnavailable:
                incomplete = True
        return episodes, incomplete

    def _resources(self, client_id: str, token: SecretStr, budget: ProviderBudget) -> list[PlexServer]:
        payload = self._json("GET", RESOURCES, client_id, budget, token=token,
                             params={"includeHttps": 1, "includeRelay": 1, "includeIPv6": 1})
        if not isinstance(payload, list):
            raise PlexUnavailable
        return _servers(payload)

    def servers(self, client_id: str, token: SecretStr, budget: ProviderBudget) -> list[PlexServer]:
        return self._resources(client_id, token, budget)

    def library_sections(self, server: PlexServer, client_id: str,
                         budget: ProviderBudget) -> tuple[str, list[LibrarySection]]:
        origin, rows = self._sections(server, client_id, budget)
        sections = []
        for row in rows:
            key = _rating_key(row.get("key"))
            kind = {"movie": "movie", "show": "tv"}.get(row.get("type"))
            if key and kind:
                changed = row.get("contentChangedAt")
                sections.append(LibrarySection(key, kind, changed if type(changed) is int else None))
        return origin, sections

    def library_items(self, server: PlexServer, origin: str, section: LibrarySection, client_id: str,
                      budget: ProviderBudget) -> Iterator[LibraryItem]:
        plex_type = "movie" if section.kind == "movie" else "show"
        url = f"{origin}/library/sections/{section.key}/all"
        for row in self._items(url, client_id, server, budget, {"includeGuids": 1}, LIBRARY_PAGE_SIZE,
                               LIBRARY_PAGE_SECONDS):
            key = _rating_key(row.get("ratingKey"))
            if row.get("type") != plex_type or not key:
                continue
            ids = item_ids(row)
            if ids:
                yield LibraryItem(key, section.kind, _number(ids.get("tmdb")), ids.get("imdb"),
                                  _number(ids.get("tvdb")))

    def cast_stream(self, client_id: str, token: SecretStr, detail: TitleDetail, episode: EpisodeRef | None,
                    server_id: str, rating_key: str, native_player: bool) -> PlexStream:
        budget = ProviderBudget()
        server = next((server for server in self._resources(client_id, token, budget) if server.id == server_id), None)
        if server is None:
            raise PlexCastUnsupported
        keys, incomplete = self._server_matches(server, client_id, budget, detail, episode)
        if rating_key not in keys:
            raise PlexUnavailable if incomplete else PlexCastUnsupported
        origin, _ = self._sections(server, client_id, budget)
        items = _entries(_container(self._json("GET", f"{origin}/library/metadata/{rating_key}", client_id, budget,
                                              token=server.token)), "Metadata")
        if len(items) != 1 or _rating_key(items[0].get("ratingKey")) != rating_key:
            raise PlexCastUnsupported
        item = items[0]
        if episode is None:
            if item.get("type") != "movie":
                raise PlexCastUnsupported
        elif (item.get("type") != "episode" or item.get("parentIndex") != episode.season
              or item.get("index") != episode.episode):
            raise PlexCastUnsupported
        for variant in _entries(item, "Media"):
            mime = _cast_mime(variant, native_player)
            parts = _entries(variant, "Part")
            if mime and len(parts) == 1 and _matches(key := parts[0].get("key"), PART_KEY):
                return PlexStream(origin + key, client_id, server.token, mime)
        raise PlexCastUnsupported

    def lookup(self, client_id: str, token: SecretStr, detail: TitleDetail,
               episode: EpisodeRef | None, *, budget: ProviderBudget | None = None) -> tuple[list[PlexMatch], bool]:
        budget = budget or ProviderBudget()
        matches = []
        incomplete = False
        for server in self._resources(client_id, token, budget):
            try:
                keys, partial = self._server_matches(server, client_id, budget, detail, episode)
                for key in sorted(keys):
                    path = quote(f"/library/metadata/{key}", safe="")
                    matches.append(PlexMatch(
                        server=server.name, url=f"{WEB}/desktop/#!/server/{server.id}/details?key={path}",
                    ))
                incomplete |= partial
            except PlexUnavailable:
                incomplete = True
        return matches, incomplete


def _cast_mime(variant: dict, native_player: bool) -> str | None:
    container = variant.get("container")
    video, audio = variant.get("videoCodec"), variant.get("audioCodec")
    if container == "mp4" and (native_player or (video == "h264" and audio in (None, "aac", "mp3"))):
        return "video/mp4"
    if container == "webm" and (native_player or (video in ("vp8", "vp9") and audio in (None, "vorbis", "opus"))):
        return "video/webm"
    if native_player and container == "mkv":
        return "video/x-matroska"
    return None
