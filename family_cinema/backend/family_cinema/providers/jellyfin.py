"""Jellyfin server address rules and client."""
from collections.abc import Callable
from dataclasses import dataclass, field
import ipaddress
import re
import socket
from time import monotonic
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

from .budget import ProviderBudget
from .private_http import private_http

MAX_URL_LENGTH = 2048
ADDRESS_MESSAGE = "Enter the Jellyfin address, such as http://192.168.1.10:8096 or https://media.example.com."
LOCAL_ONLY_MESSAGE = "Use https:// for a Jellyfin server outside your local network."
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


# The supported-releases list could not be fetched when this was written, so this is the
# default from the plan. Check https://jellyfin.org/docs/general/administration/ before release.
MINIMUM_VERSION = (10, 10, 0)
# Informational only (sent in the Authorization header); keep in step with config.yaml.
APP_VERSION = "0.12.0"
DEVICE_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
QUICK_CONNECT_SECONDS = 600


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
        authorization = (f'MediaBrowser Client="Family Cinema", Device="Home Assistant", '
                         f'DeviceId="{device_id}", Version="{APP_VERSION}"')
        if token is not None:
            authorization += f', Token="{token.get_secret_value()}"'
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
