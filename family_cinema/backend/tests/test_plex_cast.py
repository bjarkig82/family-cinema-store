from urllib.parse import urlsplit

import httpx
import pytest

from family_cinema.ha import PlayerState
from family_cinema.main import create_app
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


@pytest.mark.parametrize(("ref", "key"), [
    ({"kind": "movie", "tmdb_id": 42}, "71"),
    ({"series": {"kind": "tv", "tmdb_id": 9}, "season": 2, "episode": 3}, "83"),
])
def test_plex_cast_profile_exact_item_and_lease(settings, monkeypatch, ref, key):
    monkeypatch.setattr("family_cinema.remote_cast.OBSERVATION_INTERVAL", 0)
    feed = PlexMediaFixture()
    ha = ReplacingFixture(status="idle")
    app = create_app(settings.model_copy(update={"ingress_only": True, "plex_cast_url": RELAY}),
                     ha_adapter=ha.adapter(), plex_transport=httpx.MockTransport(feed), plex_relay_port=None)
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


def test_plex_cast_access_reports_relay_unavailable_to_administrator(settings):
    app = create_app(settings.model_copy(update={"ingress_only": True, "plex_cast_url": None}))
    with ingress_client(app, headers=HEADERS) as client:
        assert client.get("/api/plex/cast-access").json() == {"can_cast": False, "reason": "relay_unavailable"}
        assert client.get("/api/plex/cast-access", headers=VIEWER).json() == {"can_cast": False}
