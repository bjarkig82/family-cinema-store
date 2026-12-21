import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import threading

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from family_cinema.flixtor_account import FlixtorUpdate, save_flixtor_settings
from family_cinema.ha import HAError, PlayerState
from family_cinema.remote_media import RelayPlaylistMedia, RemoteMedia
from ingress_identity import VIEWER_ID, identity_headers, ingress_client
from test_flixtor_cast_api import BODY, HEADERS, RemoteHA, fixture_app
from test_flixtor_lookup import EMAIL, PASSWORD
from test_flixtor_playback import MEDIA_URL, PlaybackFeed
from test_ha import state
from test_ha_remote_cast import ReplacingFixture

RELAY = "http://127.0.0.1:8100"
VTT = "https://flixtor.vip/sub/synthetic/{}.vtt"


class Receiver(RemoteHA):
    async def receiver_state(self, receiver_id, feature=0):
        raise HAError("not connected")


def captions():
    return json.dumps({"file": MEDIA_URL, "downloadId": "", "tracks": [
        {"kind": "captions", "label": "English", "file": VTT.format("en"), "default": True},
        {"kind": "captions", "label": "French", "file": VTT.format("fr")},
    ]})


def build(settings, relay=True, ha=None, feed=None):
    ha = ha or Receiver()
    current = settings.model_copy(update={"plex_cast_url": RELAY if relay else None})
    app, feed = fixture_app(current, ha, feed=feed, plex_relay_port=None)
    feed.player_text = captions()
    return app, ha


def test_subtitle_options_list_labels_only(settings):
    app, _ = build(settings)
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"})
        response = client.get("/api/flixtor/subtitles/movie/42")
        assert response.status_code == 200, response.text
        assert response.json() == {"available": True, "choices": [
            {"label": "English", "default": True}, {"label": "French", "default": False}]}
        assert "vtt" not in response.text


def test_subtitle_options_without_relay_still_list_choices(settings):
    app, _ = build(settings, relay=False)
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"})
        body = client.get("/api/flixtor/subtitles/movie/42").json()
        assert body["available"] is False and len(body["choices"]) == 2


def test_subtitle_options_without_account_are_empty(settings):
    app, _ = fixture_app(settings, configured=False)
    with TestClient(app) as client:
        assert client.get("/api/flixtor/subtitles/movie/42").json() == {"available": False, "choices": []}


def test_subtitle_options_validate_the_exact_item(settings):
    app, _ = build(settings)
    with TestClient(app) as client:
        assert client.get("/api/flixtor/subtitles/tv/42").status_code == 422
        assert client.get("/api/flixtor/subtitles/movie/42?season=1&episode=1").status_code == 422


def test_cast_with_subtitles_sends_the_relay_master(settings):
    app, ha = build(settings)
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"})
        response = client.post("/api/flixtor/cast", json={**BODY, "subtitles": "English"}, headers=HEADERS)
        assert response.status_code == 200, response.text
        assert isinstance(ha.media, RelayPlaylistMedia)
        path = ha.media.url.removeprefix(RELAY)
        with TestClient(app.state.plex_relay.app) as relay:
            master = relay.get(path)
        assert master.status_code == 200 and 'NAME="English"' in master.text
        playing = client.get("/api/flixtor/now-playing")
        assert playing.json()[0]["subtitles"] == {
            "available": True, "active": "English", "choices": ["English", "French"]}
        for text in (response.text, playing.text):
            assert "sig=" not in text and ".vtt" not in text


def test_cast_without_subtitles_is_unchanged(settings):
    app, ha = build(settings)
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"})
        assert client.post("/api/flixtor/cast", json=BODY, headers=HEADERS).status_code == 200
        assert isinstance(ha.media, RemoteMedia) and ha.media.url == MEDIA_URL
        assert client.get("/api/flixtor/now-playing").json()[0]["subtitles"] == {
            "available": True, "active": None, "choices": ["English", "French"]}


def test_cast_with_a_missing_label_is_refused(settings):
    app, ha = build(settings)
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"})
        response = client.post("/api/flixtor/cast", json={**BODY, "subtitles": "Klingon"}, headers=HEADERS)
        assert response.status_code == 409
        assert response.json()["detail"] == "These subtitles are no longer offered. Choose again."
        assert ha.sent is False


def test_cast_with_subtitles_needs_the_relay(settings):
    app, ha = build(settings, relay=False)
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"})
        response = client.post("/api/flixtor/cast", json={**BODY, "subtitles": "English"}, headers=HEADERS)
        assert response.status_code == 409
        assert response.json()["detail"] == "Subtitles need the Cast media relay. Ask an administrator to set it up."
        assert ha.sent is False


def test_optional_subtitles_fall_back_to_off(settings):
    for relay, label in ((True, "Klingon"), (False, "English")):
        app, ha = build(settings, relay=relay)
        with TestClient(app) as client:
            client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"})
            response = client.post("/api/flixtor/cast", headers=HEADERS,
                                   json={**BODY, "subtitles": label, "subtitles_optional": True})
            assert response.status_code == 200, response.text
            assert isinstance(ha.media, RemoteMedia)
            assert client.get("/api/flixtor/now-playing").json()[0]["subtitles"]["active"] is None


def test_a_busy_relay_never_blocks_an_optional_subtitle_resume(settings):
    from family_cinema.plex_relay import PlexRelayError
    app, ha = build(settings)
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"})

        async def busy(*args, **kwargs):
            raise PlexRelayError("Too many Cast streams are active.")

        app.state.plex_relay.issue_playlists = busy
        refused = client.post("/api/flixtor/cast", json={**BODY, "subtitles": "English"}, headers=HEADERS)
        assert refused.status_code == 409 and refused.json()["detail"] == "Too many Cast streams are active."
        assert ha.sent is False
        response = client.post("/api/flixtor/cast", headers=HEADERS,
                               json={**BODY, "subtitles": "English", "subtitles_optional": True})
        assert response.status_code == 200, response.text
        assert isinstance(ha.media, RemoteMedia)
        assert client.get("/api/flixtor/now-playing").json()[0]["subtitles"]["active"] is None


NO_DURATION = [
    "#EXTM3U\n#EXTINF:0,\na.ts\n#EXT-X-ENDLIST\n",
    "#EXTM3U\n#EXTINF:not-a-number,\na.ts\n#EXT-X-ENDLIST\n",
]


@pytest.mark.parametrize("master", NO_DURATION, ids=["zero", "malformed"])
def test_stream_without_a_positive_video_duration_casts_only_without_subtitles(settings, master):
    feed = PlaybackFeed()
    feed.master = master
    app, ha = build(settings, feed=feed)
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"})
        refused = client.post("/api/flixtor/cast", json={**BODY, "subtitles": "English"}, headers=HEADERS)
        assert refused.status_code == 409
        assert refused.json()["detail"] == "These subtitles can't be added to this stream. Cast without subtitles."
        assert ha.sent is False and not app.state.plex_relay.leases
        off = client.post("/api/flixtor/cast", json=BODY, headers=HEADERS)
        assert off.status_code == 200, off.text
        assert isinstance(ha.media, RemoteMedia) and ha.media.url == MEDIA_URL


def test_optional_subtitles_without_a_stream_duration_fall_back_to_off(settings):
    feed = PlaybackFeed()
    feed.master = NO_DURATION[1]
    app, ha = build(settings, feed=feed)
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"})
        response = client.post("/api/flixtor/cast", headers=HEADERS,
                               json={**BODY, "subtitles": "English", "subtitles_optional": True})
        assert response.status_code == 200, response.text
        assert isinstance(ha.media, RemoteMedia) and ha.media.url == MEDIA_URL
        assert not app.state.plex_relay.leases
        assert client.get("/api/flixtor/now-playing").json()[0]["subtitles"]["active"] is None


DURATION = 8177.93
HISTORY = "/api/progress/history"


def receiver_app(settings):
    fixture = ReplacingFixture(status="idle")
    app, _ = build(settings, ha=fixture.adapter())
    return app, fixture


def played(fixture):
    return [body["media_content_id"] for _, path, body in fixture.posts() if path.endswith("/play_media")]


def seeks(fixture):
    return [body["seek_position"] for _, path, body in fixture.posts() if path.endswith("/media_seek")]


def observe(client, app, fixture, **attrs):
    current = state(**attrs)
    fixture.states[0] = current
    client.portal.call(app.state.playback_service.observe, PlayerState.from_ha(current, BODY["registry_id"]))


def playing(url, position, duration=DURATION):
    return {"status": "playing", "content": url, "media_position": position, "media_duration": duration}


def change_path(client):
    session, = client.get("/api/flixtor/now-playing").json()
    return session["id"], f"/api/flixtor/now-playing/{session['id']}/subtitles"


def cast_english(client):
    assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
    response = client.post("/api/flixtor/cast", json={**BODY, "subtitles": "English"}, headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


def test_changing_subtitles_restarts_at_the_current_spot(settings):
    app, fixture = receiver_app(settings)
    with TestClient(app) as client:
        session_id = cast_english(client)
        first, = played(fixture)
        observe(client, app, fixture, **playing(first, 600))
        _, path = change_path(client)
        response = client.post(path, json={"subtitles": "French"}, headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.json() == {"status": "requested", "session_id": session_id}
        assert [call[1].rsplit("/", 1)[1] for call in fixture.posts()] == ["play_media", "media_stop", "play_media"]
        second = played(fixture)[1]
        assert second.startswith(RELAY) and second != first
        assert seeks(fixture) == []

        observe(client, app, fixture, **playing(second, 0, 8177.928))
        seek, = seeks(fixture)
        assert 600 <= seek <= 602
        view, = client.get("/api/flixtor/now-playing").json()
        assert view["id"] == session_id
        assert view["subtitles"] == {"available": True, "active": "French", "choices": ["English", "French"]}
        with TestClient(app.state.plex_relay.app) as relay:
            assert relay.get(first.removeprefix(RELAY)).status_code == 404
            assert 'NAME="French"' in relay.get(second.removeprefix(RELAY)).text


def test_turning_subtitles_off_uses_the_direct_stream(settings):
    app, fixture = receiver_app(settings)
    with TestClient(app) as client:
        cast_english(client)
        first, = played(fixture)
        observe(client, app, fixture, **playing(first, 600))
        _, path = change_path(client)
        assert client.post(path, json={"subtitles": None}, headers=HEADERS).status_code == 200
        assert played(fixture)[1] == MEDIA_URL
        assert client.get("/api/flixtor/now-playing").json()[0]["subtitles"]["active"] is None
        with TestClient(app.state.plex_relay.app) as relay:
            assert relay.get(first.removeprefix(RELAY)).status_code == 404


@pytest.mark.parametrize("after", [{"status": "idle"}, playing("other-media", 5)], ids=["idle", "other"])
def test_monitor_revokes_the_lease_when_an_unwatched_cast_ends(settings, monkeypatch, after):
    monkeypatch.setattr("family_cinema.remote_cast.OBSERVATION_INTERVAL", 0)
    app, fixture = receiver_app(settings)
    with TestClient(app) as client:
        relay_app = app.state.plex_relay
        cast_english(client)
        first, = played(fixture)
        with TestClient(relay_app.app) as relay:
            fixture.states[0] = state(**playing(first, 600))
            client.portal.call(relay_app.monitor_step, app.state.playback_service)
            assert relay.get(first.removeprefix(RELAY)).status_code == 200
            fixture.states[0] = state(**after)
            client.portal.call(relay_app.monitor_step, app.state.playback_service)
            assert relay.get(first.removeprefix(RELAY)).status_code == 404
        assert not relay_app.leases


def test_change_before_playback_starts_keeps_the_resume_point(settings):
    app, fixture = receiver_app(settings)
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        assert client.post("/api/flixtor/cast", json=BODY, headers=HEADERS).status_code == 200
        observe(client, app, fixture, **playing(MEDIA_URL, 60))
        observe(client, app, fixture)
        assert client.get(HISTORY).json()["items"][0]["position"] == 60

        assert client.post("/api/flixtor/cast", json={**BODY, "resume": True}, headers=HEADERS).status_code == 200
        _, path = change_path(client)
        assert client.post(path, json={"subtitles": "French"}, headers=HEADERS).status_code == 200
        restarted = played(fixture)[-1]
        assert restarted.startswith(RELAY)
        observe(client, app, fixture, **playing(restarted, 0, 8177.928))
        assert seeks(fixture) == [60]


def test_change_before_playback_keeps_a_start_from_the_beginning(settings):
    app, fixture = receiver_app(settings)
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        assert client.post("/api/flixtor/cast", json=BODY, headers=HEADERS).status_code == 200
        observe(client, app, fixture, **playing(MEDIA_URL, 60))
        observe(client, app, fixture)

        assert client.post("/api/flixtor/cast", json={**BODY, "resume": False}, headers=HEADERS).status_code == 200
        _, path = change_path(client)
        assert client.post(path, json={"subtitles": "French"}, headers=HEADERS).status_code == 200
        observe(client, app, fixture, **playing(played(fixture)[-1], 0, 8177.928))
        assert seeks(fixture) == []


def test_concurrent_changes_are_refused(settings):
    fixture = ReplacingFixture(status="idle")
    adapter = fixture.adapter()
    app, _ = build(settings, ha=adapter)
    entered, release = threading.Event(), threading.Event()
    original, held = adapter.play_remote_media, []

    async def hold(*args, **kwargs):
        if held:
            entered.set()
            await asyncio.to_thread(release.wait, 10)
        held.append(True)
        return await original(*args, **kwargs)

    adapter.play_remote_media = hold
    with TestClient(app) as client:
        cast_english(client)
        observe(client, app, fixture, **playing(played(fixture)[0], 600))
        session_id, path = change_path(client)
        pool = ThreadPoolExecutor(1)
        try:
            first = pool.submit(client.post, path, json={"subtitles": "French"}, headers=HEADERS)
            assert entered.wait(10)
            restarting, = client.get("/api/flixtor/now-playing").json()
            assert (restarting["id"], restarting["status"], restarting["message"]) == (
                session_id, "requested", "Waiting for the TV to confirm playback.")
            second = client.post(path, json={"subtitles": None}, headers=HEADERS)
        finally:
            release.set()
            pool.shutdown(wait=False)
        assert first.result(10).status_code == 200
        assert second.status_code == 409
        assert second.json()["detail"] == "Receiver playback verification already in progress"
        assert len(played(fixture)) == 2


def test_restart_point_is_not_saved_as_progress(settings):
    app, fixture = receiver_app(settings)
    with TestClient(app) as client:
        cast_english(client)
        observe(client, app, fixture, **playing(played(fixture)[0], 600))
        assert client.get(HISTORY).json()["items"][0]["position"] == 600
        _, path = change_path(client)
        assert client.post(path, json={"subtitles": "French"}, headers=HEADERS).status_code == 200
        second = played(fixture)[1]
        observe(client, app, fixture, **playing(second, 0, 8177.928))
        assert len(seeks(fixture)) == 1
        observe(client, app, fixture, **playing(second, 5, 8177.928))
        observe(client, app, fixture, **playing(second, 598, 8177.928))
        assert client.get(HISTORY).json()["items"][0]["position"] == 600
        observe(client, app, fixture, **playing(second, 601, 8177.928))
        assert client.get(HISTORY).json()["items"][0]["position"] == 601


def test_other_profiles_cannot_change_subtitles(settings):
    fixture = ReplacingFixture(status="idle")
    app, _ = build(settings.model_copy(update={"ingress_only": True}), ha=fixture.adapter())
    app.dependency_overrides.clear()
    viewer = identity_headers(VIEWER_ID, admin=False)
    with ingress_client(app) as client:
        with app.state.session_factory.begin() as session:
            save_flixtor_settings(session, app.state.settings.data_dir, FlixtorUpdate(
                enabled=True, email=EMAIL, password=SecretStr(PASSWORD)), '"none"')
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        launched = client.post("/api/flixtor/cast", json={**BODY, "subtitles": "English"},
                               headers={**viewer, **HEADERS})
        assert launched.status_code == 200, launched.text
        path = f"/api/flixtor/now-playing/{launched.json()['session_id']}/subtitles"
        before = fixture.posts()
        response = client.post(path, json={"subtitles": "French"}, headers=HEADERS)
        assert response.status_code == 409
        assert response.json()["detail"] == "Cast session not found"
        assert fixture.posts() == before


def test_changing_episode_subtitles_keeps_the_exact_episode(settings):
    from test_flixtor_episode_cast_api import EPISODE, EPISODE_REF, fixture_app as episode_app
    fixture = ReplacingFixture(status="idle")
    app, feed = episode_app(settings, fixture.adapter())
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        assert client.post("/api/flixtor/cast", json=EPISODE, headers=HEADERS).status_code == 200
        observe(client, app, fixture, **playing(MEDIA_URL, 600))
        session_id, path = change_path(client)
        response = client.post(path, json={"subtitles": None}, headers=HEADERS)
        assert response.status_code == 200, response.text
        assert feed.player_calls == ["/ajax/v4/e/555/2/6"] * 2
        observe(client, app, fixture, **playing(MEDIA_URL, 0))
        assert 600 <= seeks(fixture)[0] <= 602
        view, = client.get("/api/flixtor/now-playing").json()
        assert (view["id"], view["ref"]) == (session_id, EPISODE_REF)


class HeldFeed(PlaybackFeed):
    """Blocks the Flixtor player request while `held` is set, so a change can be caught mid-resolution."""

    def __init__(self):
        super().__init__()
        self.held = False
        self.entered, self.release = threading.Event(), threading.Event()

    def __call__(self, request):
        if self.held and request.url.path.startswith("/ajax/v4/"):
            self.entered.set()
            self.release.wait(10)
        return super().__call__(request)


def test_a_change_during_stream_resolution_refuses_a_second_change(settings):
    fixture, feed = ReplacingFixture(status="idle"), HeldFeed()
    app, _ = build(settings, ha=fixture.adapter(), feed=feed)
    with TestClient(app) as client:
        cast_english(client)
        observe(client, app, fixture, **playing(played(fixture)[0], 600))
        session_id, path = change_path(client)
        feed.held = True
        pool = ThreadPoolExecutor(1)
        try:
            first = pool.submit(client.post, path, json={"subtitles": "French"}, headers=HEADERS)
            assert feed.entered.wait(10)
            second = client.post(path, json={"subtitles": None}, headers=HEADERS)
        finally:
            feed.release.set()
            pool.shutdown(wait=False)
        assert first.result(10).status_code == 200
        assert second.status_code == 409
        assert second.json()["detail"] == "Receiver playback verification already in progress"
        assert len(played(fixture)) == 2
        assert client.get("/api/flixtor/now-playing").json()[0]["id"] == session_id


def test_a_failed_change_releases_the_cast(settings):
    fixture, feed = ReplacingFixture(status="idle"), PlaybackFeed()
    app, _ = build(settings, ha=fixture.adapter(), feed=feed)
    with TestClient(app) as client:
        cast_english(client)
        observe(client, app, fixture, **playing(played(fixture)[0], 600))
        _, path = change_path(client)
        feed.manifest_status = 503
        failed = client.post(path, json={"subtitles": "French"}, headers=HEADERS)
        assert failed.status_code == 503
        assert len(played(fixture)) == 1
        feed.manifest_status = 200
        response = client.post(path, json={"subtitles": "French"}, headers=HEADERS)
        assert response.status_code == 200, response.text
        assert len(played(fixture)) == 2
