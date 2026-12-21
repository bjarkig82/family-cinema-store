"""Jellyfin server address rules and client."""
from collections.abc import Callable
import ipaddress
import socket
from urllib.parse import urlsplit

MAX_URL_LENGTH = 2048
ADDRESS_MESSAGE = "Enter the Jellyfin address, such as http://192.168.1.10:8096 or https://media.example.com."
LOCAL_ONLY_MESSAGE = "Use https:// for a Jellyfin server outside your local network."
NOT_FOUND_MESSAGE = "Family Cinema couldn't find that Jellyfin server."


class JellyfinAddressError(ValueError):
    """The address can't be used; the message is shown to the user."""


def _normalize(raw: str) -> str:
    if not isinstance(raw, str):
        raise JellyfinAddressError(ADDRESS_MESSAGE)
    value = raw.strip()
    if not value or len(value) > MAX_URL_LENGTH:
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
    return value.rstrip("/")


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
