import httpx
from fastapi.testclient import TestClient

from family_cinema.catalogue import CatalogueService
from family_cinema.main import create_app
from family_cinema.models import HouseholdProfile, TitleRef
from family_cinema.watchlist import WatchlistService
from test_catalogue import configured


def test_household_saved_titles_persist_and_are_typed(configured, settings):
    client, requests, _ = configured
    for kind in ("movie", "movie", "tv"):
        assert client.put(f"/api/watchlist/{kind}/41").status_code == 204
    def refs(client):
        return {(item["ref"]["kind"], item["ref"]["tmdb_id"]) for item in client.get("/api/watchlist").json()}
    assert refs(client) == {("movie", 41), ("tv", 41)}
    assert len(requests) == 2

    def fail(_):
        raise AssertionError("Watchlist must not depend on provider calls")

    with TestClient(create_app(settings, tmdb_transport=httpx.MockTransport(fail))) as restarted:
        assert refs(restarted) == {("movie", 41), ("tv", 41)}
        with restarted.app.state.session_factory() as session:
            session.add(HouseholdProfile(id="other", name="Other"))
            session.commit()
            service = WatchlistService(session, CatalogueService(session, None))
            assert service.list_saved("other") == []
            service.set_saved("other", TitleRef(kind="movie", tmdb_id=41), True)
            assert len(service.list_saved("other")) == 1
        for _ in range(2):
            assert restarted.delete("/api/watchlist/movie/41").status_code == 204
        assert refs(restarted) == {("tv", 41)}
        with restarted.app.state.session_factory() as session:
            assert len(WatchlistService(session, CatalogueService(session, None)).list_saved("other")) == 1
