import asyncio
from datetime import timedelta
import logging
from threading import Event
from time import monotonic, sleep

import httpx
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError

from family_cinema import discover_availability
from family_cinema.api.discover_availability import check_source, current_context, warm_settings
from family_cinema.availability_store import AvailabilityStore
from family_cinema.discover_availability import PAGE_SECONDS, DiscoverAvailability, Observation, Source
from family_cinema.availability import utc_now
from family_cinema.main import create_app
from family_cinema.models import HouseholdProfile, TitleRef
from family_cinema.plex_account import PlexAccount
from family_cinema.plex_library import REFRESH_SYNC_SECONDS, token_revision
from family_cinema.providers.budget import ProviderBudget
from family_cinema.settings import SettingsPatch, StreamingPreferences, load_public_settings, patch_public_settings
from family_cinema.settings import save_streaming_preferences, store_provider_key
from ingress_identity import VIEWER_ID, identity_headers, ingress_client
from test_flixtor_lookup import EMAIL, PASSWORD, Feed
from jellyfin_app import app_client as jellyfin_client, connect as connect_jellyfin, store_titles as store_titles_jellyfin
from jellyfin_fixture import JellyfinFixture
from test_plex import ACCOUNT_TOKEN, SERVER_TOKEN, PlexFixture, connect, container, store_titles

API = "/api/discover/availability"
MOVIE = TitleRef(kind="movie", tmdb_id=42)
SERIES = TitleRef(kind="tv", tmdb_id=9)
PLEX = Source("plex", "plex-fixture")
FLIXTOR = Source("flixtor", "flixtor-fixture")
VIEWER = identity_headers(VIEWER_ID, admin=False)


def test_progressive_results_reuse_active_checks_and_hide_unresolved_titles_after_deadline():
    async def scenario():
        now = monotonic()
        release = Event()
        calls = []

        def check(source, ref, refresh, background, deadline):
            calls.append((source, ref))
            if source == FLIXTOR:
                release.wait(5)
            return Observation(included=(source, ref) == (PLEX, MOVIE))

        service = DiscoverAvailability(check, lambda: (0, ()), clock=lambda: now)
        sources = (PLEX, FLIXTOR)
        try:
            first = service.start("viewer", None, sources, [MOVIE, SERIES], False)
            second = service.start("viewer", None, sources, [MOVIE, SERIES], True)
            assert all(item.checking for item in first.items)
            await asyncio.gather(service.inflight[(PLEX, MOVIE)], service.inflight[(PLEX, SERIES)])
            partial = service.read(first.run_id, "viewer", None, sources)
            assert partial.items[0].included and partial.items[1].checking

            now += PAGE_SECONDS
            expired = service.read(second.run_id, "viewer", None, sources)
            assert expired.items[0].included
            assert not expired.items[1].checking and expired.items[1].unverified
            assert calls.count((PLEX, MOVIE)) == calls.count((PLEX, SERIES)) == 1
            assert service.read(first.run_id, "other", None, sources) is None
            assert service.read(first.run_id, "viewer", 12, sources) is None
            assert service.read(first.run_id, "viewer", None, (PLEX,)) is None
        finally:
            release.set()
            await service.close()

    asyncio.run(scenario())


def test_a_forced_check_that_times_out_does_not_restore_the_previous_match():
    async def scenario():
        now = monotonic()
        release = Event()

        def check(_source, _ref, refresh, _background, _deadline):
            if refresh:
                release.wait(5)
            return Observation(included=True)

        service = DiscoverAvailability(check, lambda: (0, ()), clock=lambda: now)
        try:
            service.start("viewer", None, (PLEX,), [MOVIE], False)
            await service.inflight[(PLEX, MOVIE)]
            assert service.start("viewer", None, (PLEX,), [MOVIE], False).items[0].included
            forced = service.start("viewer", None, (PLEX,), [MOVIE], True)
            await asyncio.sleep(0)
            now += PAGE_SECONDS
            release.set()
            await service.inflight[(PLEX, MOVIE)]
            assert service.read(forced.run_id, "viewer", None, (PLEX,)).items[0].unverified
            new = service.start("viewer", None, (PLEX,), [MOVIE], False)
            assert new.items[0].checking and not new.items[0].included
        finally:
            release.set()
            await service.close()

    asyncio.run(scenario())


def test_warming_filters_candidates_by_age_and_expiry_and_reuses_the_refreshed_cache():
    async def scenario():
        now = monotonic()
        calls = []

        def check(source, ref, refresh, background, deadline):
            calls.append((source, ref, refresh, background))
            return Observation(included=background, seconds=600)

        service = DiscoverAvailability(check, lambda: (1800, (PLEX,)), clock=lambda: now)
        try:
            service.start("viewer", None, (PLEX,), [MOVIE], False)
            await service.inflight[(PLEX, MOVIE)]
            await service._warm_source(PLEX, 5, now + 10)
            assert calls == [(PLEX, MOVIE, False, False)]
            now += 600
            await service._warm_source(PLEX, 1800, now + 10)
            warm = service.start("viewer", None, (PLEX,), [MOVIE], False)
            assert warm.items[0].included and not warm.items[0].checking
            assert calls[-1] == (PLEX, MOVIE, True, True)
            now += 3 * 86400
            await service._warm_source(PLEX, 1800, now + 10)
            assert len(calls) == 2
        finally:
            await service.close()

    asyncio.run(scenario())


def wait_for_page(client, first, headers=None):
    first.raise_for_status()
    result = first.json()
    deadline = monotonic() + 4
    while any(item["checking"] for item in result["items"]):
        assert monotonic() < deadline, result
        sleep(0.01)
        response = client.get(f'{API}/{result["run_id"]}', headers=headers)
        response.raise_for_status()
        result = response.json()
    return result


def test_discover_page_accepts_exact_plex_and_flixtor_matches_and_rechecks_hidden_titles(settings):
    fake_plex = PlexFixture()
    feed = Feed()
    feed.search_html = ""
    configured = settings.model_copy(update={
        "ingress_only": True, "flixtor_email": SecretStr(EMAIL), "flixtor_password": SecretStr(PASSWORD),
    })
    app = create_app(configured, plex_transport=httpx.MockTransport(fake_plex),
                     flixtor_transport=httpx.MockTransport(feed))
    with ingress_client(app, headers={"X-Family-Cinema-Plex": "1"}) as client:
        store_titles(app)
        assert warm_settings(app.state)[0] == 1800
        assert all(source.provider != "plex" for source in warm_settings(app.state)[1])
        body = {"titles": [MOVIE.model_dump(), SERIES.model_dump()]}
        cold = wait_for_page(client, client.post(API, json=body, headers=VIEWER), VIEWER)
        assert [item["included"] for item in cold["items"]] == [False, False]
        assert [item["unverified"] for item in cold["items"]] == [False, True]
        assert feed.searches == 1
        assert client.get(f'{API}/{cold["run_id"]}').status_code == 404

        feed.search_html = '<div class="cflip" data-href="/watch/movie/123/fixture"></div>'
        retry = wait_for_page(client, client.post(API, json={**body, "refresh": True}, headers=VIEWER), VIEWER)
        assert retry["items"][0]["included"]
        assert feed.searches == 2

        connect(client, fake_plex)
        assert app.state.plex_library.sync(ProviderBudget()) is True
        assert client.get(f'{API}/{retry["run_id"]}', headers=VIEWER).status_code == 404
        both = wait_for_page(client, client.post(API, json=body, headers=VIEWER), VIEWER)
        assert all(item["included"] for item in both["items"])
        assert ACCOUNT_TOKEN not in str(both) and SERVER_TOKEN not in str(both)

        with app.state.session_factory.begin() as session:
            session.add(HouseholdProfile(id=VIEWER_ID, name="Child", age_limit=1))
        assert client.get(f'{API}/{both["run_id"]}', headers=VIEWER).status_code == 404
        with app.state.session_factory() as session:
            patch_public_settings(session, SettingsPatch(availability_warming_enabled=False))
        # No warming, but the worker still prunes saved results against the current sources.
        interval, sources = warm_settings(app.state)
        assert interval == 0 and [source.provider for source in sources] == ["flixtor"]


def test_plex_checks_make_no_plex_requests_after_sync(settings):
    fake_plex = PlexFixture()
    app = create_app(settings.model_copy(update={"ingress_only": True}), plex_transport=httpx.MockTransport(fake_plex))
    with ingress_client(app, headers={"X-Family-Cinema-Plex": "1"}) as client:
        store_titles(app)
        connect(client, fake_plex)
        assert app.state.plex_library.sync(ProviderBudget()) is True
        fake_plex.calls.clear()
        body = {"titles": [MOVIE.model_dump(), SERIES.model_dump()]}
        page = wait_for_page(client, client.post(API, json=body, headers=VIEWER), VIEWER)
        assert all(item["included"] for item in page["items"])
        assert fake_plex.calls == []


def test_refresh_resyncs_plex_before_checking(settings):
    fake_plex = PlexFixture()
    added = False

    def transport(request):
        response = fake_plex(request)
        if added and request.url.path == "/library/sections/3/all":
            return container(Metadata=[
                {"type": "movie", "ratingKey": "71", "Guid": [{"id": "tmdb://42"}]},
                {"type": "movie", "ratingKey": "73", "Guid": [{"id": "tmdb://55"}]},
            ])
        return response

    app = create_app(settings.model_copy(update={"ingress_only": True}), plex_transport=httpx.MockTransport(transport))
    with ingress_client(app, headers={"X-Family-Cinema-Plex": "1"}) as client:
        connect(client, fake_plex)
        library = app.state.plex_library
        assert library.sync(ProviderBudget()) is True
        added = True
        # A refresh skips a sync that finished in the last REFRESH_SYNC_SECONDS, so age the last one.
        library.clock = lambda: utc_now() + timedelta(seconds=REFRESH_SYNC_SECONDS + 1)
        body = {"titles": [TitleRef(kind="movie", tmdb_id=55).model_dump()]}
        normal = wait_for_page(client, client.post(API, json=body, headers=VIEWER), VIEWER)
        assert not normal["items"][0]["included"]
        assert normal["items"][0]["unverified"]  # the fixture's never-synced server makes the miss unverified
        refreshed = wait_for_page(client, client.post(API, json={**body, "refresh": True}, headers=VIEWER), VIEWER)
        assert refreshed["items"][0]["included"]


def test_regional_offers_count_only_enabled_services_and_keep_paid_separate(settings):
    calls = []

    def watch_providers(request):
        title = int(request.url.path.split("/")[3])
        calls.append(title)
        market = {
            41: {"rent": [{"provider_id": 2, "provider_name": "Apple TV Store"}]},
            42: {"ads": [{"provider_id": 1796, "provider_name": "Netflix Standard with Ads"}]},
            43: {"flatrate": [{"provider_id": 337, "provider_name": "Disney Plus"}]},
        }[title]
        return httpx.Response(200, json={"id": title, "results": {"IS": market}})

    app = create_app(settings, tmdb_transport=httpx.MockTransport(watch_providers))
    with ingress_client(app) as client:
        with app.state.session_factory() as session:
            store_provider_key(session, "tmdb", SecretStr("fixture-key"))
        body = {"titles": [{"kind": "movie", "tmdb_id": title} for title in (41, 42, 43)]}
        assert client.post(API, json=body).json()["configured"] is False
        assert not calls
        with app.state.session_factory() as session:
            public = load_public_settings(session)
            save_streaming_preferences(session, public, StreamingPreferences(enabled_services=["apple_tv", "netflix"]))
        result = wait_for_page(client, client.post(API, json=body))
        assert [(item["included"], item["paid"]) for item in result["items"]] == [
            (False, True), (True, False), (False, False),
        ]
        assert sorted(calls) == [41, 42, 43]
        warm = client.post(API, json=body).json()
        assert warm["items"] == result["items"]
        assert sorted(calls) == [41, 42, 43]


def test_flixtor_results_survive_a_new_service_instance(settings):
    from family_cinema.availability_store import AvailabilityStore
    from family_cinema.db import create_database, make_session_factory, migrate

    engine = create_database(settings.data_dir)
    migrate(engine)
    store = AvailabilityStore(make_session_factory(engine))

    async def scenario():
        calls = []

        def check(source, ref, refresh, background, deadline):
            calls.append((source, ref))
            return Observation(included=True, seconds=21600)

        first = DiscoverAvailability(check, lambda: (0, ()), store=store)
        page = first.start("viewer", None, (FLIXTOR,), [MOVIE], False)
        assert page.items[0].checking
        await first.inflight[(FLIXTOR, MOVIE)]
        await first.close()
        assert len(calls) == 1

        second = DiscoverAvailability(check, lambda: (0, ()), store=store)
        await second.load()
        page = second.start("viewer", None, (FLIXTOR,), [MOVIE], False)
        assert page.items[0].included and not page.items[0].checking
        assert len(calls) == 1
        await second.close()

    asyncio.run(scenario())


def plex_source(app) -> Source:
    with app.state.session_factory() as session:
        return Source("plex", token_revision(session.get(PlexAccount, 1).token_ciphertext))


def legacy_plex(fake):
    """The fixture library plus a movie from the legacy IMDb agent, with no TMDB ID."""
    def transport(request):
        response = fake(request)
        if request.url.path == "/library/sections/3/all":
            return container(Metadata=[
                {"type": "movie", "ratingKey": "71", "Guid": [{"id": "tmdb://42"}]},
                {"type": "movie", "ratingKey": "74", "Guid": [{"id": "imdb://tt0000077"}]},
            ])
        return response
    return transport


def tmdb_movie_77(calls):
    def transport(request):
        calls.append(request.url.path)
        assert request.url.path == "/3/movie/77"
        return httpx.Response(200, json={
            "id": 77, "title": "Legacy movie", "release_date": "2001-01-01",
            "external_ids": {"imdb_id": "tt0000077"},
        })
    return transport


def test_plex_imdb_only_items_match_titles_without_cached_details(settings):
    fake_plex = PlexFixture()
    tmdb_calls = []
    app = create_app(settings.model_copy(update={"ingress_only": True}),
                     plex_transport=httpx.MockTransport(legacy_plex(fake_plex)),
                     tmdb_transport=httpx.MockTransport(tmdb_movie_77(tmdb_calls)))
    legacy = TitleRef(kind="movie", tmdb_id=77)
    with ingress_client(app, headers={"X-Family-Cinema-Plex": "1"}) as client:
        with app.state.session_factory() as session:
            store_provider_key(session, "tmdb", SecretStr("fixture-key"))
        connect(client, fake_plex)
        assert app.state.plex_library.sync(ProviderBudget()) is True
        fake_plex.calls.clear()
        source = plex_source(app)
        assert check_source(app.state, source, legacy, False, False, monotonic() + 12).included
        assert tmdb_calls == ["/3/movie/77"]
        assert check_source(app.state, source, legacy, False, False, monotonic() + 12).included
        assert tmdb_calls == ["/3/movie/77"]
        assert check_source(app.state, source, MOVIE, False, False, monotonic() + 12).included
        assert tmdb_calls == ["/3/movie/77"]
        assert fake_plex.calls == []


def test_plex_misses_fetch_no_details_when_every_item_has_a_tmdb_id(settings):
    fake_plex = PlexFixture()
    tmdb_calls = []
    app = create_app(settings.model_copy(update={"ingress_only": True}),
                     plex_transport=httpx.MockTransport(fake_plex),
                     tmdb_transport=httpx.MockTransport(tmdb_movie_77(tmdb_calls)))
    with ingress_client(app, headers={"X-Family-Cinema-Plex": "1"}) as client:
        with app.state.session_factory() as session:
            store_provider_key(session, "tmdb", SecretStr("fixture-key"))
        connect(client, fake_plex)
        assert app.state.plex_library.sync(ProviderBudget()) is True
        observation = check_source(app.state, plex_source(app), TitleRef(kind="movie", tmdb_id=77), False, False,
                                   monotonic() + 12)
        assert not observation.included
        assert tmdb_calls == []


def test_refresh_leaves_a_requested_sync_to_the_worker(settings, monkeypatch):
    fake_plex = PlexFixture()
    app = create_app(settings.model_copy(update={"ingress_only": True}), plex_transport=httpx.MockTransport(fake_plex))
    with ingress_client(app, headers={"X-Family-Cinema-Plex": "1"}) as client:
        connect(client, fake_plex)
        library = app.state.plex_library
        assert library.sync(ProviderBudget()) is True
        syncs = []
        monkeypatch.setattr(library, "sync", lambda budget, *, max_age=0: syncs.append(max_age) or False)
        source = plex_source(app)
        # The first title's refresh sync is cut short, so the worker is asked to finish it.
        assert check_source(app.state, source, MOVIE, True, False, monotonic() + 12).included
        assert syncs == [REFRESH_SYNC_SECONDS] and library.sync_requested
        # Later titles answer from the stored copy instead of starting another doomed sync.
        assert check_source(app.state, source, MOVIE, True, False, monotonic() + 12).included
        assert syncs == [REFRESH_SYNC_SECONDS]


def test_legacy_detail_fetch_gets_time_after_a_long_refresh_sync(settings, monkeypatch):
    fake_plex = PlexFixture()
    tmdb_calls = []
    app = create_app(settings.model_copy(update={"ingress_only": True}),
                     plex_transport=httpx.MockTransport(legacy_plex(fake_plex)),
                     tmdb_transport=httpx.MockTransport(tmdb_movie_77(tmdb_calls)))
    with ingress_client(app, headers={"X-Family-Cinema-Plex": "1"}) as client:
        with app.state.session_factory() as session:
            store_provider_key(session, "tmdb", SecretStr("fixture-key"))
        connect(client, fake_plex)
        library = app.state.plex_library
        assert library.sync(ProviderBudget()) is True

        def slow_sync(budget, *, max_age=0):
            sleep(0.3)  # outlasts the title's own lookup deadline below
            return True

        monkeypatch.setattr(library, "sync", slow_sync)
        legacy = TitleRef(kind="movie", tmdb_id=77)
        assert check_source(app.state, plex_source(app), legacy, True, False, monotonic() + 0.1).included
        assert tmdb_calls == ["/3/movie/77"]


def test_discover_check_continues_when_recent_titles_cannot_be_recorded(settings, caplog):
    feed = Feed()
    feed.search_html = ""
    configured = settings.model_copy(update={
        "ingress_only": True, "flixtor_email": SecretStr(EMAIL), "flixtor_password": SecretStr(PASSWORD),
    })
    app = create_app(configured, flixtor_transport=httpx.MockTransport(feed))
    with ingress_client(app) as client:
        store_titles(app)

        def touch(source, refs):
            raise SQLAlchemyError("synthetic failure")

        app.state.availability_store.touch = touch
        with caplog.at_level(logging.WARNING):
            page = wait_for_page(client, client.post(API, json={"titles": [MOVIE.model_dump()]}, headers=VIEWER),
                                 VIEWER)
        assert not page["items"][0]["included"]
        assert "Discover availability could not record recent titles" in caplog.text
        assert "synthetic failure" not in caplog.text


def test_app_starts_when_saved_results_cannot_be_loaded(settings, caplog, monkeypatch):
    def load(self):
        raise SQLAlchemyError("synthetic failure")

    monkeypatch.setattr(AvailabilityStore, "load", load)
    app = create_app(settings)
    with caplog.at_level(logging.WARNING), ingress_client(app) as client:
        assert client.post(API, json={"titles": [MOVIE.model_dump()]}).json()["configured"] is False
    assert "Discover availability could not load saved results" in caplog.text
    assert "synthetic failure" not in caplog.text


def test_zero_second_results_stay_out_of_the_cache():
    async def scenario():
        service = DiscoverAvailability(lambda *_: Observation(included=True, seconds=0), lambda: (0, ()))
        try:
            service.start("viewer", None, (PLEX,), [MOVIE], False)
            assert (await service.inflight[(PLEX, MOVIE)]).included
            assert (PLEX, MOVIE) not in service.cache
        finally:
            await service.close()

    asyncio.run(scenario())


def test_worker_prunes_saved_results_when_warming_is_off(settings, monkeypatch):
    from family_cinema.db import create_database, make_session_factory, migrate

    monkeypatch.setattr(discover_availability, "WARM_TICK_SECONDS", 0.01)
    engine = create_database(settings.data_dir)
    migrate(engine)
    store = AvailabilityStore(make_session_factory(engine))
    store.save(Source("flixtor", "old"), MOVIE, Observation(included=True, seconds=21600))
    store.save(FLIXTOR, SERIES, Observation(included=True, seconds=21600))

    async def prune_with(sources, expected):
        service = DiscoverAvailability(lambda *_: None, lambda: (0, sources), store=store)
        task = asyncio.create_task(service.worker())
        try:
            for _ in range(500):
                if [item.ref for item in await asyncio.to_thread(store.load)] == expected:
                    return True
                await asyncio.sleep(0.01)
            return False
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert asyncio.run(prune_with((FLIXTOR,), [SERIES]))
    assert asyncio.run(prune_with((), []))


def test_jellyfin_source_reads_stored_copy(settings):
    fake = JellyfinFixture()
    with jellyfin_client(settings, fake) as client:
        app = client.app
        store_titles_jellyfin(app)
        assert all(source.provider != "jellyfin" for source in current_context(app.state, VIEWER_ID)[1])
        connect_jellyfin(client)
        sources = current_context(app.state, VIEWER_ID)[1]
        assert [source.provider for source in sources] == ["jellyfin"]
        assert all(source.provider != "jellyfin" for source in warm_settings(app.state)[1])
        body = {"titles": [MOVIE.model_dump(), SERIES.model_dump()]}
        cold = wait_for_page(client, client.post(API, json=body, headers=VIEWER), VIEWER)
        assert [item["unverified"] for item in cold["items"]] == [True, True]
        assert app.state.jellyfin_library.sync(ProviderBudget()) is True
        fake.calls.clear()
        page = wait_for_page(client, client.post(API, json=body, headers=VIEWER), VIEWER)
        assert all(item["included"] for item in page["items"])
        assert fake.calls == []
        # Stored results are not cached in memory, so a later sync shows up on the next check.
        assert not any(source.provider == "jellyfin" for source, _ in app.state.discover_availability.cache)
        absent = check_source(app.state, sources[0], TitleRef(kind="movie", tmdb_id=555), False, False, monotonic() + 12)
        assert absent == Observation(seconds=0)
