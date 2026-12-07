from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient

from family_cinema.main import create_app


MOVIE = {"kind": "movie", "id": 11}
EPISODE = {"kind": "tv", "id": 11, "season": 2, "episode": 3}
START = datetime(2026, 1, 1, tzinfo=UTC)


class Clock:
    now = START

    def __call__(self):
        return self.now


class Feed:
    def __init__(self):
        self.paths = []
        self.status = 200
        self.headers = {}
        self.entered = Event()
        self.release = Event()
        self.release.set()
        self.data = {
            "id": 11,
            "results": {
                "US": {
                    "link": "https://www.themoviedb.org/movie/11/watch?locale=US",
                    "flatrate": [
                        {"provider_id": 20, "provider_name": "Example TV", "logo_path": "/example.jpg", "display_priority": 1},
                        {"provider_id": 20, "provider_name": "Example TV", "logo_path": "/example.jpg", "display_priority": 1},
                    ],
                },
                "GB": {"link": "https://www.themoviedb.org/movie/11/watch?locale=GB", "rent": []},
            },
        }

    def __call__(self, request):
        assert request.url.host == "api.themoviedb.org"
        assert request.headers["Authorization"] == "Bearer fixture-token"
        self.paths.append(request.url.path)
        self.entered.set()
        assert self.release.wait(5)
        return httpx.Response(self.status, headers=self.headers, json=self.data)


@pytest.fixture
def availability(settings):
    clock = Clock()
    feed = Feed()
    app = create_app(settings, tmdb_transport=httpx.MockTransport(feed), availability_clock=clock)
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).status_code == 200
        yield client, clock, feed


def read(client, ref=MOVIE):
    response = client.get("/api/availability", params=ref)
    assert response.status_code == 200, response.text
    return response.json()


def refresh(client, ref=MOVIE):
    response = client.post("/api/availability/refresh", json=ref)
    assert response.status_code == 200, response.text
    return response.json()


def tmdb(records):
    return next(record for record in records if record["provider"] == "tmdb")


def test_not_checked_and_provider_reported_unavailable_are_distinct(availability):
    client, _, feed = availability
    assert tmdb(read(client))["status"] == "not_checked"
    assert feed.paths == []
    record = tmdb(refresh(client, {**MOVIE, "region": "GB"}))
    assert record["status"] == "unavailable"
    assert record["offers"] == []
    assert record["checked_at"] is not None
    assert tmdb(read(client))["status"] == "not_checked"


def test_unconfigured_and_unsupported_providers_have_no_false_result(client):
    records = read(client)
    assert tmdb(records)["status"] == "not_configured"
    flixtor = next(r for r in records if r["provider"] == "flixtor")
    assert flixtor["status"] == "unsupported"
    assert flixtor["link"] is None and flixtor["checked_at"] is None
    assert flixtor["offers"] == [] and flixtor["qualities"] is None


def test_manual_refresh_bypasses_fresh_cache_and_unknown_quality_is_null(availability):
    client, clock, feed = availability
    first = tmdb(refresh(client))
    assert first["status"] == "available"
    assert first["qualities"] is None
    assert len(first["offers"]) == 1
    assert first["offers"][0]["name"] == "Example TV"
    assert first["scope"] == "title"
    assert "JustWatch" in first["attribution"]["notice"]
    assert first["link"] == "https://www.themoviedb.org/movie/11/watch?locale=US"
    assert first["checked_at"] == "2026-01-01T00:00:00Z"
    assert first["expires_at"] == "2026-01-02T00:00:00Z"
    assert tmdb(read(client)) == first
    assert len(feed.paths) == 1
    clock.now += timedelta(minutes=5)
    second = tmdb(refresh(client))
    assert len(feed.paths) == 2
    assert second["checked_at"] == "2026-01-01T00:05:00Z"


def test_expired_observation_is_stale_and_ttl_is_configurable(availability):
    client, clock, feed = availability
    refresh(client)
    clock.now += timedelta(hours=23, minutes=59)
    assert tmdb(read(client))["status"] == "available"
    clock.now += timedelta(minutes=1)
    stale = tmdb(read(client))
    assert stale["status"] == "stale"
    assert stale["observed_status"] == "available"
    assert len(feed.paths) == 1
    assert client.patch("/api/settings", json={"availability_cache_hours": 48}).status_code == 200
    assert tmdb(read(client))["status"] == "available"


def test_failed_refresh_retains_previous_success_and_sanitizes_errors(availability):
    client, clock, feed = availability
    first = tmdb(refresh(client))
    clock.now += timedelta(minutes=5)
    feed.status = 500
    feed.data = {"error": "fixture-token private provider response"}
    failed = tmdb(refresh(client))
    assert failed["status"] == "stale"
    assert failed["last_error"] == "provider_error"
    assert failed["checked_at"] == first["checked_at"]
    assert failed["offers"] == first["offers"]
    assert failed["observed_status"] == "available"
    assert failed == tmdb(read(client))
    assert "fixture-token" not in str(failed)
    isolated = tmdb(refresh(client, {**MOVIE, "id": 12}))
    assert isolated["status"] == "error" and isolated["checked_at"] is None


def test_episode_scope_and_market_cache_never_infer_exact_availability(availability):
    client, _, feed = availability
    feed.data["results"]["US"]["link"] = "https://www.themoviedb.org/tv/11/season/2/watch?locale=US"
    record = tmdb(refresh(client, EPISODE))
    assert feed.paths == ["/3/tv/11/season/2/watch/providers"]
    assert record["scope"] == "season"
    assert record["status"] == "unknown"
    assert record["offers"][0]["name"] == "Example TV"
    assert record["ref"]["episode"] == 3
    assert tmdb(read(client, {**EPISODE, "episode": 4}))["status"] == "not_checked"
    assert tmdb(read(client, {**EPISODE, "region": "GB"}))["status"] == "not_checked"
    assert tmdb(read(client, {"kind": "tv", "id": 11}))["status"] == "not_checked"
    assert tmdb(read(client))["status"] == "not_checked"


def test_missing_country_data_not_unavailable_and_unsafe_link_discarded(availability):
    client, _, feed = availability
    record = tmdb(refresh(client, {**MOVIE, "region": "FR"}))
    assert record["status"] == "unknown" and record["link"] is None
    feed.data["results"]["US"]["link"] = "https://www.themoviedb.org.evil.example/movie/11/watch"
    assert tmdb(refresh(client))["link"] is None


def test_provider_rate_limit_is_respected_across_keys_and_restarts(settings):
    clock, feed = Clock(), Feed()
    feed.status = 429
    feed.headers = {"Retry-After": "120"}
    def app():
        return create_app(settings, tmdb_transport=httpx.MockTransport(feed), availability_clock=clock)
    with TestClient(app()) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"})
        assert tmdb(refresh(client))["last_error"] == "provider_rate_limited"
        assert len(feed.paths) == 1
    with TestClient(app()) as client:
        assert tmdb(refresh(client, {**MOVIE, "region": "GB"}))["last_error"] == "provider_rate_limited"
        assert len(feed.paths) == 1
        clock.now += timedelta(seconds=119)
        refresh(client)
        assert len(feed.paths) == 1
        clock.now += timedelta(seconds=1)
        feed.status = 200
        assert tmdb(refresh(client))["status"] == "available"
        assert len(feed.paths) == 2


def test_concurrent_forced_requests_share_one_inflight_check(availability):
    client, _, feed = availability
    feed.release.clear()
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(refresh, client)
        assert feed.entered.wait(5)
        second = executor.submit(refresh, client)
        # Wait for the second request to reach the coordinator, not just the executor.
        coordinator = client.app.state.availability_coordinator
        with coordinator.condition:
            assert coordinator.condition.wait_for(lambda: coordinator.waiters == 1, timeout=5)
        feed.release.set()
        assert first.result(timeout=5) == second.result(timeout=5)
    assert len(feed.paths) == 1


def test_successful_cache_persists_across_restart_and_default_region(settings):
    clock, feed = Clock(), Feed()
    def app():
        return create_app(settings, tmdb_transport=httpx.MockTransport(feed), availability_clock=clock)
    with TestClient(app()) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"})
        client.patch("/api/settings", json={"region": "GB"})
        before = tmdb(refresh(client))
        assert before["region"] == "GB"
    with TestClient(app()) as client:
        assert tmdb(read(client)) == before
        assert len(feed.paths) == 1


@pytest.mark.parametrize("ref", [
    {"kind": "movie", "id": 0},
    {"kind": "movie", "id": 11, "season": 1, "episode": 1},
    {"kind": "tv", "id": 11, "season": 1},
    {"kind": "tv", "id": 11, "episode": 1},
    {"kind": "tv", "id": 11, "season": 0, "episode": 0},
    {"kind": "tv", "id": 11, "region": "usa"},
])
def test_invalid_references_are_rejected(client, ref):
    assert client.get("/api/availability", params=ref).status_code == 422
    assert client.post("/api/availability/refresh", json=ref).status_code == 422


def test_series_scope_and_malformed_or_missing_data_remain_truthful(availability):
    client, _, feed = availability
    feed.data["results"]["US"]["link"] = "https://www.themoviedb.org/tv/11/watch?locale=US"
    series = {"kind": "tv", "id": 11}
    valid = tmdb(refresh(client, series))
    assert feed.paths == ["/3/tv/11/watch/providers"]
    assert valid["scope"] == "series" and valid["status"] == "available"
    feed.data["results"]["US"] = {"link": "https://www.themoviedb.org/tv/11/watch?locale=US"}
    assert tmdb(refresh(client, series))["status"] == "unknown"
    feed.data = {"id": 999, "results": {}}
    invalid = tmdb(refresh(client, series))
    assert invalid["status"] == "stale" and invalid["last_error"] == "provider_error"
    assert invalid["observed_status"] == "unknown"


@pytest.mark.parametrize("status,error", [(401, "provider_unauthorized"), (404, "provider_not_found")])
def test_provider_errors_never_mean_unavailable(availability, status, error):
    client, _, feed = availability
    feed.status = status
    record = tmdb(refresh(client))
    assert record["status"] == "error" and record["last_error"] == error
    assert record["checked_at"] is None


def test_refresh_rejects_boolean_id(client):
    assert client.post("/api/availability/refresh", json={"kind": "movie", "id": True}).status_code == 422


def test_retry_after_http_date(availability):
    client, clock, feed = availability
    feed.status = 429
    feed.headers = {"Retry-After": "Thu, 01 Jan 2026 00:02:00 GMT"}
    limited = tmdb(refresh(client))
    assert limited["retry_after"] == "2026-01-01T00:02:00Z"
    clock.now += timedelta(seconds=119)
    refresh(client)
    assert len(feed.paths) == 1
    clock.now += timedelta(seconds=1)
    feed.status = 200
    assert tmdb(refresh(client))["status"] == "available"
    assert len(feed.paths) == 2
