import logging
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from ingress_identity import ingress_client

from family_cinema.main import create_app
from family_cinema.models import EpisodeRef, TitleRef
from family_cinema.providers.mock import GRANT, Listing
from family_cinema.settings import SettingRecord
from test_availability import Clock
from test_catalogue import fixture

BASE = "/api/settings/providers"
SUPERVISOR = ("172.30.32.2", 12345)
MOVIE = {"id": 41, "kind": "movie"}
EPISODE = {"id": 41, "kind": "tv", "season": 0, "episode": 1}


def transport(request):
    path = request.url.path
    if path.endswith("/watch/providers"):
        return httpx.Response(404)
    if path in ("/3/movie/41", "/3/tv/41"):
        return httpx.Response(200, json=fixture("tv_detail" if "/tv/" in path else "movie_detail"))
    if path == "/3/movie/42":
        return httpx.Response(200, json={**fixture("movie_detail"), **fixture("movies")["results"][1]})
    if path == "/3/movie/43":
        return httpx.Response(200, json={**fixture("movie_detail"), "id": 43, "release_date": ""})
    if path == "/3/movie/10378":
        return httpx.Response(200, json={**fixture("movie_detail"), "id": 10378,
                                        "title": "Big Buck Bunny", "release_date": "2008-04-10"})
    raise AssertionError(path)


def observation(client, ref, *, refresh=False):
    response = (client.post("/api/availability/refresh", json=ref) if refresh
                else client.get("/api/availability", params=ref))
    response.raise_for_status()
    return next(r for r in response.json() if r["provider"] == "mock")


@pytest.fixture
def admin_app(settings):
    clock = Clock()
    app = create_app(settings.model_copy(update={"ingress_only": True}),
                     availability_clock=clock, tmdb_transport=httpx.MockTransport(transport))
    return app, clock


def test_direct_and_spoofed_clients_cannot_manage_connections(client, admin_app):
    spoofed = {"X-Forwarded-For": SUPERVISOR[0], "X-Remote-User-Id": "admin", "X-Admin": "true"}
    assert client.get(BASE, headers=spoofed).json()[0]["can_manage"] is False
    for action in ("connect", "disconnect"):
        assert client.post(f"{BASE}/mock/{action}", headers=spoofed).status_code == 403
    with TestClient(admin_app[0]) as production:
        assert production.get(BASE, headers=spoofed).status_code == 403
        assert production.post(f"{BASE}/mock/connect", headers=spoofed).status_code == 403


def test_mock_grant_lifecycle_survives_restart_and_rejects_credentials(admin_app, caplog):
    caplog.set_level(logging.DEBUG, logger="family_cinema")
    app, clock = admin_app
    with ingress_client(app, client=SUPERVISOR) as client:
        public = {"id": "mock", "name": "Demo provider", "status": "disconnected", "can_manage": True}
        assert client.get(BASE).json() == [public]
        secret = "sample-must-never-be-returned"
        for invalid in ({"json": {"key": secret}}, {"params": {"key": secret}}):
            response = client.post(f"{BASE}/mock/connect", **invalid)
            assert response.status_code == 422 and secret not in response.text
        assert client.get(BASE).json() == [public]
        assert client.post(f"{BASE}/flixtor/connect").status_code == 404
        assert client.post(f"{BASE}/mock/connect").json() == {**public, "status": "connected"}
        # The test HTTP client logs its own outgoing URL. Inspect the server records.
        assert all(secret not in record.getMessage() for record in caplog.records if record.name != "httpx")
    with ingress_client(app, client=SUPERVISOR) as client:
        assert client.get(BASE).json()[0]["status"] == "connected"
        clock.now += timedelta(days=1)
        assert client.get(BASE).json()[0]["status"] == "reauthorization_required"
        assert observation(client, MOVIE)["status"] == "auth_required"
        assert client.post(f"{BASE}/mock/connect").json()["status"] == "connected"
        assert client.post(f"{BASE}/mock/disconnect").json() == public
        assert client.post(f"{BASE}/mock/disconnect").json() == public


def test_malformed_grant_requires_reauthorization(admin_app):
    app, _ = admin_app
    with ingress_client(app, client=SUPERVISOR) as client:
        with app.state.session_factory() as session:
            session.add(SettingRecord(name=GRANT, value="invalid date"))
            session.commit()
        assert client.get(BASE).json()[0]["status"] == "reauthorization_required"
        assert observation(client, MOVIE, refresh=True)["status"] == "auth_required"
        assert client.post(f"{BASE}/mock/connect").json()["status"] == "connected"


def test_missing_year_never_authorizes_a_title_only_match(admin_app):
    app, _ = admin_app
    with ingress_client(app, client=SUPERVISOR) as client:
        client.post(f"{BASE}/mock/connect").raise_for_status()
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture"}).raise_for_status()
        client.get("/api/titles/movie/43").raise_for_status()
        selection = {**MOVIE, "id": 43}
        demo = app.state.connected_providers["mock"]
        assert observation(client, selection, refresh=True)["status"] == "unknown"
        demo.listings += (Listing("movie", "Shared Name", 2020),)
        result = observation(client, selection, refresh=True)
        assert result["status"] == "ambiguous" and result["source_id"] is None
        assert demo.authorized_name(TitleRef(kind="movie", tmdb_id=43)) is None


def test_exact_movies_and_episodes_cache_and_revalidate_entitlement(admin_app):
    app, clock = admin_app
    with ingress_client(app, client=SUPERVISOR) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture"}).is_success
        ref = TitleRef(kind="movie", tmdb_id=41)
        demo = app.state.connected_providers["mock"]
        assert observation(client, MOVIE, refresh=True)["status"] == "auth_required"
        assert client.post(f"{BASE}/mock/connect").is_success
        assert observation(client, MOVIE, refresh=True)["status"] == "unknown"
        assert demo.authorized_name(ref) is None
        for kind, tmdb_id in (("movie", 41), ("movie", 42), ("movie", 10378), ("tv", 41)):
            assert client.get(f"/api/titles/{kind}/{tmdb_id}").is_success
        assert observation(client, MOVIE)["status"] == "unknown"
        movie = observation(client, MOVIE, refresh=True)
        assert (movie["status"], movie["scope"], movie["source_id"]) == ("available", "title", "mock")
        assert "synthetic" in movie["attribution"]["notice"]
        assert observation(client, MOVIE) == movie
        assert observation(client, {**MOVIE, "region": "GB"})["status"] == "not_checked"
        assert demo.authorized_name(ref) == "Family Cinema demo.mp4"
        assert observation(client, {**MOVIE, "id": 42}, refresh=True)["status"] == "unavailable"
        assert observation(client, {**MOVIE, "id": 10378}, refresh=True)["status"] == "available"
        assert observation(client, {"kind": "tv", "id": 41}, refresh=True)["status"] == "unknown"
        ep = observation(client, EPISODE, refresh=True)
        assert (ep["status"], ep["scope"], ep["source_id"]) == ("available", "episode", "mock")
        assert demo.authorized_name(EpisodeRef.model_validate(ep["ref"])) == "Family Cinema demo.mp4"
        assert observation(client, {**EPISODE, "season": 1}, refresh=True)["source_id"] is None
        assert observation(client, {**EPISODE, "episode": 2}, refresh=True)["source_id"] is None
        assert client.patch("/api/settings", json={"availability_cache_hours": 1}).is_success
        clock.now += timedelta(hours=1)
        expired = observation(client, MOVIE)
        assert expired["status"] == "stale" and expired["source_id"] is None
        demo.listings += (Listing("movie", "Shared Name", 2001),)
        assert demo.authorized_name(ref) is None
        ambiguous = observation(client, MOVIE, refresh=True)
        assert ambiguous["status"] == "ambiguous" and ambiguous["source_id"] is None
        client.post(f"{BASE}/mock/disconnect").raise_for_status()
        assert observation(client, EPISODE)["status"] == "auth_required"
        assert demo.authorized_name(EpisodeRef.model_validate(ep["ref"])) is None
        client.post(f"{BASE}/mock/connect").raise_for_status()
        assert observation(client, EPISODE)["status"] == "not_checked"
