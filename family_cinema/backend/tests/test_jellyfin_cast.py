"""Casting matched Jellyfin items through the Cast media relay, with a synthetic server and receiver."""
import time
from urllib.parse import urlsplit

import httpx
import pytest
from ingress_identity import VIEWER_ID, identity_headers, ingress_client

from family_cinema.ha import PlayerState
from family_cinema.main import create_app
from family_cinema.models import HouseholdProfile
from family_cinema.relay_discovery import UNAVAILABLE, RelayProbe
from jellyfin_app import HEADERS, SETTINGS, connect, store_titles
from jellyfin_fixture import (EPISODE_ID, MOVIE_ID, NEXT_EPISODE_ID, PLAY_SESSION_ID, SERIES_ID, STREAM_BYTES,
                              TOKEN, JellyfinFixture)
from test_ha import state
from test_ha_remote_cast import ReplacingFixture

RELAY = "http://192.168.1.20:8100"
CAST = "/api/jellyfin/cast"
ACCESS = "/api/jellyfin/cast-access"
NOW_PLAYING = "/api/jellyfin/now-playing"
STREAMING = {"X-Family-Cinema-Streaming": "1"}
VIEWER = identity_headers(VIEWER_ID, admin=False)
MOVIE = {"kind": "movie", "tmdb_id": 42}
PILOT = {"series": {"kind": "tv", "tmdb_id": 9}, "season": 1, "episode": 1}
RECEIVER = {"receiver_id": "media_player.screen", "registry_id": "cast-registry"}
FEATURES = 512 | 1 | 2 | 4 | 8 | 4096
SIGN_IN_AGAIN = "Jellyfin needs you to sign in again before casting."
STOP_ENCODING = ("DELETE", "/Videos/ActiveEncodings")


def detector(probe):
    async def detect(ha):
        return probe
    return detect


class Household:
    """A connected Jellyfin server, a Cast receiver and the relay at RELAY."""

    def __init__(self, settings, monkeypatch, relay=RELAY, **options):
        monkeypatch.setattr("family_cinema.remote_cast.OBSERVATION_INTERVAL", 0)
        self.fake = JellyfinFixture()
        self.ha = ReplacingFixture(status="idle")
        self.app = create_app(settings.model_copy(update={"ingress_only": True, "plex_cast_url": relay}),
                              ha_adapter=self.ha.adapter(), jellyfin_transport=httpx.MockTransport(self.fake),
                              plex_relay_port=None, relay_detect=detector(RelayProbe(None, UNAVAILABLE)), **options)

    def __enter__(self):
        self.client = ingress_client(self.app, headers=HEADERS).__enter__()
        store_titles(self.app)
        return self

    def __exit__(self, *exc):
        self.client.__exit__(*exc)

    def cast(self, ref=MOVIE, item_id=MOVIE_ID, headers=VIEWER, **options):
        return self.client.post(CAST, headers={**headers, **STREAMING},
                                json={"ref": ref, "item_id": item_id, **RECEIVER, **options})

    def media_url(self) -> str:
        return self.ha.posts()[-1][2]["media_content_id"]

    def relay(self, method, url, **kwargs) -> httpx.Response:
        async def read():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(self.app.state.plex_relay.app),
                                         base_url=RELAY) as relay:
                return await relay.request(method, urlsplit(url).path, **kwargs)
        return self.client.portal.call(read)

    def receiver(self, current):
        self.ha.states[0] = current
        self.client.portal.call(self.app.state.playback_service.observe,
                                PlayerState.from_ha(current, RECEIVER["registry_id"]))

    def playing(self, url, position=25):
        self.receiver(state(status="playing", content=url, media_position=position, media_duration=120,
                            supported_features=FEATURES, volume_level=0.4, is_volume_muted=False))

    def monitor(self):
        self.client.portal.call(self.app.state.plex_relay.monitor_step, self.app.state.playback_service)

    def stops(self) -> list:
        return [call for call in self.fake.calls if call[:2] == STOP_ENCODING]

    def wait_for_stops(self, count, seconds=5.0) -> list:
        deadline = time.monotonic() + seconds
        while len(self.stops()) < count and time.monotonic() < deadline:
            time.sleep(0.02)
        return self.stops()


def test_viewer_casts_movie_directly(settings, monkeypatch):
    with Household(settings, monkeypatch) as home:
        connect(home.client)
        response = home.cast()
        assert response.is_success, response.text
        command = home.ha.posts()[-1][2]
        url = command["media_content_id"]
        assert url.startswith(RELAY + "/plex-media/") and command["media_content_type"] == "video/mp4"
        assert url not in response.text
        assert home.relay("HEAD", url).headers["Content-Length"] == str(len(STREAM_BYTES))
        media = home.relay("GET", url, headers={"Range": "bytes=3-6"})
        assert media.status_code == 206 and media.content == STREAM_BYTES[3:7]
        cast, = home.client.get(NOW_PLAYING, headers=VIEWER).json()
        assert response.json() == {"status": "requested", "session_id": cast["id"]}
        assert cast["ref"] == MOVIE
        assert home.client.get(NOW_PLAYING).json() == []
        assert home.client.get("/api/plex/now-playing", headers=VIEWER).json() == []


def test_episode_cast_needs_exact_episode(settings, monkeypatch):
    with Household(settings, monkeypatch) as home:
        connect(home.client)
        assert home.cast({"kind": "tv", "tmdb_id": 9}, SERIES_ID).status_code == 422
        refused = home.cast(PILOT, NEXT_EPISODE_ID)
        assert refused.status_code == 409
        assert not home.ha.posts()
        response = home.cast(PILOT, EPISODE_ID)
        assert response.is_success, response.text
        assert response.json()["status"] == "requested"
        cast, = home.client.get(NOW_PLAYING, headers=VIEWER).json()
        assert cast["ref"] == PILOT


@pytest.mark.parametrize("item_id", [SERIES_ID, "A" * 32, "a" * 31, "../" + "a" * 29])
def test_item_for_another_title_is_refused(settings, monkeypatch, item_id):
    with Household(settings, monkeypatch) as home:
        connect(home.client)
        refused = home.cast(MOVIE, item_id)
        if item_id == SERIES_ID:
            assert refused.status_code == 409
            assert refused.json()["detail"] == "This Jellyfin item doesn't match the title. Choose it again."
        else:
            assert refused.status_code == 422
        assert not home.ha.posts()
        assert not [call for call in home.fake.calls if call[1].endswith("/PlaybackInfo")]


def test_converted_cast_serves_relay_hls(settings, monkeypatch):
    with Household(settings, monkeypatch) as home:
        connect(home.client)
        home.fake.direct_play = False
        response = home.cast()
        assert response.is_success, response.text
        url = home.media_url()
        assert url.startswith(RELAY + "/relay-hls/") and url.endswith("/main.m3u8")
        playlist = home.relay("GET", url)
        assert playlist.status_code == 200 and playlist.text.startswith("#EXTM3U")
        sent = repr(home.ha.calls)
        assert TOKEN not in sent and "192.168.1.10" not in sent
        assert TOKEN not in response.text


def test_transcoding_denied_message(settings, monkeypatch):
    with Household(settings, monkeypatch) as home:
        connect(home.client)
        home.fake.direct_play = False
        home.fake.transcoding_allowed = False
        refused = home.cast()
        assert refused.status_code == 409
        assert refused.json()["detail"] == (
            "This file needs converting, and the Jellyfin user isn't allowed transcoding. "
            "Turn it on in Jellyfin or use Open in Jellyfin.")
        assert not home.ha.posts()


def test_unsupported_stream_message(settings, monkeypatch):
    with Household(settings, monkeypatch) as home:
        connect(home.client)
        home.fake.direct_play = False
        home.fake.conversion_offered = False
        refused = home.cast()
        assert refused.status_code == 409
        assert refused.json()["detail"] == "Jellyfin has no stream this TV can play. Use Open in Jellyfin."
        assert not home.ha.posts()


def test_revoked_token_expires_account_and_leases(settings, monkeypatch):
    with Household(settings, monkeypatch) as home:
        connect(home.client)
        assert home.cast().is_success
        earlier = home.media_url()
        assert home.relay("HEAD", earlier).status_code == 200
        home.fake.revoked = True
        refused = home.cast()
        assert refused.status_code == 409 and refused.json()["detail"] == SIGN_IN_AGAIN
        assert home.client.get(SETTINGS).json()["status"] == "reauthorization_required"
        assert home.relay("HEAD", earlier).status_code == 404
        assert home.relay("GET", earlier).status_code == 404
        assert home.client.get(ACCESS).json() == {"can_cast": False, "reason": "jellyfin_connection_required"}
        again = home.cast()
        assert again.status_code == 409 and again.json()["detail"] == SIGN_IN_AGAIN


@pytest.mark.parametrize("end", ["stop", "idle", "disconnect", "revoked", "expired"])
def test_conversion_stopped_once_when_cast_ends(settings, monkeypatch, end):
    with Household(settings, monkeypatch) as home:
        connect(home.client)
        home.fake.direct_play = False
        response = home.cast()
        assert response.is_success, response.text
        url = home.media_url()
        assert home.relay("GET", url).status_code == 200
        home.playing(url)
        cast, = home.client.get(NOW_PLAYING, headers=VIEWER).json()
        assert cast["status"] == "playing"
        assert home.stops() == []
        if end == "stop":
            control = home.client.post(f"{NOW_PLAYING}/{cast['id']}/control", headers={**VIEWER, **STREAMING},
                                       json={"action": "stop"})
            assert control.status_code == 204, control.text
            home.monitor()
        elif end == "idle":
            home.receiver(state(status="idle", content="other-media"))
            home.monitor()
        elif end == "disconnect":
            assert home.client.delete(SETTINGS).is_success
        elif end == "revoked":
            home.fake.revoked = True
            assert home.client.post(SETTINGS + "/check").json()["result"] == "rejected"
        else:
            lease, = home.app.state.plex_relay.leases.values()
            lease.expires = 0
            home.monitor()
        assert home.app.state.plex_relay.leases == {}
        stop, = home.wait_for_stops(1)
        assert set(stop[2]) == {"deviceId", "playSessionId"} and stop[2]["playSessionId"] == PLAY_SESSION_ID
        assert home.relay("GET", url).status_code == 404
        if end == "disconnect":
            methods = [call[:2] for call in home.fake.calls]
            assert methods.index(STOP_ENCODING) < methods.index(("POST", "/Sessions/Logout"))
        # Every other way the cast could end afterwards changes nothing.
        home.receiver(state(status="idle", content="other-media"))
        home.monitor()
        home.client.portal.call(home.app.state.plex_relay.revoke_invalid)
        home.app.state.plex_relay.revoke_all()
        home.client.delete(SETTINGS)
        time.sleep(0.2)
        assert len(home.stops()) == 1


@pytest.mark.parametrize("failure", ["relay_full", "receiver_busy"])
def test_conversion_stopped_when_cast_cannot_start(settings, monkeypatch, failure):
    with Household(settings, monkeypatch) as home:
        connect(home.client)
        home.fake.direct_play = False
        if failure == "relay_full":
            monkeypatch.setattr("family_cinema.plex_relay.MAX_LEASES", 0)
        else:
            home.ha.states[0] = state(status="playing", content="previous-media")
        refused = home.cast()
        assert refused.status_code == 409
        assert len(home.wait_for_stops(1)) == 1
        assert home.app.state.plex_relay.leases == {}
        time.sleep(0.2)
        assert len(home.stops()) == 1


def test_age_limit_blocks_cast(settings, monkeypatch):
    with Household(settings, monkeypatch) as home:
        connect(home.client)
        with home.app.state.session_factory.begin() as session:
            session.add(HouseholdProfile(id=VIEWER_ID, name="Child", age_limit=1))
        calls = len(home.fake.calls)
        for ref, item_id in ((MOVIE, MOVIE_ID), (PILOT, EPISODE_ID)):
            refused = home.cast(ref, item_id)
            assert refused.status_code == 404
            assert refused.json()["detail"] == "Title unavailable for this account."
        assert len(home.fake.calls) == calls
        assert not home.ha.posts()
        assert home.cast(headers={}).is_success


def test_cast_access_reasons(settings, monkeypatch):
    without_relay = settings.model_copy(update={"data_dir": settings.data_dir / "without-relay"})
    with Household(without_relay, monkeypatch, relay=None) as home:
        assert home.client.get(ACCESS).json() == {"can_cast": False, "reason": UNAVAILABLE}
        assert home.client.get(ACCESS, headers=VIEWER).json() == {"can_cast": False}
        assert home.client.get(NOW_PLAYING, headers=VIEWER).json() == []
    with Household(settings, monkeypatch) as home:
        assert home.client.get(ACCESS).json() == {"can_cast": False, "reason": "jellyfin_connection_required"}
        assert home.client.get(ACCESS, headers=VIEWER).json() == {"can_cast": False}
        refused = home.cast()
        assert refused.status_code == 403 and refused.json()["detail"] == "Jellyfin casting is unavailable."
        connect(home.client)
        assert home.client.get(ACCESS).json() == {"can_cast": True}
        assert home.client.get(ACCESS, headers=VIEWER).json() == {"can_cast": True}
        assert home.client.delete(SETTINGS).is_success
        assert home.client.get(ACCESS).json() == {"can_cast": False, "reason": "jellyfin_connection_required"}


def test_progress_recorded_with_jellyfin_source(settings, monkeypatch):
    with Household(settings, monkeypatch) as home:
        connect(home.client)
        assert home.cast(PILOT, EPISODE_ID).is_success
        home.playing(home.media_url(), position=25)
        saved, = home.client.get("/api/progress/history", headers=VIEWER).json()["items"]
        assert (saved["ref"], saved["position"], saved["source"]) == (PILOT, 25, "jellyfin")
        assert home.client.get("/api/progress/history").json()["items"] == []
