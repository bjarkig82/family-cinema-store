import asyncio
from datetime import timedelta
from hashlib import sha256
import threading
import time

import httpx
from pydantic import SecretStr
from sqlalchemy import func, select
from test_plex import ACCOUNT_TOKEN, ORIGIN, PlexFixture, app_client, connect, container, store_titles

from family_cinema import plex_library
from family_cinema.api.discover_availability import check_source
from family_cinema.availability import utc_now
from family_cinema.discover_availability import Source
from family_cinema.models import Attribution, CatalogueDetailRecord, ExternalIds, TitleDetail, TitleRef
from family_cinema.plex_account import PlexAccount, save_plex_token
from family_cinema.plex_library import (
    REFRESH_SYNC_SECONDS, PlexLibraryItemRecord, PlexLibrarySyncRecord, token_revision,
)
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


def test_library_items_drop_ids_too_large_to_store():
    def fake(request):
        return httpx.Response(200, json={"MediaContainer": {"Metadata": [
            {"type": "movie", "ratingKey": "5", "Guid": [{"id": "tmdb://2147483648"}, {"id": "imdb://tt0000005"}]},
            {"type": "movie", "ratingKey": "6", "Guid": [{"id": "tmdb://99999999999999999999"}]},
            {"type": "movie", "ratingKey": "7", "Guid": [{"id": "tmdb://2147483647"}]},
        ]}})

    client = PlexClient(httpx.MockTransport(fake))
    server = PlexServer("friend", "Friend", SecretStr("synthetic-server-secret"), (ORIGIN,))
    items = list(client.library_items(server, ORIGIN, LibrarySection("9", "movie", None), CLIENT_ID,
                                      ProviderBudget()))
    assert items == [LibraryItem("5", "movie", None, "tt0000005", None), LibraryItem("6", "movie", None, None, None),
                     LibraryItem("7", "movie", 2147483647, None, None)]


def test_library_listing_pages_allow_slower_responses_than_other_plex_requests():
    reads = {}

    def fake(request):
        reads[request.url.path] = request.extensions["timeout"]["read"]
        if request.url.path == "/library/sections":
            return httpx.Response(200, json={"MediaContainer": {"Directory": [{"key": "9", "type": "movie"}]}})
        return httpx.Response(200, json={"MediaContainer": {"Metadata": []}})

    client = PlexClient(httpx.MockTransport(fake))
    server = PlexServer("friend", "Friend", SecretStr("synthetic-server-secret"), (ORIGIN,))
    budget = ProviderBudget()
    origin, [section] = client.library_sections(server, CLIENT_ID, budget)
    assert list(client.library_items(server, origin, section, CLIENT_ID, budget)) == []
    assert reads == {"/library/sections": 3, "/library/sections/9/all": 10}


MOVIE_42 = TitleRef(kind="movie", tmdb_id=42)
SERIES_9 = TitleRef(kind="tv", tmdb_id=9)
MOVIE_7 = TitleRef(kind="movie", tmdb_id=7)


def details(app) -> dict[TitleRef, TitleDetail]:
    store_titles(app)
    with app.state.session_factory() as session:
        records = session.scalars(select(CatalogueDetailRecord)).all()
        return {TitleRef(kind=row.kind, tmdb_id=row.tmdb_id): TitleDetail.model_validate_json(row.payload)
                for row in records}


def revision(app) -> str:
    with app.state.session_factory() as session:
        return token_revision(session.get(PlexAccount, 1).token_ciphertext)


def snapshot(app):
    with app.state.session_factory() as session:
        items = sorted((row.server_id, row.rating_key, row.section_key, row.kind, row.tmdb_id, row.imdb_id,
                        row.tvdb_id) for row in session.scalars(select(PlexLibraryItemRecord)))
        syncs = {row.server_id: (row.token_revision, row.status, row.synced_at, row.sections)
                 for row in session.scalars(select(PlexLibrarySyncRecord))}
        return items, syncs


def row_counts(app) -> tuple[int, int]:
    with app.state.session_factory() as session:
        return (session.scalar(select(func.count()).select_from(PlexLibraryItemRecord)),
                session.scalar(select(func.count()).select_from(PlexLibrarySyncRecord)))


def listings(fake) -> list[str]:
    return [path for _, path, _ in fake.calls if path.startswith("/library/sections/") and path.endswith("/all")]


def test_token_revision_matches_the_discover_source_revision():
    assert token_revision(b"synthetic-ciphertext") == sha256(b"synthetic-ciphertext").hexdigest()


def test_sync_stores_items_and_lookup_matches_by_any_id(settings):
    fake = PlexFixture()
    with app_client(settings, fake) as client:
        connect(client, fake)
        known = details(client.app)
        library = client.app.state.plex_library
        assert library.sync(ProviderBudget()) is True
        current = revision(client.app)
        items, syncs = snapshot(client.app)
        assert items == [
            ("friend", "1", "1", "movie", 999, "tt0000042", None),
            ("friend", "71", "3", "movie", 42, None, None),
            ("friend", "72", "2", "tv", None, None, 1234),
        ]
        assert syncs["friend"][:2] == (current, "ok") and syncs["friend"][2] is not None
        assert syncs["offline"][:3] == (current, "failed", None)

        fake.calls.clear()
        assert library.lookup(MOVIE_42, known[MOVIE_42], current) == "found"
        assert library.lookup(MOVIE_42, None, current) == "found"
        assert library.lookup(SERIES_9, known[SERIES_9], current) == "found"
        assert library.lookup(SERIES_9, None, current) == "unverified"
        assert library.lookup(MOVIE_42, known[MOVIE_42], "other-revision") == "unverified"
        assert not any(host.endswith("plex.direct") for host, _, _ in fake.calls)
        assert fake.calls == []


LEGACY_MOVIE = TitleRef(kind="movie", tmdb_id=77)


def legacy_library(fake):
    """The fixture library plus a movie from the legacy IMDb agent, with no TMDB ID."""
    def transport(request):
        response = fake(request)
        if request.url.path == "/library/sections/3/all":
            return container(Metadata=[
                {"type": "movie", "ratingKey": "71", "Guid": [{"id": "tmdb://42"}]},
                {"type": "movie", "ratingKey": "74", "guid": "com.plexapp.agents.imdb://tt0000077?lang=en"},
            ])
        return response
    return transport


def movie_detail(ref: TitleRef, imdb_id: str) -> TitleDetail:
    source = "https://www.themoviedb.org/"
    return TitleDetail(ref=ref, title="Legacy Movie", source_url=source, certifications={},
                       external_ids=ExternalIds(imdb_id=imdb_id),
                       attribution=Attribution(provider="tmdb", source_url=source, notice="TMDB"))


def test_lookup_matches_an_imdb_only_item_by_the_cached_detail(settings):
    fake = PlexFixture()
    with app_client(settings, legacy_library(fake)) as client:
        connect(client, fake)
        library = client.app.state.plex_library
        assert library.sync(ProviderBudget()) is True
        current = revision(client.app)
        assert library.lookup(LEGACY_MOVIE, movie_detail(LEGACY_MOVIE, "tt0000077"), current) == "found"
        assert library.lookup(LEGACY_MOVIE, movie_detail(LEGACY_MOVIE, "tt0000078"), current) == "unverified"
        assert library.lookup(LEGACY_MOVIE, None, current) == "unverified"
        assert library.has_items_without_tmdb("movie", current)
        assert not library.has_items_without_tmdb("movie", "other-revision")


def test_items_without_tmdb_are_counted_per_kind(settings):
    fake = PlexFixture()
    with app_client(settings, fake) as client:
        connect(client, fake)
        library = client.app.state.plex_library
        assert library.sync(ProviderBudget()) is True
        current = revision(client.app)
        assert not library.has_items_without_tmdb("movie", current)
        assert library.has_items_without_tmdb("tv", current)


def test_never_synced_server_makes_misses_unverified(settings):
    fake = PlexFixture()
    drop_offline = False

    def transport(request):
        response = fake(request)
        if drop_offline and request.url.host == "clients.plex.tv" and response.status_code == 200:
            servers = [row for row in response.json() if row["clientIdentifier"] != "offline"]
            return httpx.Response(200, json=servers)
        return response

    with app_client(settings, transport) as client:
        connect(client, fake)
        library = client.app.state.plex_library
        assert library.sync(ProviderBudget()) is True
        current = revision(client.app)
        assert library.lookup(MOVIE_7, None, current) == "unverified"

        drop_offline = True
        assert library.sync(ProviderBudget()) is True
        assert set(snapshot(client.app)[1]) == {"friend"}
        assert library.lookup(MOVIE_7, None, current) == "not_found"
        assert library.lookup(MOVIE_42, None, current) == "found"


def test_unchanged_sections_are_not_listed_again(settings):
    fake = PlexFixture()
    fake.changed_at = 100
    with app_client(settings, fake) as client:
        connect(client, fake)
        library = client.app.state.plex_library
        assert library.sync(ProviderBudget()) is True
        assert sorted(listings(fake)) == ["/library/sections/1/all", "/library/sections/2/all",
                                          "/library/sections/3/all"]
        before = snapshot(client.app)
        assert before[1]["friend"][3] == '{"1": 100, "2": 100, "3": 100}'

        fake.calls.clear()
        assert library.sync(ProviderBudget(), max_age=0) is True
        assert "/library/sections" in [path for _, path, _ in fake.calls]
        assert listings(fake) == []
        assert snapshot(client.app)[0] == before[0]
        assert library.lookup(MOVIE_42, None, revision(client.app)) == "found"

        fake.changed_at = 101
        fake.calls.clear()
        assert library.sync(ProviderBudget()) is True
        assert len(listings(fake)) == 3


def test_sync_failure_mid_section_keeps_previous_rows(settings):
    fake = PlexFixture()
    failing = False

    def transport(request):
        if failing and request.url.path == "/library/sections/3/all":
            fake.calls.append((request.url.host, request.url.path, dict(request.url.params)))
            if request.headers["x-plex-container-start"] == "0":
                return container(offset=0, totalSize=2, Metadata=[
                    {"type": "movie", "ratingKey": "90", "Guid": [{"id": "tmdb://90"}]},
                ])
            return httpx.Response(503)
        return fake(request)

    with app_client(settings, transport) as client:
        connect(client, fake)
        library = client.app.state.plex_library
        assert library.sync(ProviderBudget()) is True
        before_items, before_syncs = snapshot(client.app)

        failing = True
        fake.calls.clear()
        assert library.sync(ProviderBudget()) is True
        assert listings(fake).count("/library/sections/3/all") == 2
        items, syncs = snapshot(client.app)
        assert items == before_items
        assert syncs["friend"] == (before_syncs["friend"][0], "failed", *before_syncs["friend"][2:])
        current = revision(client.app)
        assert library.lookup(MOVIE_42, None, current) == "found"
        assert library.lookup(TitleRef(kind="movie", tmdb_id=90), None, current) == "unverified"

        expired = ProviderBudget()
        expired.deadline = time.monotonic() - 1
        failing = False
        assert library.sync(expired) is False
        assert snapshot(client.app) == (items, syncs)


def test_unauthorized_sync_expires_token_and_clears_rows(settings):
    fake = PlexFixture()
    with app_client(settings, fake) as client:
        connect(client, fake)
        library = client.app.state.plex_library
        assert library.sync(ProviderBudget()) is True
        assert row_counts(client.app) == (3, 2)

        fake.revoked = True
        assert library.sync(ProviderBudget()) is False
        with client.app.state.session_factory() as session:
            account = session.get(PlexAccount, 1)
            assert account.status == "reauthorization_required"
            assert account.token_ciphertext is None
        assert row_counts(client.app) == (0, 0)
        assert library.sync(ProviderBudget()) is True
        assert row_counts(client.app) == (0, 0)


def test_sync_cut_short_by_its_deadline_does_not_skip_the_next_refresh(settings):
    fake = PlexFixture()
    budget = ProviderBudget()

    def transport(request):
        if request.url.path == "/library/sections/2/all":
            budget.deadline = time.monotonic() - 1
        return fake(request)

    with app_client(settings, transport) as client:
        connect(client, fake)
        library = client.app.state.plex_library
        assert library.sync(budget, max_age=REFRESH_SYNC_SECONDS) is False
        fake.calls.clear()
        assert library.sync(ProviderBudget(), max_age=REFRESH_SYNC_SECONDS) is True
        assert len(listings(fake)) == 3

        # An unreachable server still completes the sync, so the next refresh skips it.
        fake.calls.clear()
        assert library.sync(ProviderBudget(), max_age=REFRESH_SYNC_SECONDS) is True
        assert listings(fake) == []


def idle_app_worker(monkeypatch):
    """Keep the app's own library worker out of the way and return the real one for a test to drive."""
    monkeypatch.setattr(plex_library, "WARM_TICK_SECONDS", 0.01)
    worker = plex_library.PlexLibrary.worker

    async def idle(self, schedule):
        await asyncio.Event().wait()

    monkeypatch.setattr(plex_library.PlexLibrary, "worker", idle)
    return worker


async def wait_for(condition):
    for _ in range(500):
        if await asyncio.to_thread(condition):
            return True
        await asyncio.sleep(0.01)
    return False


def sync_revisions(app) -> set[str]:
    with app.state.session_factory() as session:
        return set(session.scalars(select(PlexLibrarySyncRecord.token_revision)))


def test_worker_resyncs_after_the_token_is_saved_again_in_place(settings, monkeypatch):
    worker = idle_app_worker(monkeypatch)
    fake = PlexFixture()
    with app_client(settings, fake) as client:
        connect(client, fake)
        app = client.app
        library = app.state.plex_library
        old = revision(app)

        async def scenario():
            task = asyncio.create_task(worker(library, lambda: 0))
            try:
                assert await wait_for(lambda: row_counts(app) == (3, 2))
                assert sync_revisions(app) == {old}
                with app.state.session_factory.begin() as session:
                    save_plex_token(session, app.state.settings.data_dir, session.get(PlexAccount, 1),
                                    SecretStr(ACCOUNT_TOKEN))
                new = revision(app)
                assert new != old
                assert await wait_for(lambda: sync_revisions(app) == {new} and row_counts(app) == (3, 2))
                assert library.lookup(MOVIE_42, None, new) == "found"
                assert library.lookup(MOVIE_42, None, old) == "unverified"
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        asyncio.run(scenario())
        assert len(listings(fake)) == 6


def test_a_failed_refresh_sync_makes_the_worker_sync_on_its_next_tick(settings, monkeypatch):
    worker = idle_app_worker(monkeypatch)
    fake = PlexFixture()
    # Fail only the refresh's own server request. Failing until the test flips a flag let the
    # worker pick up the requested sync in between and fail its only retry.
    failures_left = 0
    failed = []

    def transport(request):
        nonlocal failures_left
        if failures_left and request.url.host == "clients.plex.tv":
            failures_left -= 1
            failed.append(request.url.path)
            return httpx.Response(503)
        return fake(request)

    with app_client(settings, transport) as client:
        connect(client, fake)
        app = client.app
        library = app.state.plex_library

        async def scenario():
            nonlocal failures_left
            task = asyncio.create_task(worker(library, lambda: 0))
            try:
                assert await wait_for(lambda: row_counts(app) == (3, 2))
                # Age the worker's sync so the refresh does not skip it.
                library.clock = lambda: utc_now() + timedelta(seconds=REFRESH_SYNC_SECONDS + 1)
                failures_left = 1
                fake.calls.clear()
                observation = await asyncio.to_thread(
                    check_source, app.state, Source("plex", revision(app)), MOVIE_42, True, False,
                    time.monotonic() + 12)
                assert observation.included
                # The refresh's sync stopped at its failed server request, so any listing is the worker's.
                assert failed == ["/api/v2/resources"]
                assert await wait_for(lambda: len(listings(fake)) == 3)
                assert fake.calls[0][:2] == ("clients.plex.tv", "/api/v2/resources")
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        asyncio.run(scenario())


def test_worker_clears_rows_after_disconnect(settings, monkeypatch):
    worker = idle_app_worker(monkeypatch)
    fake = PlexFixture()
    with app_client(settings, fake) as client:
        connect(client, fake)
        library = client.app.state.plex_library
        schedules = []

        def schedule():
            schedules.append(1)
            return 0

        async def scenario():
            task = asyncio.create_task(worker(library, schedule))
            try:
                assert await wait_for(lambda: row_counts(client.app) == (3, 2))
                with client.app.state.session_factory.begin() as session:
                    session.get(PlexAccount, 1).token_ciphertext = None
                assert await wait_for(lambda: row_counts(client.app) == (0, 0))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        asyncio.run(scenario())
        assert len(listings(fake)) == 3
        assert row_counts(client.app) == (0, 0)


def test_concurrent_refresh_syncs_share_one_listing(settings):
    fake = PlexFixture()
    entered, release = threading.Event(), threading.Event()

    def transport(request):
        if request.url.path == "/library/sections/1/all" and not entered.is_set():
            entered.set()
            release.wait(5)
        return fake(request)

    with app_client(settings, transport) as client:
        connect(client, fake)
        library = client.app.state.plex_library
        results = []

        def refresh():
            results.append(library.sync(ProviderBudget(), max_age=REFRESH_SYNC_SECONDS))

        first = threading.Thread(target=refresh)
        first.start()
        assert entered.wait(5)
        second = threading.Thread(target=refresh)
        second.start()
        time.sleep(0.2)
        assert second.is_alive()
        release.set()
        first.join(5)
        second.join(5)
        assert results == [True, True]
        assert sorted(listings(fake)) == ["/library/sections/1/all", "/library/sections/2/all",
                                          "/library/sections/3/all"]
        assert [path for _, path, _ in fake.calls].count("/library/sections") == 1
