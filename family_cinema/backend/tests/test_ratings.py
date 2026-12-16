from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from ingress_identity import ingress_client
from pydantic import SecretStr

from family_cinema.main import create_app
from family_cinema.models import EpisodeRef, ExternalIds, Rating, RatingCacheRecord, TitleRef
from family_cinema.providers.omdb import OMDbLookup, OMDbIMDbAdapter, OMDbRottenTomatoesAdapter
from family_cinema.providers.rottentomatoes import RottenTomatoesAdapter
from family_cinema.providers.commonsense import CommonSenseAdapter
from test_catalogue import fixture

MOVIE = TitleRef(kind="movie", tmdb_id=41)
SERIES = TitleRef(kind="tv", tmdb_id=41)
IDS = ExternalIds(imdb_id="tt0000041")


def omdb_fixture(request):
    assert request.url.host == "www.omdbapi.com"
    assert request.url.params["apikey"] == "fixture-omdb"
    ident = request.url.params["i"]
    return httpx.Response(200, json={
        "Response": "True", "imdbID": ident, "Type": request.url.params["type"],
        "imdbRating": "8.3" if ident == "tt0000041" else "5.7",
        "imdbVotes": "125", "Ratings": [{"Source": "Rotten Tomatoes", "Value": "92%"}],
    })


def test_omdb_exact_id_and_shared_lookup():
    calls = []
    def handle(request):
        calls.append(request.url.params["i"])
        return omdb_fixture(request)
    lookup = OMDbLookup(SecretStr("fixture-omdb"), httpx.MockTransport(handle))
    adapter = OMDbIMDbAdapter(lookup)
    result, = adapter.get(MOVIE, IDS)
    assert (result.kind, result.value, result.scale, result.count, result.status) == ("user", 8.3, 10, 125, "known")
    assert result.source_url == "https://www.imdb.com/title/tt0000041/"
    assert "via OMDb" in result.attribution
    critic, audience = OMDbRottenTomatoesAdapter(lookup).get(MOVIE, IDS)
    assert critic.value == 92 and critic.scale == 100
    assert audience.status == "unknown" and audience.value is None
    assert calls == ["tt0000041"]
    with pytest.raises(ValueError):
        adapter.get(SERIES, ExternalIds())
    with pytest.raises(ValueError):
        adapter.get(EpisodeRef(series=SERIES, season=1, episode=1), ExternalIds())
    assert len(calls) == 1


def test_unconfigured_sources_are_separate_and_never_fabricated(client):
    ratings = client.get("/api/titles/movie/41/ratings").json()
    assert {(r["source"], r["kind"], r["status"]) for r in ratings} == {
        ("imdb", "user", "not_configured"),
        ("rotten_tomatoes", "critic", "not_configured"),
        ("rotten_tomatoes", "audience", "not_configured"),
        ("metacritic", "critic", "not_configured"),
        ("common_sense_media", "age_guidance", "not_configured"),
    }
    assert all(r["value"] is None and r["recommended_age"] is None and r["setup"] for r in ratings)
    assert all(r["source_url"] is None for r in ratings)


def supplied_ratings(ref, ids):
    return [
        Rating(source="rotten_tomatoes", kind="critic", value=92, scale=100, status="known",
               source_url="https://www.rottentomatoes.com/m/synthetic_fixture", attribution="Fixture attribution"),
        Rating(source="rotten_tomatoes", kind="audience", value=65, scale=100, status="known",
               source_url="https://www.rottentomatoes.com/m/synthetic_fixture", attribution="Fixture attribution"),
    ]


def supplied_age(ref, ids):
    return [Rating(source="common_sense_media", kind="age_guidance", recommended_age=12,
                   descriptors=["Fixture topic"], status="known",
                   source_url="https://www.commonsensemedia.org/movie-reviews/synthetic-fixture",
                   attribution="Fixture attribution")]


def test_independent_ratings_filters_and_persistence(settings, tmp_path):
    calls = []

    def handle(request):
        calls.append(request.url.path)
        if request.url.path == "/3/discover/movie":
            return httpx.Response(200, json=fixture("movies"))
        if request.url.path == "/3/movie/41":
            return httpx.Response(200, json=fixture("movie_detail"))
        return httpx.Response(404)

    rt = RottenTomatoesAdapter(lookup=supplied_ratings)
    age = CommonSenseAdapter(lookup=supplied_age)
    adapters = [OMDbIMDbAdapter(OMDbLookup(SecretStr("fixture-omdb"), httpx.MockTransport(omdb_fixture))), rt, age]
    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(handle), rating_adapters=adapters)) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb-token"})
        ratings = client.get("/api/titles/movie/41/ratings").json()
        assert [(r["source"], r["kind"], r["value"], r["recommended_age"]) for r in ratings] == [
            ("imdb", "user", 8.3, None),
            ("rotten_tomatoes", "critic", 92, None),
            ("rotten_tomatoes", "audience", 65, None),
            ("common_sense_media", "age_guidance", None, 12),
        ]
        for params, expected in [
            ({"min_rating": 8, "max_age": 12}, [41]),
            ({"min_rating": 90, "rating_source": "rotten_tomatoes_critic"}, [41, 42]),
            ({"min_rating": 90, "rating_source": "rotten_tomatoes_audience"}, []),
            ({"max_age": 11}, []),
        ]:
            page = client.get("/api/catalogue", params={"page": 2, **params}).json()
            assert [i["ref"]["tmdb_id"] for i in page["items"]] == expected
            assert page["total_results"] == 133
            assert any("unknown" in l.lower() and "unfiltered" in l.lower() for l in page["limitations"])
        assert calls.count("/3/movie/41") == 1

    def fail(*_):
        raise AssertionError("Cached source should not be called")

    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(fail), rating_adapters=[
        OMDbIMDbAdapter(OMDbLookup(SecretStr("fixture-omdb"), httpx.MockTransport(omdb_fixture))),
        RottenTomatoesAdapter(lookup=fail), CommonSenseAdapter(lookup=fail),
    ])) as client:
        assert client.get("/api/titles/movie/41/ratings").json() == ratings


def test_timeouts_stay_unknown_while_other_source_succeeds(settings):
    def timeout(*_):
        raise TimeoutError("private detail")
    with TestClient(create_app(settings, rating_adapters=[
        RottenTomatoesAdapter(lookup=timeout), CommonSenseAdapter(lookup=supplied_age),
    ])) as client:
        response = client.get("/api/titles/movie/41/ratings")
        assert response.status_code == 200
        assert "private detail" not in response.text
        assert [(r["kind"], r["status"]) for r in response.json()] == [
            ("critic", "unknown"), ("audience", "unknown"), ("age_guidance", "known"),
        ]


def test_one_request_for_both_scores_and_cache_survives_restart(settings):
    calls = []
    def handle(request):
        calls.append(request.url.path)
        return omdb_fixture(request)
    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(lambda _: httpx.Response(200, json=fixture("movie_detail"))),
                              omdb_transport=httpx.MockTransport(handle))) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb-token"})
        client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-omdb"})
        result = client.get("/api/titles/movie/41/ratings").json()
        assert [(r["kind"], r["status"], r["value"]) for r in result] == [
            ("user", "known", 8.3), ("critic", "known", 92.0),
            ("audience", "unknown", None), ("critic", "unknown", None), ("age_guidance", "not_configured", None)]
        again = client.get("/api/titles/movie/41/ratings").json()
        assert again[:3] == result[:3]
        assert calls == ["/"]
    with TestClient(create_app(settings, omdb_transport=httpx.MockTransport(handle))) as client:
        assert client.get("/api/titles/movie/41/ratings").json()[:3] == result[:3]
        assert calls == ["/"]
        client.put("/api/settings/provider-keys/omdb", json={"key": ""})
        after_disconnect = client.get("/api/titles/movie/41/ratings").json()
        assert all(r["status"] == "not_configured" for r in after_disconnect if r["source"] != "tmdb")
        assert [(r["source"], r["value"]) for r in after_disconnect if r["status"] == "known"] == [("tmdb", 6.5)]


def test_omdb_ratings_refresh_only_after_seven_days(settings, monkeypatch):
    fetched_at = datetime(2026, 1, 1, tzinfo=UTC)
    now = fetched_at
    calls = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr("family_cinema.ratings.datetime", Clock)

    def omdb(request):
        calls.append(request.url.params["i"])
        data = omdb_fixture(request).json()
        # A valid missing critic score is cached alongside the IMDb score.
        data["Ratings"] = []
        if len(calls) > 1:
            data["imdbRating"] = "8.5"
        return httpx.Response(200, json=data)

    def tmdb(_):
        return httpx.Response(200, json=fixture("movie_detail"))

    app = create_app(settings, tmdb_transport=httpx.MockTransport(tmdb), omdb_transport=httpx.MockTransport(omdb))
    path = "/api/titles/movie/41/ratings"
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb-token"})
        client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-omdb"})
        first = client.get(path).json()[:3]
        assert first[0]["value"] == 8.3
        assert first[1]["status"] == "unknown"
        assert calls == ["tt0000041"]

        now = fetched_at + timedelta(days=7, seconds=-1)
        assert client.get(path).json()[:3] == first
        assert calls == ["tt0000041"]

        now = fetched_at + timedelta(days=7)
        updated = client.get(path).json()[:3]
        assert updated[0]["value"] == 8.5
        assert calls == ["tt0000041", "tt0000041"]
        assert client.get(path).json()[:3] == updated
        assert len(calls) == 2
        with app.state.session_factory() as session:
            for source in ("imdb", "rotten_tomatoes"):
                entry = session.get(RatingCacheRecord, (source, "movie:41"))
                assert entry.fetched_at == now.replace(tzinfo=None)


@pytest.mark.parametrize(("rating_source", "min_rating"), [("imdb", 8), ("rotten_tomatoes_critic", 90)])
def test_filtered_discover_caches_both_scores_for_title_details(settings, rating_source, min_rating):
    calls = []

    def omdb(request):
        calls.append(request.url.params["i"])
        return omdb_fixture(request)

    def tmdb(request):
        if request.url.path == "/3/discover/movie":
            movies = fixture("movies")
            movies["results"] = movies["results"][:1]
            return httpx.Response(200, json=movies)
        return httpx.Response(200, json=fixture("movie_detail"))

    app = create_app(settings, tmdb_transport=httpx.MockTransport(tmdb), omdb_transport=httpx.MockTransport(omdb))
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb-token"})
        client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-omdb"})
        page = client.get("/api/catalogue", params={"page": 2, "min_rating": min_rating, "rating_source": rating_source}).json()
        assert [title["ref"]["tmdb_id"] for title in page["items"]] == [41]
        assert calls == ["tt0000041"]
        ratings = client.get("/api/titles/movie/41/ratings").json()
        assert (ratings[0]["value"], ratings[1]["value"]) == (8.3, 92)
        assert calls == ["tt0000041"]


@pytest.mark.parametrize("bad", [
    {"Response": "False", "Error": "fixture-private-error"},
    {"Response": "True", "imdbID": "tt0000050", "Type": "movie"},
    {"Response": "True", "imdbID": "tt0000041", "Type": "series"},
])
def test_invalid_omdb_response_is_retryable_and_makes_no_false_match(settings, bad):
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(200, json=bad) if len(calls) == 1 else omdb_fixture(request)
    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(lambda _: httpx.Response(200, json=fixture("movie_detail"))),
                              omdb_transport=httpx.MockTransport(handle))) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb-token"})
        client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-omdb"})
        response = client.get("/api/titles/movie/41/ratings")
        assert "fixture-private-error" not in response.text
        assert all(r["status"] == "unknown" for r in response.json()[:3])
        assert len(calls) == 1
        assert client.get("/api/titles/movie/41/ratings").json()[0]["value"] == 8.3
        assert len(calls) == 2


def test_legacy_dataset_cleanup_preserves_other_files(settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    legacy = settings.data_dir / "imdb-ratings.sqlite3"
    unrelated = settings.data_dir / "unrelated.txt"
    legacy.write_bytes(b"old reproducible dataset")
    unrelated.write_bytes(b"preserve")
    with TestClient(create_app(settings)) as client:
        assert not legacy.exists()
        assert unrelated.read_bytes() == b"preserve"
        assert client.get("/api/settings/imdb").status_code == 404


def test_age_guidance_cannot_be_a_score_or_certification():
    with pytest.raises(ValueError):
        Rating(source="common_sense_media", kind="age_guidance", value=13,
               scale=10, status="known", recommended_age=13,
               source_url="https://www.commonsensemedia.org/", attribution="Fixture")
    with pytest.raises(ValueError):
        Rating(source="imdb", kind="critic", value=7, scale=10, status="known",
               source_url="https://www.imdb.com/", attribution="Fixture")


def test_stored_keys_do_not_enable_unlicensed_adapters(client):
    assert client.put("/api/settings/provider-keys/imdb", json={"key": "fixture-only"}).status_code == 404
    assert "imdb" not in client.get("/api/settings").json()["provider_keys"]
    assert client.put("/api/settings/provider-keys/rotten_tomatoes", json={"key": "fixture-only"}).status_code == 404
    assert all(r["status"] == "not_configured" for r in client.get("/api/titles/movie/41/ratings").json())


@pytest.mark.parametrize(("http_status", "body", "expected"), [
    (200, {"Response": "True", "imdbID": "tt0111161", "Type": "movie",
           "imdbRating": "9.3", "Ratings": [{"Source": "Rotten Tomatoes", "Value": "89%"}]}, "connected"),
    (401, {"Response": "False", "Error": "Invalid API key! fixture-secret"}, "invalid_key"),
    (200, {"Response": "False", "Error": "Request limit reached! fixture-secret"}, "rate_limited"),
    (401, {"Response": "False", "Error": "Request limit reached!"}, "rate_limited"),
    (429, {}, "rate_limited"),
    (503, {}, "unavailable"),
])
def test_omdb_connection_reports_real_result_without_exposing_key(settings, http_status, body, expected):
    calls = []
    def handle(request):
        calls.append(request.url.params["i"])
        return httpx.Response(http_status, json=body)
    app = create_app(settings.model_copy(update={"ingress_only": True}), omdb_transport=httpx.MockTransport(handle))
    with ingress_client(app, client=("172.30.32.2", 12345)) as client:
        check_headers = {"X-Family-Cinema-Check": "1"}
        assert client.post("/api/settings/omdb/test", headers=check_headers).json()["status"] == "not_configured"
        assert client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-secret"}).is_success
        response = client.post("/api/settings/omdb/test", headers=check_headers)
        assert response.is_success
        assert response.json()["status"] == expected
        assert "fixture-secret" not in response.text
        assert calls == ["tt0111161"]
        if expected == "connected":
            assert response.json()["imdb"] == 9.3
            assert response.json()["rotten_tomatoes"] == 89


def test_omdb_connection_timeout_is_distinct(settings):
    def handle(request):
        raise httpx.ReadTimeout("fixture-secret", request=request)
    app = create_app(settings.model_copy(update={"ingress_only": True}), omdb_transport=httpx.MockTransport(handle))
    with ingress_client(app, client=("172.30.32.2", 12345)) as client:
        client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-secret"})
        result = client.post("/api/settings/omdb/test", headers={"X-Family-Cinema-Check": "1"})
        assert result.json()["status"] == "timeout"
        assert "fixture-secret" not in result.text


def test_manual_refresh_keeps_cached_ratings_until_a_fresh_lookup_succeeds(settings):
    calls = []

    def omdb(request):
        calls.append(request.url.params["i"])
        if len(calls) == 2:
            return httpx.Response(503)
        data = omdb_fixture(request).json()
        data["imdbRating"] = "8.3" if len(calls) == 1 else "8.5"
        data["Ratings"] = [] if len(calls) == 1 else data["Ratings"]
        return httpx.Response(200, json=data)

    def tmdb(_):
        return httpx.Response(200, json=fixture("movie_detail"))

    app = create_app(settings, tmdb_transport=httpx.MockTransport(tmdb), omdb_transport=httpx.MockTransport(omdb))
    path = "/api/titles/movie/41/ratings"
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb-token"})
        client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-omdb"})
        original = client.get(path).json()[:3]
        assert original[0]["value"] == 8.3
        assert original[1]["status"] == "unknown"

        failed = client.post(path + "/refresh")
        assert failed.status_code == 502
        assert "OMDb could not be reached" in failed.json()["detail"]
        assert client.get(path).json()[:3] == original
        assert calls == ["tt0000041"] * 2

        response = client.post(path + "/refresh")
        assert response.is_success
        updated = response.json()[:3]
        assert (updated[0]["value"], updated[1]["value"]) == (8.5, 92)
        assert updated[0]["fetched_at"] > original[0]["fetched_at"]
        assert client.get(path).json()[:3] == updated
        assert calls == ["tt0000041"] * 3


def test_omdb_exposes_each_score_and_review_link_from_one_request(settings):
    calls = []

    def omdb(request):
        calls.append(request.url.params["i"])
        payload = omdb_fixture(request).json()
        payload.update({
            "Title": "Shared Name",
            "imdbRating": "N/A",
            "Ratings": [
                {"Source": "Internet Movie Database", "Value": "8.3/10"},
                {"Source": "Rotten Tomatoes", "Value": "92%"},
                {"Source": "Metacritic", "Value": "79/100"},
            ],
            "tomatoURL": "https://www.rottentomatoes.com/m/shared_name",
        })
        return httpx.Response(200, json=payload)

    def tmdb(_):
        return httpx.Response(200, json=fixture("movie_detail"))

    app = create_app(settings, tmdb_transport=httpx.MockTransport(tmdb), omdb_transport=httpx.MockTransport(omdb))
    path = "/api/titles/movie/41/ratings"
    with TestClient(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb-token"})
        client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-omdb"})
        first = client.get(path)
        assert first.is_success
        known = {rating["source"]: rating for rating in first.json() if rating["status"] == "known"}
        assert {name: (rating["value"], rating["scale"], rating["source_url"]) for name, rating in known.items()} == {
            "imdb": (8.3, 10, "https://www.imdb.com/title/tt0000041/"),
            "rotten_tomatoes": (92, 100, "https://www.rottentomatoes.com/m/shared_name"),
            "metacritic": (79, 100, "https://www.metacritic.com/search/Shared%20Name/"),
        }
        assert [rating for rating in client.get(path).json() if rating["status"] == "known"] == list(known.values())
        assert calls == ["tt0000041"]


def test_legacy_rotten_tomatoes_scores_keep_critic_and_audience_separate():
    def handle(request):
        payload = omdb_fixture(request).json()
        payload.update(Title="Shared & Name", Ratings=[], tomatoMeter="0", tomatoUserMeter="85",
                       tomatoURL="https://www.rottentomatoes.com.example.org/m/shared_name")
        return httpx.Response(200, json=payload)

    lookup = OMDbLookup(SecretStr("fixture-omdb"), httpx.MockTransport(handle))
    critic, audience = OMDbRottenTomatoesAdapter(lookup).get(MOVIE, IDS)
    assert (critic.value, audience.value) == (0, 85)
    assert critic.source_url == audience.source_url == "https://www.rottentomatoes.com/search?search=Shared%20%26%20Name"
