import socket
from urllib.parse import urlsplit

import httpx
import pytest

from family_cinema.ha import PlayerState
from family_cinema.main import create_app
from family_cinema.plex_relay import FAILURE_TTL, SUCCESS_TTL
from family_cinema.relay_discovery import PORT_DISABLED, UNAVAILABLE, RelayProbe
from ingress_identity import identity_headers, ingress_client
from test_ha import state
from test_ha_remote_cast import ReplacingFixture
from test_plex import HEADERS, SERVER_TOKEN, SETTINGS, VIEWER, PlexFixture, connect, container, store_titles


CAST_SETTINGS = SETTINGS + "/cast"
CAST_HEADERS = {"X-Family-Cinema-Streaming": "1"}
RELAY = "http://192.168.1.20:8100"
PART = "/library/parts/1/2/file.mp4"


class PlexMediaFixture(PlexFixture):
    def __init__(self):
        super().__init__()
        self.sent_ranges = []
        self.token_expired = False

    def __call__(self, request):
        path = request.url.path
        if path == "/api/v2/resources" and self.token_expired:
            return httpx.Response(401)
        if path in ("/library/metadata/71", "/library/metadata/83"):
            assert request.headers["x-plex-token"] == SERVER_TOKEN
            row = {"ratingKey": path.rsplit("/", 1)[-1], "type": "movie" if path.endswith("/71") else "episode",
                   "Media": [{"container": "mp4", "videoCodec": "h264", "audioCodec": "aac",
                              "Part": [{"key": PART}]}]}
            if row["type"] == "episode":
                row.update(parentIndex=2, index=3)
            return container(Metadata=[row])
        if path == PART:
            assert request.headers["x-plex-token"] == SERVER_TOKEN
            assert request.url.params == httpx.QueryParams({"download": 0})
            byte_range = request.headers["range"]
            self.sent_ranges.append(byte_range)
            start, end = map(int, byte_range.removeprefix("bytes=").split("-"))
            return httpx.Response(206, headers={"Content-Range": f"bytes {start}-{end}/16",
                                               "Content-Length": str(end - start + 1)},
                                  stream=httpx.ByteStream(bytes(range(start, end + 1))))
        return super().__call__(request)


def detector(*probes):
    """A relay detector that answers each probe in turn, then repeats the last one."""
    calls = []

    async def detect(ha):
        calls.append(ha)
        return probes[min(len(calls), len(probes)) - 1]

    detect.calls = calls
    return detect


@pytest.mark.parametrize("relay", ["override", "detected"])
@pytest.mark.parametrize(("ref", "key"), [
    ({"kind": "movie", "tmdb_id": 42}, "71"),
    ({"series": {"kind": "tv", "tmdb_id": 9}, "season": 2, "episode": 3}, "83"),
])
def test_plex_cast_profile_exact_item_and_lease(settings, monkeypatch, ref, key, relay):
    monkeypatch.setattr("family_cinema.remote_cast.OBSERVATION_INTERVAL", 0)
    feed = PlexMediaFixture()
    ha = ReplacingFixture(status="idle")
    override = RELAY if relay == "override" else None
    app = create_app(settings.model_copy(update={"ingress_only": True, "plex_cast_url": override}),
                     ha_adapter=ha.adapter(), plex_transport=httpx.MockTransport(feed), plex_relay_port=None,
                     relay_detect=detector(RelayProbe(RELAY, None)))
    body = {"ref": ref, "server_id": "friend", "rating_key": key,
            "receiver_id": "media_player.screen", "registry_id": "cast-registry"}
    another_admin = identity_headers("d" * 32)

    async def relay_read(method, url, **kwargs):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app.state.plex_relay.app),
                                     base_url=RELAY) as relay:
            return await relay.request(method, urlsplit(url).path, **kwargs)

    with ingress_client(app, headers=HEADERS) as client:
        store_titles(app)
        connect(client, feed)
        access_path = "/api/plex/cast-access"
        assert client.get(access_path).json() == {"can_cast": False, "reason": "authorization_required"}
        assert client.post("/api/plex/cast", headers=CAST_HEADERS, json=body).status_code == 403
        assert client.post(CAST_SETTINGS, headers=VIEWER).status_code == 403
        assert client.post(CAST_SETTINGS).json()["authorization_url"].startswith("https://app.plex.tv/auth#?")
        assert client.get(CAST_SETTINGS, headers=another_admin).json()["authorization_url"] is None
        assert client.put(CAST_SETTINGS, headers=another_admin).json()["enabled"] is False
        assert client.put(CAST_SETTINGS).json()["enabled"] is True
        assert client.post(CAST_SETTINGS, headers=another_admin).status_code == 409
        assert client.get(access_path).json() == {"can_cast": True}
        assert client.get(access_path, headers=VIEWER).json() == {"can_cast": False}
        assert client.get(access_path, headers=another_admin).json() == {
            "can_cast": False, "reason": "another_profile",
        }
        assert client.post("/api/plex/cast", headers={**VIEWER, **CAST_HEADERS}, json=body).status_code == 403
        assert client.post("/api/plex/cast", headers=CAST_HEADERS,
                           json={**body, "rating_key": "84"}).status_code == 409
        assert not ha.posts()
        response = client.post("/api/plex/cast", headers=CAST_HEADERS, json=body)
        assert response.is_success, response.text
        command = ha.posts()[-1][2]
        media_url = command["media_content_id"]
        assert media_url.startswith(RELAY + "/plex-media/")
        assert SERVER_TOKEN not in media_url and command["media_content_type"] == "video/mp4"
        assert media_url not in response.text
        assert client.portal.call(relay_read, "GET", RELAY + "/api/settings").status_code == 404
        assert client.portal.call(relay_read, "HEAD", media_url).headers["Content-Length"] == "16"
        media = client.portal.call(lambda: relay_read("GET", media_url, headers={"Range": "bytes=3-6"}))
        assert media.status_code == 206 and media.content == bytes(range(3, 7))
        assert feed.sent_ranges == ["bytes=0-0", "bytes=3-6"]

        ha.states[0] = state(status="playing", content=media_url, media_position=25, media_duration=120,
                             supported_features=512 | 1 | 2 | 4 | 8 | 4096, volume_level=0.4, is_volume_muted=False)
        client.portal.call(app.state.playback_service.observe,
                           PlayerState.from_ha(ha.states[0], "cast-registry"))
        saved, = client.get("/api/progress/history").json()["items"]
        assert (saved["ref"], saved["position"], saved["source"]) == (ref, 25, "plex")
        assert client.get("/api/progress/history", headers=VIEWER).json()["items"] == []
        session, = client.get("/api/plex/now-playing").json()
        assert response.json() == {"status": "requested", "session_id": session["id"]}
        assert session["status"] == "playing" and session["ref"] == ref
        assert {"pause", "stop", "seek", "skip_forward", "volume_up", "mute"} <= set(session["controls"])
        path = f"/api/plex/now-playing/{session['id']}/control"
        assert client.get("/api/plex/now-playing", headers=VIEWER).json() == []
        assert client.post(path, headers={**VIEWER, **CAST_HEADERS}, json={"action": "stop"}).status_code == 403
        assert client.post(path.replace("/plex/", "/flixtor/"), headers=CAST_HEADERS,
                           json={"action": "stop"}).status_code == 409
        assert client.post(path, headers=CAST_HEADERS, json={"action": "seek", "position": 30}).status_code == 204
        ha.states[0] = state()
        assert client.post("/api/plex/cast", headers=CAST_HEADERS, json={**body, "resume": True}).is_success
        resumed_url = ha.posts()[-1][2]["media_content_id"]
        ha.states[0] = state(status="playing", content=resumed_url, media_position=0, media_duration=120,
                             supported_features=512 | 2)
        client.portal.call(app.state.playback_service.observe,
                           PlayerState.from_ha(ha.states[0], "cast-registry"))
        assert ha.posts()[-1] == ("POST", "/core/api/services/media_player/media_seek", {
            "entity_id": body["receiver_id"], "seek_position": 25,
        })
        assert client.get("/api/progress/history").json()["items"] == [saved]
        if "series" in ref:
            feed.token_expired = True
            expired = client.post("/api/plex/cast", headers=CAST_HEADERS, json=body)
            assert expired.status_code == 409 and "reconnected" in expired.json()["detail"]
            assert client.get(SETTINGS).json()["status"] == "reauthorization_required"
            assert client.get(access_path).json() == {"can_cast": False, "reason": "plex_connection_required"}
        else:
            assert client.delete(CAST_SETTINGS).json()["enabled"] is False
            assert client.get(SETTINGS).json()["status"] == "connected"
            assert client.get(access_path).json() == {"can_cast": False, "reason": "authorization_required"}
        assert client.portal.call(relay_read, "GET", resumed_url).status_code == 404


@pytest.mark.parametrize("problem", [UNAVAILABLE, PORT_DISABLED])
def test_plex_cast_access_reports_relay_problem_to_administrator(settings, problem):
    app = create_app(settings.model_copy(update={"ingress_only": True, "plex_cast_url": None}),
                     relay_detect=detector(RelayProbe(None, problem)))
    with ingress_client(app, headers=HEADERS) as client:
        assert client.get("/api/plex/cast-access").json() == {"can_cast": False, "reason": problem}
        assert client.get("/api/plex/cast-access", headers=VIEWER).json() == {"can_cast": False}
        cast_settings = client.get(CAST_SETTINGS).json()
        assert (cast_settings["configured"], cast_settings["relay_problem"]) == (False, problem)


def test_detected_relay_lets_plex_casting_be_set_up(settings):
    app = create_app(settings.model_copy(update={"ingress_only": True, "plex_cast_url": None}),
                     relay_detect=detector(RelayProbe(RELAY, None)))
    with ingress_client(app, headers=HEADERS) as client:
        assert client.get("/api/plex/cast-access").json() == {
            "can_cast": False, "reason": "plex_connection_required",
        }
        cast_settings = client.get(CAST_SETTINGS).json()
        assert (cast_settings["configured"], cast_settings["relay_problem"]) == (True, None)
        assert app.state.plex_relay.origin == RELAY


def test_configured_relay_url_wins_over_detection(settings):
    detect = detector(RelayProbe("http://10.0.0.7:8100", None))
    app = create_app(settings.model_copy(update={"ingress_only": True, "plex_cast_url": RELAY}),
                     relay_detect=detect)
    with ingress_client(app, headers=HEADERS) as client:
        assert client.get("/api/plex/cast-access").json()["reason"] == "plex_connection_required"
        assert app.state.plex_relay.origin == RELAY
    assert detect.calls == []


def test_relay_detection_retries_failures_and_caches_success(settings, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("family_cinema.plex_relay.monotonic", lambda: now[0])
    detect = detector(RelayProbe(None, UNAVAILABLE), RelayProbe(RELAY, None), RelayProbe(None, UNAVAILABLE))
    app = create_app(settings.model_copy(update={"ingress_only": True, "plex_cast_url": None}),
                     relay_detect=detect)

    def reason(client):
        return client.get("/api/plex/cast-access").json()["reason"]

    with ingress_client(app, headers=HEADERS) as client:
        assert reason(client) == UNAVAILABLE
        calls = len(detect.calls)
        assert reason(client) == UNAVAILABLE and len(detect.calls) == calls
        now[0] += FAILURE_TTL + 1
        assert reason(client) == "plex_connection_required"
        calls = len(detect.calls)
        now[0] += FAILURE_TTL + 1
        assert reason(client) == "plex_connection_required" and len(detect.calls) == calls
        now[0] += SUCCESS_TTL
        assert reason(client) == UNAVAILABLE


def test_relay_that_cannot_listen_is_unavailable_even_when_detected(settings):
    with socket.create_server(("0.0.0.0", 0)) as taken:
        app = create_app(settings.model_copy(update={"ingress_only": True, "plex_cast_url": None}),
                         relay_detect=detector(RelayProbe(RELAY, None)), plex_relay_port=taken.getsockname()[1])
        with ingress_client(app, headers=HEADERS) as client:
            assert client.get("/api/plex/cast-access").json() == {"can_cast": False, "reason": UNAVAILABLE}
