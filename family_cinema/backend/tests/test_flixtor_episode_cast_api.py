import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from family_cinema.api.connections import can_manage
from family_cinema.flixtor_account import FlixtorUpdate, save_flixtor_settings
from family_cinema.ha import PlayerState
from family_cinema.main import create_app
from ingress_identity import VIEWER_ID, identity_headers, ingress_client
from test_flixtor_cast_api import BODY, HEADERS, RemoteHA, local_settings
from test_flixtor_episode_playback import EpisodeFeed
from test_flixtor_lookup import EMAIL, PASSWORD
from test_flixtor_playback import MEDIA_URL
from test_ha import state
from test_ha_remote_cast import ReplacingFixture

EPISODE = {**BODY, "kind": "tv", "season": 2, "episode": 6}
EPISODE_REF = {"series": {"kind": "tv", "tmdb_id": 42}, "season": 2, "episode": 6}


def tmdb_series(request):
    if request.url.path == "/3/tv/42":
        return httpx.Response(200, json={
            "id": 42, "name": "Fixture series", "first_air_date": "1999-09-20",
            "external_ids": {"imdb_id": "tt0203259"},
        })
    return httpx.Response(404, json={"status_message": "not in fixture"})


def fixture_app(settings, ha=None):
    feed = EpisodeFeed()
    app = create_app(local_settings(settings), tmdb_transport=httpx.MockTransport(tmdb_series),
                     flixtor_transport=httpx.MockTransport(feed), ha_adapter=ha or RemoteHA())
    app.dependency_overrides[can_manage] = lambda: True
    return app, feed


def test_api_casts_the_exact_episode_with_the_series_imdb_identity(settings):
    ha = RemoteHA()
    app, feed = fixture_app(settings, ha)
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        response = client.post("/api/flixtor/cast", json=EPISODE, headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "requested"
        assert ha.media.url == MEDIA_URL
        assert ("GET", "/search/tt0203259") in feed.calls
        assert feed.player_calls == ["/ajax/v4/e/555/2/6"]
        assert "synthetic-secret" not in response.text


@pytest.mark.parametrize("body", [
    {**BODY, "kind": "tv"},
    {**BODY, "kind": "tv", "season": 2},
    {**BODY, "kind": "tv", "episode": 6},
    {**BODY, "season": 2, "episode": 6},
    {**EPISODE, "episode": 0},
    {**EPISODE, "season": -1},
    {**EPISODE, "season": "2"},
])
def test_api_rejects_a_series_or_movie_without_one_exact_item(settings, body):
    ha = RemoteHA()
    app, feed = fixture_app(settings, ha)
    with TestClient(app) as client:
        assert client.post("/api/flixtor/cast", json=body, headers=HEADERS).status_code == 422
        assert not ha.sent and feed.calls == []


def test_api_reports_an_episode_missing_from_the_listing_as_unsupported(settings):
    ha = RemoteHA()
    app, feed = fixture_app(settings, ha)
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        response = client.post("/api/flixtor/cast", json={**EPISODE, "episode": 9}, headers=HEADERS)
        assert response.status_code == 409
        assert "Use its own player" in response.json()["detail"]
        assert not ha.sent and feed.player_calls == []


def test_episode_cast_saves_progress_for_the_exact_episode(settings):
    settings = settings.model_copy(update={"ingress_only": True})
    viewer = identity_headers(VIEWER_ID, admin=False)
    fixture = ReplacingFixture(status="idle")
    app, _ = fixture_app(settings, fixture.adapter())
    app.dependency_overrides.clear()

    def observe(client, current):
        fixture.states[0] = current
        client.portal.call(app.state.playback_service.observe, PlayerState.from_ha(current, BODY["registry_id"]))

    with ingress_client(app) as client:
        with app.state.session_factory.begin() as session:
            save_flixtor_settings(session, app.state.settings.data_dir, FlixtorUpdate(
                enabled=True, email=EMAIL, password=SecretStr(PASSWORD)), '"none"')
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        launched = client.post("/api/flixtor/cast", json=EPISODE, headers={**viewer, **HEADERS})
        assert launched.is_success, launched.text
        session_view = client.get("/api/flixtor/now-playing", headers=viewer).json()[0]
        assert session_view["ref"] == EPISODE_REF
        observe(client, state(status="playing", content=MEDIA_URL, media_position=600, media_duration=2600))
        observe(client, state())
        saved, = client.get("/api/progress/history", headers=viewer).json()["items"]
        assert (saved["ref"], saved["status"], saved["position"], saved["source"]) == (
            EPISODE_REF, "partial", 600, "flixtor")
