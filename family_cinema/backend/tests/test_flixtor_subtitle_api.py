import json

from fastapi.testclient import TestClient

from family_cinema.ha import HAError
from family_cinema.remote_media import RelayPlaylistMedia, RemoteMedia
from test_flixtor_cast_api import BODY, HEADERS, RemoteHA, fixture_app
from test_flixtor_playback import MEDIA_URL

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


def relay_app(settings, relay=True):
    ha = Receiver()
    current = settings.model_copy(update={"plex_cast_url": RELAY if relay else None})
    app, feed = fixture_app(current, ha)
    feed.player_text = captions()
    return app, ha


def started(app):
    client = TestClient(app)
    client.__enter__()
    assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
    return client


def build(settings, relay=True):
    import test_flixtor_cast_api as module
    original = module.create_app

    def create(*args, **kwargs):
        return original(*args, plex_relay_port=None, **kwargs)

    module.create_app = create
    try:
        return relay_app(settings, relay)
    finally:
        module.create_app = original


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
            raise PlexRelayError("Too many streams are active.")

        app.state.plex_relay.issue_playlists = busy
        refused = client.post("/api/flixtor/cast", json={**BODY, "subtitles": "English"}, headers=HEADERS)
        assert refused.status_code == 409 and refused.json()["detail"] == "Too many streams are active."
        assert ha.sent is False
        response = client.post("/api/flixtor/cast", headers=HEADERS,
                               json={**BODY, "subtitles": "English", "subtitles_optional": True})
        assert response.status_code == 200, response.text
        assert isinstance(ha.media, RemoteMedia)
        assert client.get("/api/flixtor/now-playing").json()[0]["subtitles"]["active"] is None
