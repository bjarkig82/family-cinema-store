"""Exercise the ratings routes with a private snapshot populated from synthetic TSV."""
import gzip
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from ingress_identity import ingress_client
from sqlalchemy import select

from family_cinema.main import create_app
from family_cinema.models import RatingCacheRecord
from test_catalogue import fixture
from test_ratings import omdb_fixture

MOVIE = "/api/titles/movie/41"
EPISODE = "/api/titles/tv/41/seasons/0/episodes/1/ratings"
CACHE = "/api/settings/imdb-cache"
HEADERS = {"X-Family-Cinema-IMDb": "1"}


@pytest.fixture
def lookup_client(settings, monkeypatch):
    calls = {"dataset": [], "tmdb": [], "omdb": []}
    episode = {**fixture("season")["episodes"][0], "external_ids": {"imdb_id": "tt0000501"}}

    def dataset(request):
        calls["dataset"].append(str(request.url))
        data = b"tconst\taverageRating\tnumVotes\ntt0000041\t9.1\t246801\ntt0000501\t7.9\t1357\n"
        return httpx.Response(200, stream=httpx.ByteStream(gzip.compress(data)))

    def tmdb(request):
        path = request.url.path
        calls["tmdb"].append(path)
        if path == "/3/discover/movie":
            payload = fixture("movies")
        elif path == "/3/movie/41":
            payload = fixture("movie_detail")
        elif path == "/3/tv/41/season/0/episode/1":
            assert request.url.params["append_to_response"] == "external_ids"
            payload = episode
        else:
            return httpx.Response(404)
        return httpx.Response(200, json=payload)

    def omdb(request):
        calls["omdb"].append(request.url.params["i"])
        return omdb_fixture(request)

    monkeypatch.setattr("family_cinema.providers.imdb_snapshot.MIN_ROWS", 2)
    app = create_app(settings.model_copy(update={"ingress_only": True}),
                     tmdb_transport=httpx.MockTransport(tmdb), omdb_transport=httpx.MockTransport(omdb),
                     imdb_transport=httpx.MockTransport(dataset))
    with ingress_client(app, client=("172.30.32.2", 12345)) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).raise_for_status()
        yield client, calls, episode


def enable(client):
    client.post(CACHE + "/enable", headers=HEADERS).raise_for_status()
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        status = client.get(CACHE).json()
        if status["status"] == "ready":
            return status
        assert status["status"] != "error", status
        time.sleep(.02)
    pytest.fail("Synthetic IMDb snapshot was not published")


def own_score(ratings):
    return next(r for r in ratings if r["kind"] == "user" and r["status"] == "known")


def test_priority_provenance_cache_isolation_and_fallback(lookup_client):
    client, calls, _ = lookup_client
    assert own_score(client.get(MOVIE + "/ratings").json())["source"] == "tmdb"
    assert not calls["dataset"]
    client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-omdb"}).raise_for_status()
    omdb = own_score(client.get(MOVIE + "/ratings").json())
    assert omdb["value"] == 8.3 and "via OMDb" in omdb["attribution"]
    assert calls["omdb"] == ["tt0000041"]
    published = enable(client)
    local = own_score(client.get(MOVIE + "/ratings").json())
    assert (local["source"], local["value"], local["count"], local["provenance"]) == (
        "imdb", 9.1, 246801, "imdb_dataset")
    assert local["stale"] is False and local["fetched_at"] == published["updated_at"]
    assert calls["omdb"] == ["tt0000041"]
    client.app.state.imdb_cache.clock = lambda: datetime.now(UTC) + timedelta(days=3)
    assert own_score(client.get(MOVIE + "/ratings").json())["stale"] is True
    with client.app.state.session_factory() as session:
        for payload in session.scalars(select(RatingCacheRecord.payload)):
            assert "imdb_dataset" not in payload and "246801" not in payload
    exported = client.post("/api/state-transfer/export", headers={"X-Family-Cinema-Transfer": "1"})
    exported.raise_for_status()
    assert "246801" not in exported.text and "imdb_dataset" not in exported.text
    client.post(CACHE + "/disable", headers=HEADERS).raise_for_status()
    assert own_score(client.get(MOVIE + "/ratings").json()) == omdb


def test_discovery_uses_known_ids_without_fanout_or_tmdb_score_substitution(lookup_client):
    client, calls, _ = lookup_client
    enable(client)
    client.get(MOVIE).raise_for_status()
    calls["tmdb"].clear()
    page = client.get("/api/catalogue", params={"page": 2, "min_rating": 9, "rating_source": "imdb"})
    page.raise_for_status()
    assert [item["ref"]["tmdb_id"] for item in page.json()["items"]] == [41]
    assert calls["tmdb"] == ["/3/discover/movie"] and calls["omdb"] == []
    assert len(calls["dataset"]) == 1


def test_discovery_prefers_dataset_after_existing_omdb_enrichment_resolves_id(lookup_client):
    client, calls, _ = lookup_client
    enable(client)
    client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-omdb"}).raise_for_status()
    # OMDb would return 8.3 for movie 41. The title has not been opened yet.
    page = client.get("/api/catalogue", params={"page": 2, "min_rating": 9})
    page.raise_for_status()
    assert [item["ref"]["tmdb_id"] for item in page.json()["items"]] == [41]
    assert calls["tmdb"].count("/3/movie/41") == 1 and len(calls["dataset"]) == 1


def test_episode_selection_uses_exact_episode_identifiers(lookup_client):
    client, calls, episode = lookup_client
    enable(client)
    score = own_score(client.get(EPISODE).json())
    assert score["source_url"] == "https://www.imdb.com/title/tt0000501/"
    assert score["value"] == 7.9 and score["count"] == 1357
    assert own_score(client.post(EPISODE + "/refresh").json()) == score
    client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-omdb"}).raise_for_status()
    episode["external_ids"] = {"imdb_id": "tt0000502"}
    omdb = own_score(client.get(EPISODE).json())
    assert omdb["source_url"].endswith("/tt0000502/") and "via OMDb" in omdb["attribution"]
    episode["external_ids"] = {}
    fallback = own_score(client.get(EPISODE).json())
    assert fallback["source"] == "tmdb" and fallback["value"] == episode["vote_average"]
    episode["show_id"] = 42
    assert not any(r["status"] == "known" for r in client.get(EPISODE).json())
    assert calls["omdb"] == ["tt0000502"] and "/3/tv/41" not in calls["tmdb"]
