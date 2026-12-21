"""Jellyfin server address rules and client."""
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
import ipaddress
import re
import socket
from time import monotonic
from typing import Literal
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import httpx
from pydantic import SecretStr

from ..models import EpisodeRef, TitleDetail
from .budget import ProviderBudget
from .plex import ids_match
from .private_http import private_http

MAX_URL_LENGTH = 2048
ADDRESS_MESSAGE = ("Enter the full Jellyfin address, with http or https at the start, "
                   "such as the address you open Jellyfin at in a browser.")
LOCAL_ONLY_MESSAGE = "Use a secure https address for a Jellyfin server outside your local network."
NOT_FOUND_MESSAGE = "Family Cinema couldn't find that Jellyfin server."


class JellyfinAddressError(ValueError):
    """The address can't be used; the message is shown to the user."""


def _normalize(raw: str) -> str:
    if not isinstance(raw, str):
        raise JellyfinAddressError(ADDRESS_MESSAGE)
    value = raw
    if (not value or len(value) > MAX_URL_LENGTH
            or any(char.isspace() or not char.isprintable() for char in value)):
        raise JellyfinAddressError(ADDRESS_MESSAGE)
    try:
        parts = urlsplit(value)
        host, _ = parts.hostname, parts.port
    except ValueError:
        raise JellyfinAddressError(ADDRESS_MESSAGE) from None
    if (
        parts.scheme not in ("http", "https")
        or not host
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or "?" in value
        or "#" in value
    ):
        raise JellyfinAddressError(ADDRESS_MESSAGE)
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"


def normalize_server_url(raw: str) -> str:
    """The server address the backend will contact, in its canonical form."""
    return _normalize(raw)


def normalize_browser_url(raw: str) -> str:
    """An address for the user's browser to open; the backend never contacts it."""
    return _normalize(raw)


# Python counts these documentation ranges as private; they are not a home network.
DOCUMENTATION_RANGES = tuple(ipaddress.ip_network(net) for net in (
    "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32",
))


def _is_local(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if any(ip.version == net.version and ip in net for net in DOCUMENTATION_RANGES):
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def require_allowed(url: str, resolve: Callable = socket.getaddrinfo) -> None:
    """Plain http is allowed only for local addresses; https always passes."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise JellyfinAddressError(ADDRESS_MESSAGE)
    if parts.scheme == "https":
        return
    host = parts.hostname or ""
    try:
        ipaddress.ip_address(host)
        literal = True
    except ValueError:
        literal = False
    if literal:
        addresses = [host]
    else:
        try:
            found = resolve(host, parts.port or 80, type=socket.SOCK_STREAM)
        except OSError:
            raise JellyfinAddressError(NOT_FOUND_MESSAGE) from None
        addresses = [item[4][0] for item in found]
    if not addresses or not all(_is_local(address) for address in addresses):
        raise JellyfinAddressError(LOCAL_ONLY_MESSAGE)


def is_encrypted(url: str) -> bool:
    return urlsplit(url).scheme == "https"


# Could not be confirmed against Jellyfin's own supported-releases information (none is
# published as a list), so this is the plan's default: 10.10 is the oldest line known to work.
MINIMUM_VERSION = (10, 10, 0)
# Informational only (sent in the Authorization header); keep in step with config.yaml.
APP_VERSION = "0.13.0"
DEVICE_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
QUICK_CONNECT_SECONDS = 600
ITEM_ID = re.compile(r"[0-9a-f]{32}")  # Jellyfin's GUID form without dashes
STOP_SECONDS = 5  # the whole of a stop-encoding request
PAGE_SIZE = 500
SEARCH_LIMIT = 50
ITEM_FIELDS = "ProviderIds,ParentId"
ID_PROVIDERS = ("tmdb", "imdb", "tvdb")
ITEM_KINDS = {"Movie": "movie", "Series": "tv", "Episode": "episode"}
UNKNOWN_LIBRARY = "Jellyfin"
DIRECT_MIME = {"mp4": "video/mp4", "m4v": "video/mp4", "webm": "video/webm"}
NATIVE_MIME = {"mkv": "video/x-matroska"}
SECRET_PARAMS = {"apikey", "api_key"}
# Jellyfin assumes 8 Mbps when neither the request nor the profile sets a limit, and converts
# anything above it; a home network carries far more.
MAX_BITRATE = 200_000_000
# What the Cast receiver can play without conversion; mkv only for a native player.
CAST_PROFILE = {
    "Name": "Family Cinema Cast",
    "MaxStreamingBitrate": MAX_BITRATE,
    "MaxStaticBitrate": MAX_BITRATE,
    "DirectPlayProfiles": [
        {"Type": "Video", "Container": "mp4,m4v", "VideoCodec": "h264,hevc", "AudioCodec": "aac,mp3,ac3,eac3"},
        {"Type": "Video", "Container": "webm", "VideoCodec": "vp8,vp9,av1", "AudioCodec": "opus,vorbis"},
    ],
    "TranscodingProfiles": [
        {"Type": "Video", "Container": "ts", "Protocol": "hls", "VideoCodec": "h264", "AudioCodec": "aac",
         "Context": "Streaming"},
    ],
}
NATIVE_PROFILE = {"Type": "Video", "Container": "mkv"}


class JellyfinUnavailable(Exception):
    """The server could not be used."""


class JellyfinUnauthorized(JellyfinUnavailable):
    pass


class JellyfinTimeout(JellyfinUnavailable):
    pass


class JellyfinOutdated(JellyfinUnavailable):
    pass


class JellyfinQuickConnectDisabled(JellyfinUnavailable):
    pass


class JellyfinQuickConnectExpired(JellyfinUnavailable):
    pass


class JellyfinCastUnsupported(JellyfinUnavailable):
    pass


class JellyfinTranscodingDenied(JellyfinUnavailable):
    pass


class _NotFound(JellyfinUnavailable):
    """The item no longer exists or the user can no longer see it."""


@dataclass(frozen=True)
class ServerInfo:
    server_id: str
    name: str
    version: tuple[int, int, int]


@dataclass(frozen=True)
class SignedIn:
    user_id: str
    user_name: str
    token: SecretStr = field(repr=False)


@dataclass(frozen=True)
class UserPolicy:
    administrator: bool
    transcoding_allowed: bool


@dataclass(frozen=True)
class QuickConnect:
    secret: str = field(repr=False)
    code: str
    expires: float


JellyfinKind = Literal["movie", "tv", "episode"]


@dataclass(frozen=True)
class JellyfinItem:
    item_id: str
    kind: JellyfinKind
    name: str
    library: str
    ids: dict[str, str]
    season: int | None = None
    episode: int | None = None


def _authorization(device_id: str, token: SecretStr | None = None) -> str:
    if not DEVICE_ID.fullmatch(device_id):
        raise ValueError("Invalid device ID")
    header = (f'MediaBrowser Client="Family Cinema", Device="Home Assistant", '
              f'DeviceId="{device_id}", Version="{APP_VERSION}"')
    if token is not None:
        header += f', Token="{token.get_secret_value()}"'
    return header


@dataclass(frozen=True)
class JellyfinStream:
    """A direct-play file the Cast relay fetches with byte ranges."""
    url: str = field(repr=False)
    token: SecretStr = field(repr=False)
    device_id: str = field(repr=False)
    mime: str

    def headers(self) -> dict:
        return {"Authorization": _authorization(self.device_id, self.token)}

    def params(self) -> dict:
        return {}


@dataclass(frozen=True)
class JellyfinHls:
    """A converted stream: the absolute master playlist URL, without any API key."""
    url: str = field(repr=False)
    token: SecretStr = field(repr=False)
    device_id: str = field(repr=False)
    play_session_id: str

    def headers(self) -> dict:
        return {"Authorization": _authorization(self.device_id, self.token)}


def _text(value) -> str:
    if not isinstance(value, str) or not value:
        raise JellyfinUnavailable
    return value


class JellyfinClient:
    def __init__(self, transport: httpx.BaseTransport | None = None, resolve: Callable = socket.getaddrinfo):
        self.http = httpx.Client(transport=transport, follow_redirects=False, trust_env=False)
        self.resolve = resolve

    def close(self) -> None:
        self.http.close()

    def _json(self, method: str, url: str, path: str, device_id: str, budget: ProviderBudget, *,
              token: SecretStr | None = None, params: dict | None = None, body: dict | None = None,
              status_errors: dict[int, type[JellyfinUnavailable]] | None = None, phase_limit: float = 5):
        require_allowed(url, self.resolve)
        if not DEVICE_ID.fullmatch(device_id):
            raise ValueError("Invalid device ID")
        authorization = _authorization(device_id, token)
        try:
            with private_http(), self.http.stream(
                method, url + path, headers={"Accept": "application/json", "Authorization": authorization},
                params=params, json=body, timeout=budget.timeout(phase_limit),
            ) as response:
                response.raise_for_status()
                if response.status_code == 204:
                    return None
                return budget.read_json(response)
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if status in (status_errors or {}):
                raise status_errors[status] from None
            raise (JellyfinUnauthorized if status == 401 else JellyfinUnavailable) from None
        except httpx.TimeoutException:
            raise JellyfinTimeout from None
        except (httpx.HTTPError, ValueError):
            raise JellyfinUnavailable from None

    def server_info(self, url: str, budget: ProviderBudget) -> ServerInfo:
        payload = self._json("GET", url, "/System/Info/Public", "family-cinema", budget)
        if not isinstance(payload, dict):
            raise JellyfinUnavailable
        found = VERSION.match(_text(payload.get("Version")))
        if found is None:
            raise JellyfinUnavailable
        version = tuple(int(part) for part in found.groups())
        if version < MINIMUM_VERSION:
            raise JellyfinOutdated
        return ServerInfo(_text(payload.get("Id")), _text(payload.get("ServerName")), version)

    @staticmethod
    def _signed_in(payload) -> SignedIn:
        user = payload.get("User") if isinstance(payload, dict) else None
        if not isinstance(user, dict):
            raise JellyfinUnavailable
        return SignedIn(_text(user.get("Id")), _text(user.get("Name")), SecretStr(_text(payload.get("AccessToken"))))

    def sign_in(self, url: str, device_id: str, username: str, password: SecretStr,
                budget: ProviderBudget) -> SignedIn:
        payload = self._json("POST", url, "/Users/AuthenticateByName", device_id, budget,
                             body={"Username": username, "Pw": password.get_secret_value()})
        return self._signed_in(payload)

    def quick_connect_start(self, url: str, device_id: str, budget: ProviderBudget) -> QuickConnect:
        payload = self._json("POST", url, "/QuickConnect/Initiate", device_id, budget,
                             status_errors={401: JellyfinQuickConnectDisabled})
        if not isinstance(payload, dict):
            raise JellyfinUnavailable
        return QuickConnect(_text(payload.get("Secret")), _text(payload.get("Code")),
                            monotonic() + QUICK_CONNECT_SECONDS)

    def quick_connect_poll(self, url: str, device_id: str, pending: QuickConnect,
                           budget: ProviderBudget) -> SignedIn | None:
        if pending.expires <= monotonic():
            raise JellyfinQuickConnectExpired
        state = self._json("GET", url, "/QuickConnect/Connect", device_id, budget,
                           params={"secret": pending.secret}, status_errors={404: JellyfinQuickConnectExpired})
        if not isinstance(state, dict):
            raise JellyfinUnavailable
        if state.get("Authenticated") is not True:
            return None
        payload = self._json("POST", url, "/Users/AuthenticateWithQuickConnect", device_id, budget,
                             body={"Secret": pending.secret}, status_errors={404: JellyfinQuickConnectExpired})
        return self._signed_in(payload)

    def policy(self, url: str, device_id: str, token: SecretStr, user_id: str,
               budget: ProviderBudget) -> UserPolicy:
        payload = self._json("GET", url, f"/Users/{user_id}", device_id, budget, token=token)
        policy = payload.get("Policy") if isinstance(payload, dict) else None
        if not isinstance(policy, dict):
            raise JellyfinUnavailable
        administrator, transcoding = policy.get("IsAdministrator"), policy.get("EnableVideoPlaybackTranscoding")
        if not isinstance(administrator, bool) or not isinstance(transcoding, bool):
            raise JellyfinUnavailable
        return UserPolicy(administrator, transcoding)

    def sign_out(self, url: str, device_id: str, token: SecretStr, budget: ProviderBudget) -> None:
        try:
            self._json("POST", url, "/Sessions/Logout", device_id, budget, token=token)
        except Exception:
            pass

    def cast_stream(self, url: str, device_id: str, token: SecretStr, user_id: str, item_id: str,
                    native_player: bool, budget: ProviderBudget) -> JellyfinStream | JellyfinHls:
        """Direct play when a version allows it, otherwise a converted (HLS) stream."""
        if not ITEM_ID.fullmatch(item_id):
            raise JellyfinUnavailable
        profile = {**CAST_PROFILE, "DirectPlayProfiles": [
            *CAST_PROFILE["DirectPlayProfiles"], *([NATIVE_PROFILE] if native_player else [])]}
        # No subtitle track is requested: Jellyfin would otherwise pick the default one and,
        # with no subtitle profiles, convert the file to burn it in.
        payload = self._json("POST", url, f"/Items/{item_id}/PlaybackInfo", device_id, budget, token=token, body={
            "UserId": user_id, "EnableDirectPlay": True, "EnableDirectStream": False,
            "EnableTranscoding": True, "MaxStreamingBitrate": MAX_BITRATE, "SubtitleStreamIndex": -1,
            "DeviceProfile": profile,
        })
        if not isinstance(payload, dict):
            raise JellyfinUnavailable
        sources = payload.get("MediaSources")
        if not isinstance(sources, list):
            sources = []
        sources = [source for source in sources if isinstance(source, dict)]
        for source in sources:
            mime, source_id = _direct_mime(source, native_player), source.get("Id")
            if source.get("SupportsDirectPlay") is True and mime and isinstance(source_id, str) and source_id:
                return JellyfinStream(
                    f"{url}/Videos/{item_id}/stream?static=true&mediaSourceId={quote(source_id, safe='')}",
                    token, device_id, mime)
        for source in sources:
            converted = source.get("TranscodingUrl")
            if isinstance(converted, str) and converted:
                session = payload.get("PlaySessionId")
                if not isinstance(session, str) or not session:
                    raise JellyfinUnavailable
                return JellyfinHls(_same_server_url(url, converted), token, device_id, session)
        if payload.get("ErrorCode") == "NotAllowed":
            raise JellyfinTranscodingDenied
        raise JellyfinCastUnsupported

    def stop_encoding(self, url: str, device_id: str, token: SecretStr, play_session_id: str) -> None:
        """Ask Jellyfin to stop converting; never raises."""
        try:
            budget = ProviderBudget()
            budget.deadline = monotonic() + STOP_SECONDS
            self._json("DELETE", url, "/Videos/ActiveEncodings", device_id, budget, token=token,
                       params={"deviceId": device_id, "playSessionId": play_session_id}, phase_limit=STOP_SECONDS)
        except Exception:
            pass

    def _libraries(self, url: str, device_id: str, token: SecretStr, user_id: str,
                   budget: ProviderBudget) -> dict[str, str]:
        """Top-level library names by ID, from one request."""
        payload = self._json("GET", url, "/UserViews", device_id, budget, token=token,
                             params={"userId": user_id})
        return {row["Id"]: row["Name"] for row in _rows(payload)
                if isinstance(row.get("Id"), str) and isinstance(row.get("Name"), str)}

    def library_items(self, url: str, device_id: str, token: SecretStr, user_id: str,
                      budget: ProviderBudget) -> Iterator[JellyfinItem]:
        """Movies and series, listed library by library so each carries its library's name."""
        seen: set[str] = set()
        for view_id, library in self._libraries(url, device_id, token, user_id, budget).items():
            start = 0
            while True:
                payload = self._json("GET", url, "/Items", device_id, budget, token=token, params={
                    "userId": user_id, "ParentId": view_id, "Recursive": "true",
                    "IncludeItemTypes": "Movie,Series", "Fields": ITEM_FIELDS,
                    "StartIndex": start, "Limit": PAGE_SIZE,
                })
                rows = _rows(payload)
                for row in rows:
                    item = _item(row, ("Movie", "Series"), library)
                    if item and item.item_id not in seen:
                        seen.add(item.item_id)
                        yield item
                start += len(rows)
                total = payload.get("TotalRecordCount")
                if not rows or not isinstance(total, int) or isinstance(total, bool) or start >= total:
                    break

    def _search(self, url: str, device_id: str, token: SecretStr, user_id: str, budget: ProviderBudget,
                title: str, item_type: str) -> list[dict]:
        payload = self._json("GET", url, "/Items", device_id, budget, token=token, params={
            "userId": user_id, "Recursive": "true", "IncludeItemTypes": item_type,
            "searchTerm": title, "Fields": ITEM_FIELDS, "Limit": SEARCH_LIMIT,
        })
        return _rows(payload)

    def _confirm(self, url: str, device_id: str, token: SecretStr, user_id: str, budget: ProviderBudget,
                 item_id: str) -> dict | None:
        """The item as the server has it now, or None when it is gone."""
        try:
            payload = self._json("GET", url, f"/Items/{item_id}", device_id, budget, token=token,
                                 params={"userId": user_id, "Fields": ITEM_FIELDS}, status_errors={404: _NotFound})
        except _NotFound:
            return None
        return payload if isinstance(payload, dict) and payload.get("Id") == item_id else None

    def _library_of(self, url: str, device_id: str, token: SecretStr, user_id: str, budget: ProviderBudget,
                    item_id: str, parent, libraries: dict[str, str]) -> str:
        """The name of the library holding the item, from its parent or else its ancestors."""
        if isinstance(parent, str) and parent in libraries:
            return libraries[parent]
        if not libraries:
            return UNKNOWN_LIBRARY
        try:
            payload = self._json("GET", url, f"/Items/{item_id}/Ancestors", device_id, budget, token=token,
                                 params={"userId": user_id})
        except JellyfinUnauthorized:
            raise
        except JellyfinUnavailable:
            return UNKNOWN_LIBRARY
        for row in payload if isinstance(payload, list) else ():
            ancestor = row.get("Id") if isinstance(row, dict) else None
            if isinstance(ancestor, str) and ancestor in libraries:
                return libraries[ancestor]
        return UNKNOWN_LIBRARY

    def _episode(self, url: str, device_id: str, token: SecretStr, user_id: str, budget: ProviderBudget,
                 series: JellyfinItem, episode: EpisodeRef) -> list[JellyfinItem]:
        payload = self._json("GET", url, f"/Shows/{series.item_id}/Episodes", device_id, budget, token=token,
                             params={"userId": user_id, "season": episode.season, "isMissing": "false"})
        found = []
        for row in _rows(payload):
            # A "missing" episode is one Jellyfin knows of but has no file for.
            if (row.get("Type") == "Episode" and row.get("LocationType") != "Virtual"
                    and _is_int(row.get("IndexNumber"), episode.episode)
                    and (row.get("ParentIndexNumber") is None or _is_int(row["ParentIndexNumber"], episode.season))
                    and isinstance(row.get("Id"), str) and ITEM_ID.fullmatch(row["Id"])):
                name = row.get("Name")
                found.append(JellyfinItem(row["Id"], "episode", name if isinstance(name, str) else "",
                                          series.library, series.ids, episode.season, episode.episode))
        return found

    def lookup(self, url: str, device_id: str, token: SecretStr, user_id: str, detail: TitleDetail,
               episode: EpisodeRef | None, candidates: Iterable[str],
               budget: ProviderBudget) -> tuple[list[JellyfinItem], bool]:
        """Items for the title (or its episode) and whether the search was incomplete.

        A revoked token raises JellyfinUnauthorized; every other failure marks the result incomplete.
        """
        incomplete = False
        try:
            libraries = self._libraries(url, device_id, token, user_id, budget)
        except JellyfinUnauthorized:
            raise
        except JellyfinUnavailable:
            libraries, incomplete = {}, True
        series = detail.ref.kind == "tv"
        item_type = "Series" if series else "Movie"
        expected = {"tmdb": str(detail.ref.tmdb_id)}
        if detail.external_ids.imdb_id:
            expected["imdb"] = detail.external_ids.imdb_id
        if detail.external_ids.tvdb_id and series:
            expected["tvdb"] = str(detail.external_ids.tvdb_id)
        # Search hits carry their IDs, so only saved copies the search missed need fetching.
        rows: dict[str, dict] = {}
        for title in dict.fromkeys(title for title in (detail.title, detail.original_title) if title):
            try:
                for row in self._search(url, device_id, token, user_id, budget, title, item_type):
                    if isinstance(row.get("Id"), str):
                        rows.setdefault(row["Id"], row)
            except JellyfinUnauthorized:
                raise
            except JellyfinUnavailable:
                incomplete = True
        for item_id in dict.fromkeys(candidates):
            if not isinstance(item_id, str) or not ITEM_ID.fullmatch(item_id) or item_id in rows:
                continue
            try:
                row = self._confirm(url, device_id, token, user_id, budget, item_id)
            except JellyfinUnauthorized:
                raise
            except JellyfinUnavailable:
                incomplete = True
                continue
            if row is not None:
                rows[item_id] = row
        matches = []
        for row in rows.values():
            item = _item(row, (item_type,))
            if item and ids_match(item.ids, expected):
                library = self._library_of(url, device_id, token, user_id, budget, item.item_id,
                                           row.get("ParentId"), libraries)
                matches.append(replace(item, library=library))
        matches.sort(key=lambda item: item.item_id)
        if episode is None or not series:
            return matches, incomplete
        episodes = []
        for show in matches:
            try:
                episodes += self._episode(url, device_id, token, user_id, budget, show, episode)
            except JellyfinUnauthorized:
                raise
            except JellyfinUnavailable:
                incomplete = True
        return sorted(episodes, key=lambda item: item.item_id), incomplete


def _direct_mime(source: dict, native_player: bool) -> str | None:
    container = source.get("Container")
    for name in (container.lower().split(",") if isinstance(container, str) else ()):
        name = name.strip()
        if name in DIRECT_MIME:
            return DIRECT_MIME[name]
        if native_player and name in NATIVE_MIME:
            return NATIVE_MIME[name]
    return None


def _same_server_url(server: str, relative: str) -> str:
    """The conversion URL as an absolute address on the same server, without API keys."""
    if relative.startswith("/") and not relative.startswith("//"):
        joined = server + relative
    elif urlsplit(relative).scheme:
        joined = relative
    else:
        raise JellyfinUnavailable
    if not same_server(server, joined):
        raise JellyfinUnavailable
    return without_secret_params(joined)


def same_server(server: str, url: str) -> bool:
    """Whether the URL has the server's scheme, host and port, and no user info."""
    try:
        base, parts = urlsplit(server), urlsplit(url)
        return ((parts.scheme, parts.hostname, parts.port) == (base.scheme, base.hostname, base.port)
                and parts.username is None and parts.password is None)
    except ValueError:
        return False


def without_secret_params(url: str) -> str:
    """The URL without ApiKey or api_key query parameters (any letter case) or fragment."""
    parts = urlsplit(url)
    query = [(name, value) for name, value in parse_qsl(parts.query, keep_blank_values=True)
             if name.lower() not in SECRET_PARAMS]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def _is_int(value, expected: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value == expected


def _rows(payload) -> list[dict]:
    rows = payload.get("Items") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise JellyfinUnavailable
    return rows


def _provider_ids(row: dict) -> dict[str, str]:
    """tmdb, imdb and tvdb IDs, lower-cased; a provider listed with conflicting values is left out."""
    raw = row.get("ProviderIds")
    found: dict[str, set[str]] = {}
    for name, value in (raw.items() if isinstance(raw, dict) else ()):
        if isinstance(name, str) and name.lower() in ID_PROVIDERS and isinstance(value, str) and value:
            found.setdefault(name.lower(), set()).add(value)
    return {name: next(iter(values)) for name, values in found.items() if len(values) == 1}


def _item(row: dict, types: tuple[str, ...], library: str = UNKNOWN_LIBRARY) -> JellyfinItem | None:
    item_id, kind = row.get("Id"), row.get("Type")
    if kind not in types or not isinstance(item_id, str) or not ITEM_ID.fullmatch(item_id):
        return None
    name = row.get("Name")
    return JellyfinItem(item_id, ITEM_KINDS[kind], name if isinstance(name, str) else "", library,
                        _provider_ids(row))
