import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest

from family_cinema.ha import HAAdapter
from family_cinema.relay_discovery import (PORT_DISABLED, UNAVAILABLE, RelayProbe, detect_relay_origin)


def adapter(name, address, *, enabled=True, default=False):
    return {"name": name, "enabled": enabled, "default": default, "auto": True, "index": 1,
            "ipv4": [{"address": address, "network_prefix": 24}], "ipv6": []}


DEFAULT_ADAPTERS = [
    adapter("lo", "127.0.0.1"),
    adapter("hassio", "172.30.32.1"),
    adapter("docker0", "172.17.0.1"),
    adapter("wlan0", "10.0.0.7"),
    adapter("enp0s18", "192.168.1.20", default=True),
]


class Fixture:
    def __init__(self, *, network=None, adapters=DEFAULT_ADAPTERS, status=200, ws_error=False):
        self.network = {"8100/tcp": 8100} if network is None else network
        self.adapters = adapters
        self.status = status
        self.ws_error = ws_error
        self.requests = []

    def supervisor(self, request):
        self.requests.append(request)
        assert str(request.url) == "http://supervisor/addons/self/info"
        assert request.headers["Authorization"] == "Bearer supervisor-secret"
        return httpx.Response(self.status, json={"result": "ok", "data": {"network": self.network}})

    @asynccontextmanager
    async def ws(self, url):
        fixture = self

        class Socket:
            queue = [{"type": "auth_required"}]

            async def send(self, message):
                command = json.loads(message)
                if command["type"] == "auth":
                    self.queue.append({"type": "auth_ok"})
                    return
                assert command["type"] == "network"
                if fixture.ws_error:
                    self.queue.append({"id": command["id"], "type": "result", "success": False,
                                       "error": {"code": "unauthorized"}})
                    return
                self.queue.append({"id": command["id"], "type": "result", "success": True,
                                   "result": {"adapters": fixture.adapters, "configured_adapters": []}})

            async def recv(self):
                return json.dumps(self.queue.pop(0))

        yield Socket()

    def detect(self, token="supervisor-secret"):
        ha = HAAdapter("fixture-token", websocket_connect=self.ws)
        return asyncio.run(detect_relay_origin(ha, token, httpx.MockTransport(self.supervisor)))


def test_default_enabled_adapter_and_published_port_form_the_origin():
    assert Fixture().detect() == RelayProbe("http://192.168.1.20:8100", None)


def test_another_published_host_port_is_used():
    assert Fixture(network={"8100/tcp": 18100}).detect() == RelayProbe("http://192.168.1.20:18100", None)


def test_supervisor_docker_and_loopback_addresses_are_skipped():
    adapters = [adapter("hassio", "172.30.32.1", default=True), adapter("docker0", "172.17.0.1"),
                adapter("lo", "127.0.0.1"), adapter("eth1", "10.0.0.7"), adapter("eth2", "192.168.5.5", enabled=False)]
    assert Fixture(adapters=adapters).detect() == RelayProbe("http://10.0.0.7:8100", None)


def test_public_addresses_are_not_advertised():
    assert Fixture(adapters=[adapter("eth0", "203.0.113.4", default=True)]).detect() == RelayProbe(None, UNAVAILABLE)


def test_unpublished_port_reports_it_without_asking_home_assistant():
    fixture = Fixture(network={"8100/tcp": None}, ws_error=True)
    assert fixture.detect() == RelayProbe(None, PORT_DISABLED)


@pytest.mark.parametrize("fixture", [
    Fixture(status=403),
    Fixture(network={"8100/tcp": "8100"}),
    Fixture(network={"8100/tcp": 0}),
    Fixture(ws_error=True),
    Fixture(adapters="broken"),
])
def test_failures_report_the_relay_unavailable(fixture):
    assert fixture.detect() == RelayProbe(None, UNAVAILABLE)


def test_without_a_supervisor_token_nothing_is_requested():
    fixture = Fixture()
    assert fixture.detect(token=None) == RelayProbe(None, UNAVAILABLE)
    assert fixture.requests == []
