"""Dependency stalls must not hold a request indefinitely or repeat a TV command."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient

from family_cinema import ha, ha_transport
from family_cinema.ha import HACommandUncertain, HAError
from family_cinema.main import create_app
from test_ha_streaming import REGISTRY, TITLE, TV, StreamingFixture


@pytest.mark.parametrize("stall", ["registry", "states", "final_identity", "post"])
def test_stalled_launch_bounds_each_dependency_and_preserves_uncertainty(monkeypatch, stall):
    async def run():
        fixture = StreamingFixture()
        stalled = asyncio.Event()
        monkeypatch.setattr(ha_transport, "DISCOVERY_TIMEOUT", 2 if stall == "post" else 0.1)
        monkeypatch.setattr(ha, "REST_TIMEOUT", 0.1 if stall == "post" else 1)

        @asynccontextmanager
        async def ws(url):
            async with fixture.ws(url) as socket:
                if stall == "registry" or (stall == "final_identity" and fixture.connections == 2):
                    await stalled.wait()
                yield socket

        async def transport(request):
            response = fixture.http(request)
            if ((stall == "states" and request.url.path == "/core/api/states")
                    or (stall == "post" and request.method == "POST")):
                await stalled.wait()
            return response

        adapter = ha.HAAdapter("fixture-token", websocket_connect=ws, transport=httpx.MockTransport(transport))
        with pytest.raises(HAError) as error:
            await asyncio.wait_for(adapter.launch_streaming(TV, REGISTRY, TITLE), timeout=2)
        if stall == "post":
            assert type(error.value) is HACommandUncertain
            assert len(fixture.posts()) == 1
        else:
            assert type(error.value) is HAError
            assert "discovery timed out" in str(error.value)
            assert not fixture.posts()
    asyncio.run(run())


def test_stalled_websocket_subscription_auth_send_yields_connection_loss(monkeypatch):
    class Socket:
        async def recv(self):
            return '{"type":"auth_required"}'

        async def send(self, message):
            await asyncio.Event().wait()

    @asynccontextmanager
    async def ws(url):
        yield Socket()

    async def run():
        monkeypatch.setattr(ha, "WS_SEND_TIMEOUT", 0.05)
        adapter = ha.HAAdapter("fixture-token", websocket_connect=ws)
        changes = adapter.events()
        try:
            loss = await asyncio.wait_for(anext(changes), timeout=2)
            assert loss.entity_id is None
        finally:
            await changes.aclose()
    asyncio.run(run())


@pytest.mark.parametrize(("path", "method", "expected_status"), [
    ("/api/playback", "list_sessions", 200),
    ("/api/playback/" + "a" * 32, "get", 404),
])
def test_health_served_while_playback_storage_read_waits(settings, monkeypatch, path, method, expected_status):
    app = create_app(settings)
    entered, release = Event(), Event()
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as executor:
        service = app.state.playback_service
        original = getattr(service, method)

        def blocked(*args, **kwargs):
            entered.set()
            assert release.wait(5)
            return original(*args, **kwargs)

        monkeypatch.setattr(service, method, blocked)
        reading = executor.submit(client.get, path)
        try:
            assert entered.wait(2)
            health = executor.submit(client.get, "/api/health")
            assert health.result(timeout=2).status_code == 200 and not reading.done()
        finally:
            release.set()
        assert reading.result(timeout=2).status_code == expected_status
