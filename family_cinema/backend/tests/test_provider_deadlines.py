import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
from fastapi.testclient import TestClient
from ingress_identity import ingress_client

from family_cinema import availability
from family_cinema.main import create_app
from family_cinema.providers import budget, screenwise
from test_availability import Feed, MOVIE, read, refresh, tmdb
from test_catalogue import fixture
from test_ratings import omdb_fixture


def test_filtered_catalogue_shares_deadline_across_titles_and_sources(settings, monkeypatch):
    clock = 0
    calls = []
    monkeypatch.setattr(budget, "monotonic", lambda: clock)

    def upstream(request):
        nonlocal clock
        path = request.url.path
        calls.append((path, request.extensions["timeout"]["read"]))
        if request.url.host == "www.omdbapi.com":
            clock += 6
            return omdb_fixture(request)
        if path == "/3/discover/movie":
            clock += 4
            page = fixture("movies")
            page["results"].append({**page["results"][1], "id": 43})
            return httpx.Response(200, json=page)
        clock += 5
        return httpx.Response(200, json={**fixture("movie_detail"), "id": int(path.split("/")[-1])})

    transport = httpx.MockTransport(upstream)
    with TestClient(create_app(settings, tmdb_transport=transport, omdb_transport=transport)) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb"})
        client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-omdb"})
        response = client.get("/api/catalogue", params={"min_rating": 8, "page": 2})
        assert response.is_success, response.text
        page = response.json()
        assert [title["ref"]["tmdb_id"] for title in page["items"]] == [41]
        assert any("timed out" in line for line in page["limitations"])
        assert calls == [("/3/discover/movie", 10), ("/3/movie/41", 10), ("/", 10), ("/3/movie/42", 5)]
        assert client.get("/api/titles/movie/42").is_success
        assert calls[-1] == ("/3/movie/42", 10)


def test_content_filters_respect_provider_deadline_and_keep_checked_matches(settings, monkeypatch):
    clock = 0
    calls = []
    monkeypatch.setattr(budget, "monotonic", lambda: clock)

    def upstream(request):
        nonlocal clock
        path = request.url.path
        calls.append(path)
        if path == "/3/certification/movie/list":
            clock += 4
            return httpx.Response(200, json={"certifications": {}})
        if path == "/3/search/movie":
            clock += 7
            return httpx.Response(200, json=fixture("movies"))
        if path == "/3/movie/41":
            clock += 6
            movie = fixture("movie_detail")
            movie["release_dates"] = {"results": [{"iso_3166_1": "IS", "release_dates": [
                {"type": 3, "certification": "12"},
            ]}]}
            return httpx.Response(200, json=movie)
        assert path == "/3/movie/42"
        assert request.extensions["timeout"]["read"] == 3
        clock += 4
        return httpx.Response(200, json={**fixture("movie_detail"), "id": 42})

    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(upstream))) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb"})
        response = client.get("/api/catalogue", params={"page": 2, "q": "Shared Name", "max_certification": "12"})
        assert response.is_success, response.text
        assert [item["ref"]["tmdb_id"] for item in response.json()["items"]] == [41]
        assert any("incomplete" in line for line in response.json()["limitations"])
        assert calls == ["/3/certification/movie/list", "/3/search/movie", "/3/movie/41", "/3/movie/42"]


def test_slow_stream_is_closed_and_incomplete_title_is_not_cached(settings, monkeypatch):
    clock = 0
    closed = Event()
    monkeypatch.setattr(budget, "monotonic", lambda: clock)

    class Trickle(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal clock
            for _ in range(10):
                clock += 6
                yield b" "

        def close(self):
            closed.set()

    def upstream(request):
        if closed.is_set():
            return httpx.Response(200, json=fixture("movie_detail"))
        return httpx.Response(200, stream=Trickle())

    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(upstream))) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb"})
        assert client.get("/api/titles/movie/41").status_code == 502
        assert closed.is_set() and clock == 24
        assert client.get("/api/titles/movie/41").is_success


def test_availability_busy_refresh_reuses_observation_without_overwriting_owner(settings, monkeypatch):
    monkeypatch.setattr(availability, "QUEUE_SECONDS", .04)
    feed = Feed()
    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(feed))) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"})
        cached = tmdb(refresh(client))
        assert cached["status"] == "available"
        feed.entered.clear()
        feed.release.clear()
        with ThreadPoolExecutor() as pool:
            owner = pool.submit(refresh, client)
            try:
                assert feed.entered.wait(3)
                same_key = tmdb(refresh(client))
                other_key = tmdb(refresh(client, {**MOVIE, "id": 12}))
                assert same_key["status"] == "stale" and same_key["checked_at"] == cached["checked_at"]
                assert other_key["status"] == "error"
                assert same_key["last_error"] == other_key["last_error"] == "provider_timeout"
                assert tmdb(read(client)) == cached
                assert tmdb(read(client, {**MOVIE, "id": 12}))["status"] == "not_checked"
                assert len(feed.paths) == 2
            finally:
                feed.release.set()
            assert tmdb(owner.result(3))["status"] == "available"
        assert tmdb(refresh(client))["status"] == "available"


def test_screenwise_cache_access_and_cold_fallback_while_busy(settings, monkeypatch):
    monkeypatch.setattr(screenwise, "QUEUE_SECONDS", .02)
    movie = fixture("movie_detail")
    media = {"slug": "demo", "title": movie["title"], "releaseYear": int(movie["release_date"][:4]), "type": "movie"}
    calls = []

    def upstream(request):
        calls.append(request.url.path)
        if request.url.host == "api.themoviedb.org":
            return httpx.Response(200, json={**movie, "id": int(request.url.path.split("/")[-1])})
        data = ({"results": [{"matchType": "external_id", "media": media}]}
                if request.url.path.endswith("/search") else {**media, "wise": {"overall": 73}})
        return httpx.Response(200, headers={"cache-control": "max-age=600"}, json=data)

    transport = httpx.MockTransport(upstream)
    app = create_app(settings, tmdb_transport=transport, screenwise_transport=transport)
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb"})
        endpoint = "/api/titles/movie/{}/screenwise"
        cached = client.get(endpoint.format(41)).json()
        assert cached["wise_score"] == 73
        with app.state.screenwise.lock:
            assert client.get(endpoint.format(41)).json() == cached
            assert client.get(endpoint.format(42)).json() is None
        assert calls.count("/api/v1/media/search") == 1
        assert client.get(endpoint.format(42)).json()["wise_score"] == 73


def test_busy_connection_is_rejected_without_mutation_or_event_loop_blocking(settings, monkeypatch):
    monkeypatch.setattr(availability, "QUEUE_SECONDS", .05)
    app = create_app(settings.model_copy(update={"ingress_only": True}))
    with ingress_client(app, client=("172.30.32.2", 12345)) as client:
        coordinator = app.state.availability_coordinator
        lock = coordinator.provider_lock
        thread_calls = []

        def checked_lock(*args):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                thread_calls.append("worker")
            else:
                thread_calls.append("event loop")
            return lock(*args)

        with lock("mock", budget.ProviderBudget()):
            monkeypatch.setattr(coordinator, "provider_lock", checked_lock)
            response = client.post("/api/settings/providers/mock/connect")
            assert response.status_code == 503
            assert client.get("/api/settings/providers").json()[0]["status"] == "disconnected"
        assert thread_calls == ["worker"]
        assert client.post("/api/settings/providers/mock/connect").json()["status"] == "connected"
