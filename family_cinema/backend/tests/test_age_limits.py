from datetime import UTC, datetime, timedelta

import httpx
from pydantic import SecretStr

from e2e_fixture import CatalogueFixture
from ingress_identity import VIEWER_ID, identity_headers, ingress_client
from test_catalogue import fixture
from family_cinema.main import create_app
from family_cinema.models import HouseholdProfile, LibraryRecord, Rating, TitleRef, WatchProgressRecord
from family_cinema.providers.commonsense import ReviewRecord
from family_cinema.settings import store_provider_key


SETTINGS = "/api/settings/age-limits"
VIEWER = identity_headers(VIEWER_ID, admin=False)
ITEM_ID = "d" * 32
MISSING = "c" * 32


def test_admin_can_configure_an_account_before_its_first_visit(settings, monkeypatch):
    app = create_app(settings.model_copy(update={"ingress_only": True}))
    with ingress_client(app) as client:
        async def roster():
            return [
                {"id": VIEWER_ID, "name": "Child", "is_active": True, "system_generated": False},
                {"id": MISSING, "name": "System", "is_active": True, "system_generated": True},
            ]

        monkeypatch.setattr(app.state.playback_service.ha, "list_users", roster)
        with app.state.session_factory() as session:
            assert session.get(HouseholdProfile, VIEWER_ID) is None
        assert client.get(SETTINGS).json() == {"roster_available": True, "accounts": [
            {"id": VIEWER_ID, "name": "Child", "age_limit": None},
        ]}
        assert client.get(SETTINGS, headers=VIEWER).status_code == 403
        assert client.put(f"{SETTINGS}/{VIEWER_ID}", headers=VIEWER, json={"age_limit": 12}).status_code == 403
        for value in (True, "12", -1, 19):
            assert client.put(f"{SETTINGS}/{VIEWER_ID}", json={"age_limit": value}).status_code == 422
        assert client.put(f"{SETTINGS}/{VIEWER_ID}", json={"age_limit": 12}).status_code == 204
        assert client.get("/api/profile", headers=VIEWER).json()["age_limit"] == 12
        assert client.put(f"{SETTINGS}/{VIEWER_ID}", json={"age_limit": None}).status_code == 204
        assert "age_limit" not in client.get("/api/profile", headers=VIEWER).json()


def test_age_policy_applies_to_catalogue_saved_activity_and_playback(settings):
    catalogue = CatalogueFixture()
    movie41 = TitleRef(kind="movie", tmdb_id=41)
    movie42 = TitleRef(kind="movie", tmdb_id=42)

    def tmdb(request):
        if request.url.path == "/3/tv/41":
            return httpx.Response(200, json=fixture("tv_detail"))
        return catalogue.respond(request)

    movie = fixture("movie_detail")
    match = {"title": movie["title"], "releaseYear": int(movie["release_date"][:4]),
             "slug": "fixture-movie", "type": "movie"}

    def screenwise(request):
        if request.url.path.endswith("/search"):
            results = ([{"matchType": "external_id", "media": match}]
                       if request.url.params.get("tmdb_id") == "41" and request.url.params.get("type") == "movie"
                       else [])
            payload = {"results": results}
        else:
            payload = {**match, "ageRange": {"low": 14, "high": 17}}
        return httpx.Response(200, json=payload, headers={"Cache-Control": "private, max-age=60"})

    app = create_app(settings.model_copy(update={"ingress_only": True}), tmdb_transport=httpx.MockTransport(tmdb),
                     screenwise_transport=httpx.MockTransport(screenwise))
    with ingress_client(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": catalogue.expected_key}).raise_for_status()
        for movie_ref in (movie41, movie42):
            client.put(f"/api/watchlist/movie/{movie_ref.tmdb_id}", headers=VIEWER).raise_for_status()
        stamp = datetime.now(UTC).replace(tzinfo=None)
        with app.state.session_factory() as session:
            store_provider_key(session, "common_sense_media", SecretStr("synthetic-partner-key"))
            session.add(ReviewRecord(id="fixture-review", kind="movie", tmdb_id=41,
                                     title_key="shared name", release_year=2001, updated=1,
                                     payload=Rating(source="common_sense_media", kind="age_guidance", status="known",
                                                    recommended_age=12, attribution="Common Sense Media",
                                                    source_url="https://www.commonsensemedia.org/movie-reviews/fixture"
                                                    ).model_dump_json()))
            session.add_all([
                WatchProgressRecord(profile_id=VIEWER_ID, ref_key="movie:41", status="watched", updated_at=stamp),
                WatchProgressRecord(profile_id=VIEWER_ID, ref_key="movie:42", status="watched",
                                    updated_at=stamp - timedelta(days=1)),
                LibraryRecord(id=ITEM_ID, root_id="other-root", relative_path=f"{ITEM_ID}.mp4",
                              name="Restricted fixture.mp4", ref_json=movie41.model_dump_json(), size=512,
                              protected=False, state="ready", created_at=stamp, file_device=1, file_inode=1),
            ])
            session.commit()

        client.put(f"{SETTINGS}/{VIEWER_ID}", json={"age_limit": 12}).raise_for_status()
        assert client.get("/api/catalogue?kind=movie", headers=VIEWER).json()["items"] == []
        assert client.get("/api/watchlist", headers=VIEWER).json() == []
        assert client.get("/api/library", headers=VIEWER).json() == []
        first = client.get("/api/progress/history?limit=1", headers=VIEWER).json()
        assert first["items"] == [] and first["next_cursor"] and "movie:41" not in first["next_cursor"]
        assert client.get("/api/progress/history", headers=VIEWER, params={"cursor": first["next_cursor"]}).json() == {
            "items": [], "next_cursor": None,
        }
        for path in (
            "/api/titles/movie/41", "/api/titles/movie/41/ratings", "/api/titles/movie/41/screenwise",
            "/api/titles/tv/41/seasons/0", "/api/availability?kind=movie&id=41", "/api/streaming/options?kind=movie&id=41",
            "/api/plex/title/movie/41", "/api/flixtor/title/movie/41", f"/api/library/{ITEM_ID}",
        ):
            assert client.get(path, headers=VIEWER).status_code == 404, path
        assert client.post("/api/playback/start", headers=VIEWER, json={"item_id": ITEM_ID}).status_code == 404
        receiver = {"receiver_id": "media_player.tv", "registry_id": "fixture-registry"}
        assert client.post("/api/flixtor/cast", headers={**VIEWER, "X-Family-Cinema-Streaming": "1"},
                           json={**receiver, "kind": "movie", "id": 41}).status_code == 404
        assert client.get("/api/titles/movie/41").is_success

        client.put(f"{SETTINGS}/{VIEWER_ID}", json={"age_limit": 14}).raise_for_status()
        assert [item["ref"] for item in client.get("/api/catalogue?kind=movie", headers=VIEWER).json()["items"]] == [
            movie41.model_dump(),
        ]
        assert client.get("/api/titles/movie/41", headers=VIEWER).is_success
        assert client.get("/api/titles/movie/42", headers=VIEWER).status_code == 404
        client.patch("/api/settings", json={"region": "GB"}).raise_for_status()
        assert client.get("/api/titles/movie/41", headers=VIEWER).is_success
