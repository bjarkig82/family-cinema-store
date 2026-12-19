"""Real app/session/normalizer; only outgoing HTTP is replaced by fixture transport."""
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from family_cinema.main import create_app
from family_cinema.models import CatalogueDetailRecord, Rating
from family_cinema.providers.commonsense import CommonSenseAdapter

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


def test_discover_score_sort_requires_vote_floor(configured):
    client, requests, _ = configured
    assert client.get("/api/catalogue", params={"kind": "movie", "sort": "vote_average.desc", "page": 2}).status_code == 200
    assert requests[-1].url.params["sort_by"] == "vote_average.desc"
    assert requests[-1].url.params["vote_count.gte"] == "200"
    assert client.get("/api/catalogue", params={"kind": "tv"}).status_code == 200
    assert requests[-1].url.params["sort_by"] == "popularity.desc"
    assert "vote_count.gte" not in requests[-1].url.params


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


def test_discover_forwards_genre_union_language_and_runtime(configured):
    client, requests, _ = configured
    response = client.get("/api/catalogue", params=[
        ("page", "2"), ("genres", "35"), ("genres", "80"), ("genre", "18"),
        ("original_language", "is"), ("max_runtime_minutes", "90"),
    ])
    assert response.is_success, response.text
    params = requests[-1].url.params
    assert params["with_genres"] == "35|80|18"
    assert params["with_original_language"] == "is"
    assert params["with_runtime.gte"] == "1"
    assert params["with_runtime.lte"] == "90"


@pytest.fixture
def screenwise_ages():
    """Screenwise minimum ages by TMDB movie id; titles not listed have no Screenwise match."""
    return {}


@pytest.fixture
def advanced_catalogue(settings, screenwise_ages):
    requests = []
    movie = fixture("movie_detail")

    def screenwise(request):
        requests.append(request)
        ident = int(request.url.params.get("tmdb_id", 0) or request.url.path.rsplit("-", 1)[-1] or 0)
        media = {"title": movie["title"], "releaseYear": int(movie["release_date"][:4]),
                 "slug": f"fixture-movie-{ident}", "type": "movie"}
        if request.url.path.endswith("/search"):
            found = ident in screenwise_ages and request.url.params.get("type") == "movie"
            payload = {"results": [{"matchType": "external_id", "media": media}] if found else []}
        else:
            payload = {**media, "ageRange": {"low": screenwise_ages[ident], "high": 17}}
        return httpx.Response(200, json=payload, headers={"Cache-Control": "private, max-age=60"})

    def handle(request):
        requests.append(request)
        path = request.url.path
        if path == "/3/configuration/languages":
            return httpx.Response(200, json=[{"iso_639_1": "is", "english_name": "Icelandic"}])
        if path == "/3/certification/movie/list":
            return httpx.Response(200, json={"certifications": {"US": [
                {"certification": "R", "order": 4}, {"certification": "PG", "order": 2},
                {"certification": "G", "order": 1}, {"certification": "NR", "order": 0},
            ]}})
        if path == "/3/certification/tv/list":
            return httpx.Response(200, json={"certifications": {"US": [
                {"certification": "TV-PG", "order": 4}, {"certification": "TV-G", "order": 3},
            ]}})
        if path == "/3/discover/tv":
            return httpx.Response(200, json=fixture("tv"))
        if path == "/3/tv/41":
            return httpx.Response(200, json={**fixture("tv_detail"), "content_ratings": {
                "results": [{"iso_3166_1": "US", "rating": "TV-PG"}],
            }})
        if path in ("/3/search/movie", "/3/discover/movie"):
            page = fixture("movies")
            first, second = page["results"]
            page["results"] = [
                {**first, "genre_ids": [18], "original_language": "is"},
                {**second, "genre_ids": [35], "original_language": "is"},
                {**first, "id": 43, "original_language": "en"},
                {**first, "id": 44, "original_language": "is"},
                {**first, "id": 45, "original_language": "is"},
            ]
            return httpx.Response(200, json=page)
        if path.startswith("/3/movie/"):
            ident = int(path.rsplit("/", 1)[1])
            us, icelandic, runtime = {
                41: ("PG", "12", 97), 42: ("R", "16", 70), 43: ("G", "6", 110),
                44: (None, None, 60), 45: ("Mystery rating", "Unknown", 60),
            }[ident]
            detail = {**fixture("movie_detail"), "id": ident, "runtime": runtime}
            detail["release_dates"] = {"results": [
                {"iso_3166_1": code, "release_dates": [{"type": 3, "certification": label}]}
                for code, label in (("US", us), ("IS", icelandic), ("GB", "U")) if label is not None
            ]}
            return httpx.Response(200, json=detail)
        pytest.fail(f"Unexpected provider path: {path}")

    def age(ref, _):
        return [Rating(source="common_sense_media", kind="age_guidance", status="known",
                       recommended_age=12 if ref.tmdb_id == 41 else 6)]

    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(handle),
                               screenwise_transport=httpx.MockTransport(screenwise),
                               rating_adapters=[CommonSenseAdapter(lookup=age)])) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-tmdb-token"})
        yield client, requests


def test_regional_rating_options_and_native_movie_browse(advanced_catalogue):
    client, requests = advanced_catalogue
    fallback = client.get("/api/catalogue/certifications", params={"kind": "movie"}).json()
    assert fallback["region"] == "IS"
    assert [option["label"] for option in fallback["options"]] == ["L", "6", "9", "12", "14", "16", "18"]
    assert client.get("/api/catalogue/languages").json() == [{"code": "is", "name": "Icelandic"}]
    client.patch("/api/settings", json={"region": "US"})
    scale = client.get("/api/catalogue/certifications", params={"kind": "movie"}).json()
    assert [option["label"] for option in scale["options"]] == ["G", "PG", "R"]
    page = client.get("/api/catalogue", params={"page": 2, "max_certification": "PG"}).json()
    assert [item["ref"]["tmdb_id"] for item in page["items"]] == [41, 43]
    assert sum(r.url.path == "/3/certification/movie/list" for r in requests) == 1
    movie_query = next(r.url.params for r in requests if r.url.path == "/3/discover/movie")
    assert movie_query["region"] == movie_query["certification_country"] == "US"
    assert movie_query["certification.lte"] == "PG"


def test_icelandic_rating_falls_back_to_screenwise_age(advanced_catalogue, screenwise_ages):
    # TMDB has no Icelandic scale and few Icelandic labels. Titles without one use Screenwise's minimum age.
    client, _ = advanced_catalogue
    screenwise_ages.update({44: 10, 45: 15})
    page = client.get("/api/catalogue", params={"page": 2, "max_certification": "12"}).json()
    assert [item["ref"]["tmdb_id"] for item in page["items"]] == [41, 43, 44]
    assert any("Screenwise" in note for note in page["limitations"])
    younger = client.get("/api/catalogue", params={"page": 2, "max_certification": "9"}).json()
    assert [item["ref"]["tmdb_id"] for item in younger["items"]] == [43]
    assert client.get("/api/catalogue", params={"page": 2, "max_certification": "L"}).json()["items"] == []


def test_tv_content_rating_and_unsupported_region(advanced_catalogue):
    client, requests = advanced_catalogue
    client.patch("/api/settings", json={"region": "US"})
    for rating, count in [("TV-G", 0), ("TV-PG", 1)]:
        response = client.get("/api/catalogue", params={"kind": "tv", "max_certification": rating})
        assert response.is_success, response.text
        assert len(response.json()["items"]) == count
    assert sum(r.url.path == "/3/tv/41" for r in requests) == 1
    assert all("certification.lte" not in r.url.params for r in requests if r.url.path == "/3/discover/tv")
    client.patch("/api/settings", json={"region": "GB"})
    assert client.get("/api/catalogue/certifications", params={"kind": "tv"}).json() == {"region": "GB", "options": []}
    response = client.get("/api/catalogue", params={"kind": "tv", "max_certification": "TV-PG"})
    assert response.status_code == 422
    assert "unavailable for GB" in response.json()["detail"]["message"]


def test_title_search_combines_filters_and_preserves_unfiltered_totals(advanced_catalogue):
    client, requests = advanced_catalogue
    filters = [("page", "2"), ("q", "Shared Name"), ("genres", "18"), ("genres", "35"),
               ("original_language", "is"), ("from_year", "2000"), ("to_year", "2020"),
               ("max_certification", "12"), ("max_runtime_minutes", "97")]
    response = client.get("/api/catalogue", params=filters)
    assert response.is_success, response.text
    page = response.json()
    assert [item["ref"]["tmdb_id"] for item in page["items"]] == [41]
    assert (page["total_pages"], page["total_results"]) == (7, 133)
    assert any("results page" in note for note in page["limitations"])
    stricter = client.get("/api/catalogue", params=[*filters, ("max_age", "10")]).json()
    assert stricter["items"] == []
    assert stricter["total_pages"] == 7
    shorter = client.get("/api/catalogue", params=[*filters[:-1], ("max_runtime_minutes", "96")]).json()
    assert shorter["items"] == []
    assert sum(r.url.path == "/3/movie/41" for r in requests) == 1
    assert all(r.url.path != "/3/movie/43" for r in requests)
    search_params = next(r.url.params for r in requests if r.url.path == "/3/search/movie")
    assert set(search_params) == {"query", "page", "include_adult"}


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


def test_runtime_search_reuses_older_cached_details(configured):
    client, requests, _ = configured
    cached = client.get("/api/titles/movie/41").json()
    cached.pop("certifications")
    with client.app.state.session_factory() as session:
        record = session.get(CatalogueDetailRecord, ("tmdb", "movie", 41))
        record.payload = json.dumps(cached)
        session.commit()

    response = client.get("/api/catalogue", params={
        "q": "Shared Name", "page": 2, "from_year": 2001, "to_year": 2001, "max_runtime_minutes": 97,
    })
    assert response.is_success, response.text
    assert [item["ref"]["tmdb_id"] for item in response.json()["items"]] == [41]
    assert [request.url.path for request in requests] == ["/3/movie/41", "/3/search/movie"]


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
    {"kind": "tv", "max_runtime_minutes": 90}, {"max_runtime_minutes": 0},
    {"original_language": "en-US"}, {"genres": [18, 0]},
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
