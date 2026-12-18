import asyncio
from datetime import timedelta
from threading import Event
from time import monotonic, sleep

import httpx
from pydantic import SecretStr

from family_cinema.api.discover_availability import warm_settings
from family_cinema.discover_availability import PAGE_SECONDS, DiscoverAvailability, Observation, Source
from family_cinema.availability import utc_now
from family_cinema.main import create_app
from family_cinema.models import HouseholdProfile, TitleRef
from family_cinema.plex_library import REFRESH_SYNC_SECONDS
from family_cinema.providers.budget import ProviderBudget
from family_cinema.settings import SettingsPatch, StreamingPreferences, load_public_settings, patch_public_settings
from family_cinema.settings import save_streaming_preferences, store_provider_key
from ingress_identity import VIEWER_ID, identity_headers, ingress_client
from test_flixtor_lookup import EMAIL, PASSWORD, Feed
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
        assert warm_settings(app.state) == (0, ())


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
