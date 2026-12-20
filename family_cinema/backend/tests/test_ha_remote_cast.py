import asyncio
from dataclasses import replace

import httpx
import pytest

from family_cinema.ha import HACommandUncertain, HAError
from family_cinema.remote_media import HLS, RelayPlaylistMedia, RemoteMedia
from test_ha import CAST, HAFixture, state

REGISTRY = "cast-registry"
MEDIA = RemoteMedia("https://media.xcdn.to/hls/master?vp=1&sig=secret", HLS, ("xcdn.to",))


class RemoteFixture(HAFixture):
    def __init__(self):
        super().__init__()
        self.changed_row = {}
        self.post_status = 200
        self.post_result = []

    def http(self, request):
        response = super().http(request)
        if request.url.path == "/core/api/states":
            self.rows[0].update(self.changed_row)
        if request.method == "POST":
            return httpx.Response(self.post_status, json=self.post_result)
        return response

    def posts(self):
        return [call for call in self.calls if call[0] == "POST"]


class ReplacingFixture(RemoteFixture):
    def __init__(self, status="paused"):
        super().__init__()
        self.states[0] = state(status=status, content="previous-media")
        self.stop_clears_playback = True

    def http(self, request):
        response = super().http(request)
        if request.url.path.endswith("/media_stop") and response.is_success and self.stop_clears_playback:
            self.states[0] = state()
        return response


@pytest.mark.parametrize("status", ["playing", "paused", "buffering"])
def test_explicit_stop_waits_for_ready_state(status):
    async def run():
        fixture = ReplacingFixture(status)
        result = await fixture.adapter().stop_for_remote_cast(CAST, REGISTRY)
        assert result.state == "idle" and result.media_id_clear
        assert fixture.posts() == [("POST", "/core/api/services/media_player/media_stop", {"entity_id": CAST})]
    asyncio.run(run())


def test_explicit_stop_leaves_idle_and_unsupported_receivers_alone():
    async def run():
        fixture = ReplacingFixture("idle")
        adapter = fixture.adapter()
        assert await adapter.stop_for_remote_cast(CAST, REGISTRY) is None
        fixture.states[0] = state(status="paused", supported_features=512)
        with pytest.raises(HAError, match="cannot stop"):
            await adapter.stop_for_remote_cast(CAST, REGISTRY)
        assert not fixture.posts()
    asyncio.run(run())


def test_explicit_stop_reports_paused_when_cast_app_acknowledges_without_stopping(monkeypatch):
    async def run():
        fixture = ReplacingFixture()
        fixture.stop_clears_playback = False
        monkeypatch.setattr("family_cinema.ha.CAST_STOP_TIMEOUT", 0.02)
        result = await fixture.adapter().stop_for_remote_cast(CAST, REGISTRY)
        assert result.state == "paused" and result.media_id == "previous-media"
        assert fixture.posts() == [("POST", "/core/api/services/media_player/media_stop", {"entity_id": CAST})]
    asyncio.run(run())


def test_active_takeover_still_refuses_unavailable_receiver():
    async def run():
        fixture = ReplacingFixture("unavailable")
        with pytest.raises(HAError):
            await fixture.adapter().play_remote_media(CAST, REGISTRY, MEDIA, allow_active=True)
        assert not fixture.posts()
    asyncio.run(run())


@pytest.mark.parametrize(("native_player", "cast_content_type"), [(False, HLS), (True, "video")])
def test_remote_cast_dispatches_once_after_identity_and_authorization_checks(native_player, cast_content_type):
    async def run():
        fixture = RemoteFixture()
        checked = False

        def authorize():
            nonlocal checked
            assert not fixture.posts()
            checked = True

        media = replace(MEDIA, native_player=native_player)
        await fixture.adapter().play_remote_media(CAST, REGISTRY, media, before_send=authorize)
        assert checked
        assert fixture.posts() == [("POST", "/core/api/services/media_player/play_media", {
            "entity_id": CAST,
            "media_content_id": MEDIA.url,
            "media_content_type": cast_content_type,
        })]
    asyncio.run(run())


@pytest.mark.parametrize(("native_player", "cast_content_type"), [(False, HLS), (True, "video")])
def test_remote_cast_dispatches_relay_playlist_as_video_in_native_mode(native_player, cast_content_type):
    async def run():
        fixture = RemoteFixture()
        media = RelayPlaylistMedia(f"http://192.168.1.20:8100/cast-hls/{'a' * 43}/master.m3u8", native_player)
        await fixture.adapter().play_remote_media(CAST, REGISTRY, media)
        assert fixture.posts() == [("POST", "/core/api/services/media_player/play_media", {
            "entity_id": CAST,
            "media_content_id": media.url,
            "media_content_type": cast_content_type,
        })]
    asyncio.run(run())


@pytest.mark.parametrize("status", ["playing", "paused", "buffering", "unavailable", "unknown", "standby"])
def test_remote_cast_refuses_busy_or_unknown_receiver(status):
    async def run():
        fixture = RemoteFixture()
        fixture.states[0] = state(status=status)
        with pytest.raises(HAError):
            await fixture.adapter().play_remote_media(CAST, REGISTRY, MEDIA)
        assert not fixture.posts()
    asyncio.run(run())


def test_remote_cast_rechecks_busy_state_after_authorization():
    async def run():
        fixture = RemoteFixture()

        def another_app_started_playback():
            fixture.states[0] = state(status="playing")

        with pytest.raises(HAError, match="already in use"):
            await fixture.adapter().play_remote_media(
                CAST, REGISTRY, MEDIA, before_send=another_app_started_playback)
        assert not fixture.posts()
    asyncio.run(run())


def test_remote_cast_rechecks_registry_immediately_before_dispatch():
    async def run():
        fixture = RemoteFixture()
        fixture.changed_row = {"id": "replacement"}
        with pytest.raises(HAError, match="identity changed"):
            await fixture.adapter().play_remote_media(CAST, REGISTRY, MEDIA)
        assert not fixture.posts()
    asyncio.run(run())


def test_remote_cast_rejects_wrong_identity_platform_and_invalid_media_without_ha_traffic():
    async def run():
        fixture = RemoteFixture()
        ha = fixture.adapter()
        for entity, registry in [(CAST, "old"), ("media_player.other", "other-registry"),
                                 ("media_player.unknown", REGISTRY)]:
            with pytest.raises(HAError):
                await ha.play_remote_media(entity, registry, MEDIA)
        with pytest.raises(HAError):
            await ha.play_remote_media(CAST, REGISTRY, object())
        assert not fixture.posts()
    asyncio.run(run())


@pytest.mark.parametrize(("status", "response"), [(502, []), (200, {"detail": "private upstream"})])
def test_remote_uncertain_ack_is_not_retried(status, response):
    async def run():
        fixture = RemoteFixture()
        fixture.post_status, fixture.post_result = status, response
        with pytest.raises(HACommandUncertain, match="outcome unknown"):
            await fixture.adapter().play_remote_media(CAST, REGISTRY, MEDIA)
        assert len(fixture.posts()) == 1
    asyncio.run(run())
