import asyncio
from datetime import UTC, datetime, timedelta
import logging

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from family_cinema.api.connections import can_manage
from family_cinema.flixtor_account import FlixtorUpdate, save_flixtor_settings
from family_cinema.ha import PlayerState
from family_cinema.main import create_app
from family_cinema.models import CastSessionRecord, WatchProgressRecord
from ingress_identity import VIEWER_ID, identity_headers, ingress_client
from test_flixtor_lookup import EMAIL, PASSWORD, tmdb_detail
from test_flixtor_playback import MEDIA_URL, PlaybackFeed
from test_ha import state
from test_ha_remote_cast import ReplacingFixture

BODY = {
    "kind": "movie", "id": 42,
    "receiver_id": "media_player.screen", "registry_id": "cast-registry",
}
HEADERS = {"X-Family-Cinema-Streaming": "1"}


class RemoteHA:
    def __init__(self):
        self.media = None
        self.receiver = None
        self.before = None
        self.sent = False

    async def play_remote_media(self, receiver_id, registry_id, media, *, allow_active=False, before_send=None):
        self.receiver = (receiver_id, registry_id)
        if self.before is not None:
            self.before()
        if before_send is not None:
            await asyncio.to_thread(before_send)
        self.media = media
        self.sent = True
        return datetime.now(UTC)


def local_settings(settings):
    return settings.model_copy(update={
        "flixtor_email": SecretStr(EMAIL),
        "flixtor_password": SecretStr(PASSWORD),
    })


def fixture_app(settings, ha=None, *, configured=True, feed=None, **create_kwargs):
    feed = feed or PlaybackFeed()
    current = local_settings(settings) if configured else settings
    app = create_app(current, tmdb_transport=httpx.MockTransport(tmdb_detail),
                     flixtor_transport=httpx.MockTransport(feed), ha_adapter=ha or RemoteHA(), **create_kwargs)
    app.dependency_overrides[can_manage] = lambda: True
    return app, feed


def test_api_requests_server_resolved_media_without_exposing_signature(settings, caplog):
    ha = RemoteHA()
    app, feed = fixture_app(settings, ha)
    with caplog.at_level(logging.DEBUG), TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        response = client.post("/api/flixtor/cast", json=BODY, headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "requested"
        assert ha.media.url == MEDIA_URL and ha.receiver == (BODY["receiver_id"], BODY["registry_id"])
        assert client.get("/api/playback").json() == []
        with app.state.session_factory() as session:
            assert session.query(CastSessionRecord).count() == 0
        assert "synthetic-secret" not in response.text and "synthetic-secret" not in caplog.text
        assert feed.manifest_calls == ["/hls/master", "/hls/720"]


def test_regular_ingress_user_can_cast_and_control_their_own_movie(settings, monkeypatch):
    fixture = ReplacingFixture(status="idle")
    app, _ = fixture_app(settings.model_copy(update={"ingress_only": True}), fixture.adapter())
    app.dependency_overrides.clear()
    viewer = identity_headers(VIEWER_ID, admin=False)
    viewer_cast = {**viewer, **HEADERS}
    with ingress_client(app) as client:
        with app.state.session_factory.begin() as session:
            save_flixtor_settings(session, app.state.settings.data_dir, FlixtorUpdate(
                enabled=True, email=EMAIL, password=SecretStr(PASSWORD)), '"none"')
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        old = datetime.now(UTC) - timedelta(seconds=20)
        assert client.post("/api/flixtor/cast", json=BODY, headers=viewer).status_code == 403
        launched = client.post("/api/flixtor/cast", json=BODY, headers=viewer_cast)
        assert launched.is_success
        receiver = state(status="playing", content=MEDIA_URL, media_position=25, media_duration=120,
                         supported_features=512 | 1 | 2 | 4 | 8 | 4096, volume_level=0.4, is_volume_muted=False)
        fixture.states[0] = {**receiver, "last_updated": old.isoformat()}
        pending = client.get("/api/flixtor/now-playing", headers=viewer).json()[0]
        assert launched.json() == {"status": "requested", "session_id": pending["id"]}
        assert pending["status"] == "requested"
        assert pending["controls"] == []
        path = "/api/flixtor/now-playing/" + pending["id"] + "/control"
        assert client.post(path, json={"action": "pause"}, headers=viewer_cast).status_code == 409

        monkeypatch.setattr("family_cinema.remote_cast.OBSERVATION_INTERVAL", 0)
        fixture.states[0] = receiver
        response = client.get("/api/flixtor/now-playing", headers=viewer)
        current = response.json()[0]
        assert current["status"] == "playing"
        assert current["ref"] == {"kind": "movie", "tmdb_id": 42}
        assert {"pause", "stop", "seek", "mute"} <= set(current["controls"])
        assert MEDIA_URL not in response.text and "synthetic-secret" not in response.text

        assert client.get("/api/flixtor/now-playing").json() == []
        assert client.post(path, json={"action": "stop"}, headers=HEADERS).status_code == 409
        assert client.post(path, json={"action": "pause"}, headers=viewer).status_code == 403
        assert client.post(path, json={"action": "mute"}, headers=viewer_cast).status_code == 204
        assert fixture.posts()[-1] == ("POST", "/core/api/services/media_player/volume_mute", {
            "entity_id": BODY["receiver_id"], "is_volume_muted": True,
        })

        fixture.states[0] = state(status="playing", content=MEDIA_URL, is_volume_muted=True)
        assert client.get("/api/flixtor/now-playing", headers=viewer).json()[0]["status"] == "playing"
        monkeypatch.setattr("family_cinema.remote_cast.OBSERVATION_INTERVAL", 60)
        fixture.states[0] = state(status="playing", content="another-movie")
        before = fixture.posts()
        assert client.post(path, json={"action": "stop"}, headers=viewer_cast).status_code == 409
        assert fixture.posts() == before
        monkeypatch.setattr("family_cinema.remote_cast.OBSERVATION_INTERVAL", 0)
        ended = client.get("/api/flixtor/now-playing", headers=viewer).json()[0]
        assert ended["status"] == "ended"
        assert ended["controls"] == []


@pytest.mark.parametrize(("resume_duration", "legacy"), [(120, False), (140, False), (120, True), (120.000007, False)])
def test_flixtor_checkpoint_survives_restart_and_resumes_only_matching_duration(settings, resume_duration, legacy):
    settings = settings.model_copy(update={"ingress_only": True})
    viewer = identity_headers(VIEWER_ID, admin=False)
    ref = {"kind": "movie", "tmdb_id": 42}
    history = "/api/progress/history"

    def observe(client, fixture, app, current):
        fixture.states[0] = current
        client.portal.call(app.state.playback_service.observe, PlayerState.from_ha(current, BODY["registry_id"]))

    fixture = ReplacingFixture(status="idle")
    app, _ = fixture_app(settings, fixture.adapter())
    app.dependency_overrides.clear()
    with ingress_client(app) as client:
        with app.state.session_factory.begin() as session:
            save_flixtor_settings(session, app.state.settings.data_dir, FlixtorUpdate(
                enabled=True, email=EMAIL, password=SecretStr(PASSWORD)), '"none"')
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        assert client.post("/api/flixtor/cast", json=BODY, headers={**viewer, **HEADERS}).is_success
        observe(client, fixture, app, state(status="playing", content="unrelated", media_position=115,
                                            media_duration=120))
        observe(client, fixture, app, state(status="playing", content=MEDIA_URL, media_position=115,
                                            media_duration=120, media_position_updated_at=None))
        assert client.get(history, headers=viewer).json()["items"] == []
        observe(client, fixture, app, state(status="playing", content=MEDIA_URL, media_position=60,
                                            media_duration=120))
        observe(client, fixture, app, state())
        saved, = client.get(history, headers=viewer).json()["items"]
        assert (saved["ref"], saved["status"], saved["position"], saved["duration"]) == (ref, "partial", 60, 120)
        assert saved["source"] == "flixtor"
        assert client.get(history).json()["items"] == []
        if legacy:
            with app.state.session_factory.begin() as db:
                db.query(WatchProgressRecord).filter_by(ref_key="movie:42").one().source = None
            del saved["source"]

    receiver = ReplacingFixture(status="idle")
    restarted, _ = fixture_app(settings, receiver.adapter())
    restarted.dependency_overrides.clear()
    with ingress_client(restarted) as client:
        assert client.post("/api/flixtor/cast", json={**BODY, "resume": True}, headers={**viewer, **HEADERS}).is_success
        observe(client, receiver, restarted, state(status="playing", content=MEDIA_URL,
                                                   media_position=0, media_duration=resume_duration))
        assert client.get(history, headers=viewer).json()["items"] == [saved]
        seek_calls = [body for _, path, body in receiver.posts() if path.endswith("/media_seek")]
        if resume_duration != 140:
            assert seek_calls == [{"entity_id": BODY["receiver_id"], "seek_position": 60}]
            observe(client, receiver, restarted, state(status="playing", content=MEDIA_URL,
                                                       media_position=61, media_duration=120))
            resumed, = client.get(history, headers=viewer).json()["items"]
            assert (resumed["position"], resumed["source"]) == (61, "flixtor")
        else:
            assert seek_calls == []


@pytest.mark.parametrize("stop_clears_playback", [True, False])
def test_api_only_releases_managed_session_after_verified_stop(settings, monkeypatch, stop_clears_playback):
    fixture = ReplacingFixture()
    fixture.stop_clears_playback = stop_clears_playback
    if not stop_clears_playback:
        monkeypatch.setattr("family_cinema.ha.CAST_STOP_TIMEOUT", 0.02)
    app, feed = fixture_app(settings, fixture.adapter())
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        old = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=15)
        with app.state.session_factory.begin() as session:
            session.add(CastSessionRecord(
                id="a" * 32, receiver_id=BODY["receiver_id"], registry_id=BODY["registry_id"],
                ref_json='{"kind":"movie","tmdb_id":41}', media_id="previous-media", origins_json="[]",
                status="paused", active=True, started_at=old, observed_at=old, created_at=old, updated_at=old,
                watch_status="partial",
            ))

        replacement = {**BODY, "replace_playback": True}
        feed.manifest_status = 503
        assert client.post("/api/flixtor/cast", json=replacement, headers=HEADERS).status_code == 503
        assert not fixture.posts()

        feed.manifest_status = 200
        response = client.post("/api/flixtor/cast", json=replacement, headers=HEADERS)
        if not stop_clears_playback:
            assert response.status_code == 409
            assert fixture.posts() == [("POST", "/core/api/services/media_player/media_stop", {
                "entity_id": BODY["receiver_id"],
            })]
            with app.state.session_factory() as session:
                row = session.get(CastSessionRecord, "a" * 32)
                assert row.active and row.status == "paused" and row.watch_status == "partial"
            return
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "requested"
        assert fixture.posts() == [
            ("POST", "/core/api/services/media_player/media_stop", {"entity_id": BODY["receiver_id"]}),
            ("POST", "/core/api/services/media_player/play_media", {
                "entity_id": BODY["receiver_id"], "media_content_id": MEDIA_URL,
                "media_content_type": "application/x-mpegURL",
            }),
        ]
        with app.state.session_factory() as session:
            row = session.get(CastSessionRecord, "a" * 32)
            assert not row.active and row.status == "ended" and row.watch_status == "partial"


def test_api_replaces_external_paused_cast_after_stop_acknowledgment(settings, monkeypatch):
    fixture = ReplacingFixture()
    fixture.stop_clears_playback = False
    monkeypatch.setattr("family_cinema.ha.CAST_STOP_TIMEOUT", 0.02)
    app, _ = fixture_app(settings, fixture.adapter())
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        response = client.post("/api/flixtor/cast", json={**BODY, "replace_playback": True}, headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "requested"
        assert fixture.posts() == [
            ("POST", "/core/api/services/media_player/media_stop", {"entity_id": BODY["receiver_id"]}),
            ("POST", "/core/api/services/media_player/play_media", {
                "entity_id": BODY["receiver_id"], "media_content_id": MEDIA_URL,
                "media_content_type": "application/x-mpegURL",
            }),
        ]


def test_api_does_not_cast_after_an_uncertain_stop(settings):
    fixture = ReplacingFixture()
    fixture.post_status = 502
    app, _ = fixture_app(settings, fixture.adapter())
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        response = client.post("/api/flixtor/cast", json={**BODY, "replace_playback": True}, headers=HEADERS)
        assert response.status_code == 502
        assert fixture.posts() == [("POST", "/core/api/services/media_player/media_stop", {"entity_id": BODY["receiver_id"]})]


def test_api_rejects_client_supplied_url_and_series_without_an_episode(settings):
    ha = RemoteHA()
    app, feed = fixture_app(settings, ha)
    with TestClient(app) as client:
        for body in ({**BODY, "url": "http://192.168.1.1/admin"},
                     {**BODY, "headers": {"Authorization": "secret"}},
                     {**BODY, "kind": "tv"}):
            response = client.post("/api/flixtor/cast", json=body, headers=HEADERS)
            assert response.status_code == 422
        assert not ha.sent and feed.calls == []


def test_native_player_skips_only_playlist_cors(settings):
    ha = RemoteHA()
    app, feed = fixture_app(settings, ha)
    feed.cors = None
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        assert client.post("/api/flixtor/cast", json=BODY, headers=HEADERS).status_code == 409
        assert not ha.sent

        native_request = {**BODY, "native_player": True}
        approved_media = feed.media
        feed.media = approved_media.replace("segment-0.ts", "https://example.com/segment.ts")
        assert client.post("/api/flixtor/cast", json=native_request, headers=HEADERS).status_code == 409
        assert not ha.sent

        feed.media = approved_media
        response = client.post("/api/flixtor/cast", json=native_request, headers=HEADERS)
        assert response.json()["status"] == "requested"
        assert ha.sent and ha.media.url == MEDIA_URL
        assert ha.media.cast_content_type == "video"


def test_api_requires_ingress_or_local_test_access_and_enabled_account(settings):
    ha = RemoteHA()
    app, feed = fixture_app(settings, ha)
    app.dependency_overrides = {}
    with TestClient(app) as client:
        assert client.post("/api/flixtor/cast", json=BODY, headers=HEADERS).status_code == 403
        assert not ha.sent and feed.calls == []

    app, feed = fixture_app(settings, ha, configured=False)
    with TestClient(app) as client:
        assert client.post("/api/flixtor/cast", json=BODY, headers=HEADERS).status_code == 409
        assert not ha.sent and feed.calls == []


def test_api_revalidates_account_before_dispatch(settings):
    ha = RemoteHA()
    app, feed = fixture_app(settings, ha)

    def remove_account():
        app.state.settings = app.state.settings.model_copy(update={
            "flixtor_email": None, "flixtor_password": None,
        })

    ha.before = remove_account
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        response = client.post("/api/flixtor/cast", json=BODY, headers=HEADERS)
        assert response.status_code == 409
        assert "account changed" in response.json()["detail"]
        assert not ha.sent and ha.media is None


def test_api_distinguishes_temporary_provider_failure_from_unsupported_media(settings):
    ha = RemoteHA()
    app, feed = fixture_app(settings, ha)
    feed.manifest_status = 503
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        response = client.post("/api/flixtor/cast", json=BODY, headers=HEADERS)
        assert response.status_code == 503
        assert "temporarily unavailable" in response.json()["detail"]
        assert not ha.sent


def test_api_distinguishes_temporary_tmdb_failure(settings):
    ha = RemoteHA()
    app, feed = fixture_app(settings, ha)
    app.state.tmdb_transport = httpx.MockTransport(lambda _: httpx.Response(503))
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        response = client.post("/api/flixtor/cast", json=BODY, headers=HEADERS)
        assert response.status_code == 503
        assert not ha.sent and feed.calls == []
