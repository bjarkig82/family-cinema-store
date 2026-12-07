import time

import httpx
from fastapi.testclient import TestClient

from family_cinema.main import create_app
from test_catalogue import fixture
from test_ratings import omdb_fixture


def tmdb_reply(request):
    movie = fixture("movie_detail")
    movie["release_dates"] = {"results": [
        {"iso_3166_1": "IS", "release_dates": [{"type": 3, "certification": "12", "release_date": "2001-05-01T00:00:00.000Z"}]},
    ]}
    return httpx.Response(200, json=movie)


def test_default_classification_prefers_region_then_omdb(settings):
    def omdb_reply(request):
        return httpx.Response(200, json={**omdb_fixture(request).json(), "Rated": "PG-13"})

    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(tmdb_reply),
                               omdb_transport=httpx.MockTransport(omdb_reply))) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb"})
        client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-omdb"})
        client.patch("/api/settings", json={"region": "IS"})
        ratings = client.get("/api/titles/movie/41/ratings").json()
        badge, = (rating for rating in ratings if rating["kind"] == "classification")
        assert (badge["source"], badge["certification"], badge["region"]) == ("tmdb", "12", "IS")
        client.patch("/api/settings", json={"region": "GB"})
        ratings = client.get("/api/titles/movie/41/ratings").json()
        badge, = (rating for rating in ratings if rating["kind"] == "classification")
        assert (badge["source"], badge["certification"], badge["region"]) == ("omdb", "PG-13", None)


def test_screenwise_checks_identity_and_reuses_fresh_answer(settings):
    movie = fixture("movie_detail")
    year = int(movie["release_date"][:4])
    matched = {"slug": "shared-name-movie", "title": movie["title"], "type": "movie", "releaseYear": year}
    calls = []

    def screenwise_reply(request):
        calls.append(request.url.path)
        assert "authorization" not in request.headers
        if request.url.path.endswith("/search"):
            return httpx.Response(200, json={"results": [
                {"matchType": "external_id", "media": {**matched, "slug": "wrong-movie", "releaseYear": year + 10}},
                {"matchType": "external_id", "media": matched},
            ]})
        assert request.url.path.endswith("/shared-name-movie")
        return httpx.Response(200, headers={"Cache-Control": "private, max-age=60"}, json={
            **matched, "ageRange": {"low": 6, "high": 11}, "wise": {"overall": 85},
        })

    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(tmdb_reply),
                               screenwise_transport=httpx.MockTransport(screenwise_reply))) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb"})
        assert client.get("/api/titles/movie/41/ratings").is_success
        assert calls == []
        url = "/api/titles/movie/41/screenwise"
        result = client.get(url).json()
        assert (result["age_low"], result["age_high"], result["wise_score"]) == (6, 11, 85)
        assert result["source_url"] == "https://screenwiseapp.com/media/shared-name-movie"
        assert result["fetched_at"]
        assert client.get(url).json() == result
        assert len(calls) == 2


def test_common_sense_key_sync_and_removal(settings):
    movie = fixture("movie_detail")
    requests = []

    def common_sense_reply(request):
        assert request.headers["x-api-key"] == "fixture-partner"
        requests.append(request.url.params["mediaType"])
        movies = [{
            "id": "8310c211-1196-43bc-9081-a8e9954443ca", "updated": 1765400000,
            "url": "https://www.commonsensemedia.org/movie-reviews/shared-name",
            "title": movie["title"], "mediaType": "movie", "ageRating": 8,
            "product": {"references": [{"type": "IMDb", "value": "tt0000041"}]},
            "stats": {"ageRating": {"avg": {"adult": 9.4, "child": 7}}, "reviewCount": {"count": {"adult": 3, "child": 1}}},
        }]
        return httpx.Response(200, json={"data": movies if requests[-1] == "movie" else [],
                                        "pagination": {"nextPage": None}})

    app = create_app(settings.model_copy(update={"ingress_only": True}), tmdb_transport=httpx.MockTransport(tmdb_reply),
                     common_sense_transport=httpx.MockTransport(common_sense_reply))
    with TestClient(app, client=("172.30.32.2", 12345)) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb"})
        assert client.put("/api/settings/provider-keys/common_sense_media", json={"key": "fixture-partner"}).is_success
        for _ in range(150):
            state = client.get("/api/settings").json()
            if state["common_sense_media"]["status"] == "ready":
                break
            time.sleep(.02)
        assert state["common_sense_media"]["last_synced_at"]
        assert "fixture-partner" not in str(state)
        assert set(requests) == {"movie", "tv"}
        result = client.post("/api/settings/common_sense_media/test", headers={"X-Family-Cinema-Check": "1"})
        assert result.json()["status"] == "connected"
        ratings = client.get("/api/titles/movie/41/ratings").json()
        rating, = (entry for entry in ratings if entry["source"] == "common_sense_media")
        assert (rating["recommended_age"], rating["parents_age"], rating["kids_age"]) == (8, 9.4, 7)
        assert (rating["parents_count"], rating["kids_count"]) == (3, 1)
        client.put("/api/settings/provider-keys/common_sense_media", json={"key": ""})
        ratings = client.get("/api/titles/movie/41/ratings").json()
        assert next(entry for entry in ratings if entry["source"] == "common_sense_media")["status"] == "not_configured"


def test_screenwise_expiry_and_cooldown(settings, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from family_cinema.models import RatingCacheRecord
    from family_cinema.providers import screenwise

    kind = "movie"
    movie = fixture("movie_detail")
    title = {"slug": "shared-name-movie", "title": movie["title"], "type": kind,
             "releaseYear": int(movie["release_date"][:4])}
    calls = []
    capped = False

    def upstream(request):
        calls.append(request.url.path)
        if capped:
            return httpx.Response(429, headers={"Retry-After": "2"})
        payload = ({"results": [{"matchType": "external_id", "media": title}]}
                   if request.url.path.endswith("/search") else {**title, "wise": {"overall": 75}})
        return httpx.Response(200, json=payload, headers={"Cache-Control": "private, max-age=60"})

    app = create_app(settings, tmdb_transport=httpx.MockTransport(tmdb_reply),
                     screenwise_transport=httpx.MockTransport(upstream))
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb"})
        endpoint = "/api/titles/movie/41/screenwise"
        assert client.get(endpoint).json()["wise_score"] == 75
        with app.state.session_factory() as session:
            record = session.get(RatingCacheRecord, ("screenwise", "movie:41"))
            record.fetched_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=61)
            session.commit()

        clock = 1000
        monkeypatch.setattr(screenwise, "monotonic", lambda: clock)
        capped = True
        assert client.get(endpoint).json() is None
        assert client.get(endpoint).json() is None
        assert len(calls) == 3
        capped = False
        clock += 3
        assert client.get(endpoint).json()["wise_score"] == 75
        assert len(calls) == 5


def test_common_sense_incremental_restart_and_transient_error(settings):
    import asyncio
    from datetime import UTC, datetime
    import json

    from pydantic import SecretStr
    from family_cinema.db import create_database, make_session_factory, migrate
    from family_cinema.providers.commonsense import CommonSenseSync, ReviewRecord, SYNC_SETTING
    from family_cinema.settings import SettingRecord

    requests = []
    failing = False
    def upstream(request):
        requests.append(dict(request.url.params))
        if failing:
            return httpx.Response(503)
        kind = request.url.params["mediaType"]
        page = int(request.url.params["page"])
        if kind == "movie" and page == 0:
            review = {
                "id": "8310c211-1196-43bc-9081-a8e9954443ca", "updated": 1765400000,
                "url": "https://www.commonsensemedia.org/movie-reviews/shared-name",
                "title": "Shared Name", "mediaType": "movie",
                "stats": {"ageRating": {"avg": {"adult": 9}}, "reviewCount": {"count": {"adult": 3}}},
            }
            return httpx.Response(200, json={
                "data": [review], "pagination": {"nextPage": "/api/v3/reviews?mediaType=movie&page=1"},
            })
        return httpx.Response(200, json={"data": [], "pagination": {"nextPage": None}})

    engine = create_database(settings.data_dir)
    migrate(engine)
    sessions = make_session_factory(engine)
    try:
        async def run():
            worker = CommonSenseSync(sessions, httpx.MockTransport(upstream))
            with sessions() as session:
                worker.store_key(session, SecretStr("fixture-partner"))
            assert await worker.run_once() == 86400
            assert [(r["mediaType"], r["page"]) for r in requests] == [("movie", "0"), ("movie", "1"), ("tv", "0")]
            with sessions() as session:
                record = session.get(SettingRecord, SYNC_SETTING)
                state = json.loads(record.value)
                assert state["last_synced_at"] and not state["has_editorial_ages"]
                state["next_sync"] = datetime(2020, 1, 1, tzinfo=UTC).isoformat()
                record.value = json.dumps(state)
                session.commit()
            return state["last_synced_at"]

        stamped = asyncio.run(run())
        failing = True
        restarted = CommonSenseSync(sessions, httpx.MockTransport(upstream))
        assert asyncio.run(restarted.run_once()) == 900
        assert requests[-1]["since"] == "1765399999"
        with sessions() as session:
            state = json.loads(session.get(SettingRecord, SYNC_SETTING).value)
            assert state["status"] == "unavailable" and state["last_synced_at"] == stamped
            assert session.get(ReviewRecord, "8310c211-1196-43bc-9081-a8e9954443ca") is not None
    finally:
        engine.dispose()
