import httpx
from pydantic import SecretStr
from test_plex import ACCOUNT_TOKEN, ORIGIN, PlexFixture

from family_cinema.providers.budget import ProviderBudget
from family_cinema.providers.plex import (
    LibraryItem, LibrarySection, PlexClient, PlexServer, ids_match, item_ids,
)

CLIENT_ID = "synthetic-client"


def test_item_ids_reads_modern_and_legacy_guids():
    assert item_ids({"Guid": [{"id": "tmdb://42"}, {"id": "imdb://tt0000042"}]}) == {"tmdb": "42", "imdb": "tt0000042"}
    assert item_ids({"guid": "com.plexapp.agents.thetvdb://1234?lang=en", "Guid": []}) == {"tvdb": "1234"}


def test_item_ids_drops_a_provider_with_two_different_ids():
    assert item_ids({"Guid": [{"id": "tmdb://1"}, {"id": "tmdb://2"}, {"id": "imdb://tt0000042"}]}) == {
        "imdb": "tt0000042",
    }
    assert item_ids({"Guid": [{"id": "tmdb://1"}, {"id": "tmdb://1"}]}) == {"tmdb": "1"}


def test_conflicting_ids_do_not_match():
    assert not ids_match({"tmdb": "999", "imdb": "tt0000042"}, {"tmdb": "42", "imdb": "tt0000042"})
    assert ids_match({"imdb": "tt0000042"}, {"tmdb": "42", "imdb": "tt0000042"})
    assert not ids_match({"tvdb": "1"}, {"tmdb": "42"})


def test_library_listing_pages_whole_sections_with_guids():
    fake = PlexFixture()
    client = PlexClient(httpx.MockTransport(fake))
    budget = ProviderBudget()
    servers = client.servers(CLIENT_ID, SecretStr(ACCOUNT_TOKEN), budget)
    server = next(server for server in servers if server.id == "friend")
    assert isinstance(server, PlexServer)
    origin, sections = client.library_sections(server, CLIENT_ID, budget)
    assert origin == ORIGIN
    assert [(section.key, section.kind) for section in sections] == [("1", "movie"), ("2", "tv"), ("3", "movie")]
    assert all(section.changed_at is None for section in sections)

    fake.calls.clear()
    items = {section.key: list(client.library_items(server, origin, section, CLIENT_ID, budget))
             for section in sections}
    assert items["3"] == [LibraryItem("71", "movie", 42, None, None)]
    assert items["1"] == [LibraryItem("1", "movie", 999, "tt0000042", None)]
    assert items["2"] == [LibraryItem("72", "tv", None, None, 1234)]
    listing = [params for _, path, params in fake.calls if path.endswith("/all")]
    assert len(listing) == 3
    assert all(params == {"includeGuids": "1"} for params in listing)


def test_library_sections_report_content_changed_at():
    fake = PlexFixture()
    fake.changed_at = 1700000000
    client = PlexClient(httpx.MockTransport(fake))
    budget = ProviderBudget()
    server = next(server for server in client.servers(CLIENT_ID, SecretStr(ACCOUNT_TOKEN), budget)
                  if server.id == "friend")
    _, sections = client.library_sections(server, CLIENT_ID, budget)
    assert sections == [LibrarySection("1", "movie", 1700000000), LibrarySection("2", "tv", 1700000000),
                        LibrarySection("3", "movie", 1700000000)]


def test_library_items_use_the_library_page_size_header():
    sizes = []

    def fake(request):
        if request.url.path == "/library/sections/9/all":
            sizes.append(request.headers["x-plex-container-size"])
            return httpx.Response(200, json={"MediaContainer": {"Metadata": [
                {"type": "movie", "ratingKey": "5", "Guid": [{"id": "tmdb://7"}]},
                {"type": "show", "ratingKey": "6", "Guid": [{"id": "tmdb://8"}]},
                {"type": "movie", "ratingKey": "0", "Guid": [{"id": "tmdb://9"}]},
                {"type": "movie", "ratingKey": "10", "Guid": []},
            ]}})
        raise AssertionError(request.url.path)

    client = PlexClient(httpx.MockTransport(fake))
    server = PlexServer("friend", "Friend", SecretStr("synthetic-server-secret"), (ORIGIN,))
    items = list(client.library_items(server, ORIGIN, LibrarySection("9", "movie", None), CLIENT_ID,
                                      ProviderBudget()))
    assert items == [LibraryItem("5", "movie", 7, None, None)]
    assert sizes == ["200"]
