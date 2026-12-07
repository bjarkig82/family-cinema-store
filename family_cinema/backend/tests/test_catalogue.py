"""Real app/session/normalizer; only outgoing HTTP is replaced by fixture transport."""
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from family_cinema.main import create_app

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name):
    return json.loads((FIXTURES / f"tmdb_{name}.json").read_text())


@pytest.fixture
def configured(settings):
    requests = []

    def handle(request):
        requests.append(request)
        assert request.url.host == "api.themoviedb.org"
        assert request.headers["authorization"] == "Bearer fixture-tmdb-token"
        assert "api_key" not in request.url.params
        assert request.extensions["timeout"]["read"] <= 15
        path = request.url.path
        if path in ("/3/search/movie", "/3/discover/movie"):
            data = fixture("movies")
        elif path in ("/3/search/tv", "/3/discover/tv"):
            data = fixture("tv")
        elif path == "/3/movie/41":
            data = fixture("movie_detail")
        elif path == "/3/tv/41":
            data = fixture("tv_detail")
        elif path == "/3/tv/41/season/0":
            data = fixture("season")
        else:
            pytest.fail(f"Unexpected provider path: {path}")
        return httpx.Response(200, json=data)

    transport = httpx.MockTransport(handle)
    with TestClient(create_app(settings, tmdb_transport=transport)) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb-token"}).status_code == 200
        yield client, requests, transport


def test_search_same_name_variants_preserve_typed_ids_and_pagination(configured):
    client, requests, _ = configured
    movies = client.get("/api/catalogue", params={"kind": "movie", "q": "Shared Name", "page": 2}).json()
    tv = client.get("/api/catalogue", params={"kind": "tv", "q": "Shared Name"}).json()
    assert [(item["ref"], item["year"]) for item in movies["items"] + tv["items"]] == [
        ({"kind": "movie", "tmdb_id": 41}, 2001),
        ({"kind": "movie", "tmdb_id": 42}, 2020),
        ({"kind": "tv", "tmdb_id": 41}, 2011),
    ]
    assert (movies["page"], movies["total_pages"], movies["total_results"]) == (2, 7, 133)
    assert movies["items"][0]["poster_url"] == "https://image.tmdb.org/t/p/w500/film41.jpg"
    assert tv["items"][0]["vote_average"] is None
    assert "TMDB" in movies["attribution"]["notice"]
    assert requests[0].url.path == "/3/search/movie"
    assert requests[0].url.params["query"] == "Shared Name"
    assert requests[0].url.params["page"] == "2"


def test_discover_forwards_supported_movie_filters(configured):
    client, requests, _ = configured
    response = client.get("/api/catalogue", params={
        "kind": "movie", "genre": 18, "from_year": 2000, "to_year": 2022,
        "sort": "release_date.desc", "page": 2,
    })
    assert response.status_code == 200
    request = requests[-1]
    assert request.url.path == "/3/discover/movie"
    assert request.url.params["with_genres"] == "18"
    assert request.url.params["primary_release_date.gte"] == "2000-01-01"
    assert request.url.params["primary_release_date.lte"] == "2022-12-31"
    assert request.url.params["sort_by"] == "primary_release_date.desc"
    assert request.url.params["include_adult"] == "false"


def test_discover_maps_tv_year_and_sort(configured):
    client, requests, _ = configured
    response = client.get("/api/catalogue", params={
        "kind": "tv", "from_year": 2000, "to_year": 2022, "sort": "release_date.asc",
    })
    assert response.status_code == 200
    request = requests[-1]
    assert request.url.path == "/3/discover/tv"
    assert request.url.params["first_air_date.gte"] == "2000-01-01"
    assert request.url.params["first_air_date.lte"] == "2022-12-31"
    assert request.url.params["sort_by"] == "first_air_date.asc"


def test_search_filters_only_current_page_when_provider_has_no_filter(configured):
    client, requests, _ = configured
    response = client.get("/api/catalogue", params={
        "kind": "movie", "q": "Shared Name", "page": 2, "genre": 35,
        "from_year": 2010, "to_year": 2022, "sort": "vote_average.desc",
    })
    assert response.status_code == 200
    assert set(requests[-1].url.params) == {"query", "page", "include_adult"}
    page = response.json()
    assert [item["ref"]["tmdb_id"] for item in page["items"]] == [42]
    assert page["total_results"] == 133
    assert page["limitations"]


def test_search_forwards_exact_year(configured):
    client, requests, _ = configured
    for kind, key in [("movie", "primary_release_year"), ("tv", "first_air_date_year")]:
        response = client.get("/api/catalogue", params={
            "kind": kind, "q": "Shared Name", "from_year": 2011, "to_year": 2011,
            "page": 1 if kind == "tv" else 2,
        })
        assert response.status_code == 200
        assert requests[-1].url.params[key] == "2011"


def test_external_ratings_filters_have_explicit_limit_not_tmdb_substitution(configured):
    client, requests, _ = configured
    page = client.get("/api/catalogue", params={"kind": "movie", "page": 2, "min_rating": 7, "max_age": 12}).json()
    assert "vote_average.gte" not in requests[-1].url.params
    assert "certification" not in requests[-1].url.params
    assert page["items"] == []
    assert any("min_rating" in item for item in page["limitations"])
    assert any("max_age" in item for item in page["limitations"])


def test_details_persist_by_provider_and_typed_ref(configured, settings):
    client, requests, _ = configured
    movie = client.get("/api/titles/movie/41").json()
    series = client.get("/api/titles/tv/41").json()
    assert movie["runtime_minutes"] == 97
    assert movie["external_ids"]["imdb_id"] == "tt0000041"
    assert movie["credits"][0]["name"] == "Fixture Performer"
    assert movie["genres"] == [{"id": 18, "name": "Drama"}]
    assert series["external_ids"]["imdb_id"] is None
    assert series["external_ids"]["tvdb_id"] == 141
    assert series["seasons"][0]["season"] == 0
    assert movie["ref"] != series["ref"]
    assert series["year"] == 2011
    assert len(requests) == 2
    assert set(requests[0].url.params["append_to_response"].split(",")) == {"external_ids", "credits", "release_dates"}

    def no_call(request):
        pytest.fail(f"Cached details unexpectedly fetched: {request.url.path}")

    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(no_call))) as restarted:
        assert restarted.get("/api/titles/movie/41").json() == movie
        assert restarted.get("/api/titles/tv/41").json() == series
        from family_cinema.models import HouseholdProfile
        with restarted.app.state.session_factory() as session:
            assert session.get(HouseholdProfile, "household") is not None


def test_episode_keys_are_series_season_and_episode_and_specials_are_valid(configured):
    client, _, _ = configured
    episodes = client.get("/api/titles/tv/41/seasons/0").json()
    assert episodes[0]["ref"] == {"series": {"kind": "tv", "tmdb_id": 41}, "season": 0, "episode": 1}
    assert episodes[0]["tmdb_id"] == 501
    from family_cinema.models import EpisodeRef, TitleRef
    ref = EpisodeRef.model_validate(episodes[0]["ref"])
    assert ref != EpisodeRef(series=TitleRef(kind="tv", tmdb_id=42), season=0, episode=1)
    assert ref != EpisodeRef(series=ref.series, season=1, episode=1)
    assert ref != EpisodeRef(series=ref.series, season=0, episode=2)
    with pytest.raises(ValueError):
        EpisodeRef(series=TitleRef(kind="movie", tmdb_id=41), season=0, episode=1)


@pytest.mark.parametrize("params", [
    {"kind": "person"}, {"page": 0}, {"page": 501}, {"from_year": 2020, "to_year": 2019},
    {"min_rating": 11}, {"max_age": -1}, {"genre": 0}, {"sort": "unsafe"}, {"unexpected": "x"},
])
def test_invalid_query_rejected(client, params):
    assert client.get("/api/catalogue", params=params).status_code == 422


@pytest.mark.parametrize("path", ["/api/catalogue", "/api/titles/movie/41", "/api/titles/tv/41/seasons/0"])
def test_missing_credentials_is_structured_and_no_provider_call(settings, path):
    def no_call(_):
        pytest.fail("Unconfigured provider must not be called")
    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(no_call))) as client:
        response = client.get(path)
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "provider_not_configured"
        assert response.json()["detail"]["provider"] == "tmdb"


@pytest.mark.parametrize("path", ["/api/titles/person/41", "/api/titles/movie/0", "/api/titles/tv/41/seasons/-1"])
def test_invalid_title_or_season_route(client, path):
    assert client.get(path).status_code == 422


@pytest.mark.parametrize("payload", [{"id": 42, "title": "Wrong title"}, {"id": 41, "title": 123}])
def test_malformed_or_mismatched_detail_is_not_cached(settings, payload):
    responses = iter([httpx.Response(200, json=payload), httpx.Response(200, json=fixture("movie_detail"))])
    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(lambda _: next(responses)))) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb-token"})
        assert client.get("/api/titles/movie/41").status_code == 502
        assert client.get("/api/titles/movie/41").json()["title"] == "Shared Name"


def test_transport_failure_is_structured_and_redacts_provider_credentials(settings):
    def timeout(request):
        raise httpx.ReadTimeout("fixture-tmdb-token", request=request)
    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(timeout))) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb-token"})
        result = client.get("/api/catalogue")
        assert result.status_code == 502
        assert result.json()["detail"]["code"] == "provider_error"
        assert "fixture-tmdb-token" not in result.text


def test_provider_page_cap_is_explicit_while_totals_stay_intact(settings):
    payload = {**fixture("movies"), "total_pages": 612, "total_results": 12223}
    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)))) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb-token"})
        page = client.get("/api/catalogue", params={"page": 2}).json()
        assert (page["total_pages"], page["total_results"]) == (612, 12223)
        assert any("500" in limitation for limitation in page["limitations"])
