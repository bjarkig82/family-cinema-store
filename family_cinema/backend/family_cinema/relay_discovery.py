"""Find the LAN origin receivers use to reach the Cast media relay, without app options."""
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
import logging
from typing import Literal

import httpx
from pydantic import SecretStr

from .ha import HAAdapter, HAError
from .remote_media import plex_relay_origin


RELAY_PORT_KEY = "8100/tcp"
PORT_DISABLED = "relay_port_disabled"
UNAVAILABLE = "relay_unavailable"
RelayProblem = Literal["relay_port_disabled", "relay_unavailable"]
# Host-local networks a receiver can never reach: loopback, the Supervisor network and the Docker bridge.
UNREACHABLE = tuple(map(IPv4Network, ("127.0.0.0/8", "172.30.32.0/23", "172.17.0.0/16")))
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class RelayProbe:
    origin: str | None
    problem: RelayProblem | None


async def _published_port(token: str, transport: httpx.AsyncBaseTransport | None) -> int | None | RelayProblem:
    """The host port Supervisor publishes for the relay, or None if the mapping is turned off."""
    try:
        async with httpx.AsyncClient(transport=transport, timeout=2, trust_env=False,
                                     follow_redirects=False) as client:
            response = await client.get("http://supervisor/addons/self/info",
                                        headers={"Authorization": f"Bearer {token}"})
            response.raise_for_status()
            payload = response.json()
        if payload["result"] != "ok":
            return UNAVAILABLE
        port = payload["data"]["network"][RELAY_PORT_KEY]
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return UNAVAILABLE
    if port is None:
        return None
    return port if type(port) is int and 0 < port < 65536 else UNAVAILABLE


async def detect_relay_origin(ha: HAAdapter, token: SecretStr | str | None,
                              transport: httpx.AsyncBaseTransport | None = None) -> RelayProbe:
    token = token.get_secret_value() if isinstance(token, SecretStr) else token
    if not token:
        return RelayProbe(None, UNAVAILABLE)
    port = await _published_port(token, transport)
    if port is None:
        LOGGER.warning("Cast media relay port is not published")
        return RelayProbe(None, PORT_DISABLED)
    if port == UNAVAILABLE:
        LOGGER.warning("Could not read the Cast media relay port from Supervisor")
        return RelayProbe(None, UNAVAILABLE)
    try:
        addresses = await ha.network_ipv4()
    except HAError:
        LOGGER.warning("Could not read Home Assistant network adapters for the Cast media relay")
        return RelayProbe(None, UNAVAILABLE)
    for address in addresses:
        if any(IPv4Address(address) in network for network in UNREACHABLE):
            continue
        if origin := plex_relay_origin(f"http://{address}:{port}"):
            return RelayProbe(origin, None)
    LOGGER.warning("No local network address found for the Cast media relay")
    return RelayProbe(None, UNAVAILABLE)
