"""Streaming launches revalidate the exact registered Android TV and the server-owned target."""
import asyncio

import httpx
import pytest

from family_cinema.ha import HACommandUncertain, HAError
from family_cinema.streaming import LaunchTarget
from test_ha import CAST, HAFixture, state

TV = "media_player.android_tv"
REGISTRY = "android-tv-registry"
TITLE = LaunchTarget("url", "https://www.netflix.com/title/81234567?source=30")
APP = LaunchTarget("app", "com.crunchyroll.crunchyroid")


class StreamingFixture(HAFixture):
    def __init__(self):
        super().__init__()
        self.rows.append({"entity_id": TV, "platform": "androidtv_remote", "id": REGISTRY, "disabled_by": None})
        self.states.append(state(TV, "on", device_class="tv", supported_features=512))
        self.changed_row = {}
        self.post_status = 200
        self.post_result = []

    def http(self, request):
        response = super().http(request)
        if request.url.path == "/core/api/states":
            # Simulate reassignment between the state snapshot and the final registry check.
            self.rows[-1].update(self.changed_row)
        if request.method == "POST":
            return httpx.Response(self.post_status, json=self.post_result)
        return response

    def posts(self):
        return [call for call in self.calls if call[0] == "POST"]


def test_discovery_separates_classic_cast_and_android_tv():
    async def run():
        fixture = StreamingFixture()
        ha = fixture.adapter()
        receivers = await ha.list_streaming_receivers()
        assert [(r.entity_id, r.platform, r.can_launch) for r in receivers] == [
            (TV, "androidtv_remote", True), (CAST, "cast", False)]
        assert [(r.entity_id, r.registry_id) for r in await ha.list_receivers()] == [(CAST, "cast-registry")]
        assert not fixture.posts()
    asyncio.run(run())


def test_local_cast_class_filter_is_preserved():
    async def run():
        fixture = StreamingFixture()
        ha = fixture.adapter()
        for device_class in (None, "tv", "receiver", "speaker"):
            fixture.states[0] = state(CAST, device_class=device_class)
            expected = [] if device_class == "speaker" else [CAST]
            assert [r.entity_id for r in await ha.list_receivers()] == expected
    asyncio.run(run())


@pytest.mark.parametrize("target", [TITLE, APP])
def test_dispatch_only_after_final_identity_and_offer_check(target):
    async def run():
        fixture = StreamingFixture()
        def confirm_offer():
            assert not fixture.posts()
            assert [c["type"] for c in fixture.commands].count("config/entity_registry/list") == 2

        result = await fixture.adapter().launch_streaming(TV, REGISTRY, target, before_send=confirm_offer)
        assert result is None
        assert fixture.posts() == [("POST", "/core/api/services/media_player/play_media", {
            "entity_id": TV, "media_content_type": target.media_type, "media_content_id": target.media_id})]
    asyncio.run(run())


@pytest.mark.parametrize(("status", "device_class", "features"), [
    ("off", "tv", 512), ("unavailable", "tv", 512), ("unknown", "tv", 512),
    ("playing", "tv", 512), ("on", "tv", 0), ("on", "tv", True), ("on", "speaker", 512),
    ("on", None, 512),
])
def test_android_capability_is_checked_again_before_service(status, device_class, features):
    async def run():
        fixture = StreamingFixture()
        ha = fixture.adapter()
        assert (await ha.list_streaming_receivers())[0].can_launch
        fixture.states[-1] = state(TV, status, device_class=device_class, supported_features=features)
        with pytest.raises(HAError):
            await ha.launch_streaming(TV, REGISTRY, TITLE)
        assert not fixture.posts()
    asyncio.run(run())


@pytest.mark.parametrize("change", [
    {"id": "replacement"}, {"platform": "cast"}, {"disabled_by": "user"}, {"entity_id": "media_player.renamed"},
])
def test_registry_mutation_between_reads_denies_command(change):
    async def run():
        fixture = StreamingFixture()
        fixture.changed_row = change
        with pytest.raises(HAError, match="identity changed"):
            await fixture.adapter().launch_streaming(TV, REGISTRY, TITLE)
        assert not fixture.posts()
    asyncio.run(run())


def test_unknown_identity_classic_cast_changed_offer_and_arbitrary_targets_never_dispatch():
    async def run():
        fixture = StreamingFixture()
        ha = fixture.adapter()
        for target in (LaunchTarget("url", "https://www.netflix.com.example/title/81234567?source=30"),
                       LaunchTarget("app", "arbitrary.app"), LaunchTarget("channel", "123"), "netflix://"):
            with pytest.raises(HAError, match="target"):
                await ha.launch_streaming(TV, REGISTRY, target)
        assert not fixture.commands and not fixture.calls
        for entity, registry in [(TV, "obsolete"), (CAST, "cast-registry"), ("media_player.unknown", REGISTRY)]:
            with pytest.raises(HAError):
                await ha.launch_streaming(entity, registry, TITLE)
        def expired_offer():
            raise ValueError("offer expired")
        with pytest.raises(ValueError, match="offer expired"):
            await ha.launch_streaming(TV, REGISTRY, TITLE, before_send=expired_offer)
        assert not fixture.posts()
    asyncio.run(run())


@pytest.mark.parametrize(("http_status", "response"), [(502, []), (200, {"error": "synthetic upstream detail"})])
def test_uncertain_ack_is_not_retried_or_reported_as_playback(http_status, response):
    async def run():
        fixture = StreamingFixture()
        fixture.post_status, fixture.post_result = http_status, response
        with pytest.raises(HACommandUncertain, match="outcome unknown"):
            await fixture.adapter().launch_streaming(TV, REGISTRY, TITLE)
        assert len(fixture.posts()) == 1
    asyncio.run(run())
