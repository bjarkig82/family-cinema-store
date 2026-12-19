import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from family_cinema.availability_store import AvailabilityStore
from family_cinema.db import create_database, make_session_factory, migrate
from family_cinema.discover_availability import RECENT_SECONDS, UNVERIFIED, DiscoverAvailability, Observation, Source
from family_cinema.models import TitleRef

MOVIE = TitleRef(kind="movie", tmdb_id=42)
FLIXTOR = Source("flixtor", "flixtor-fixture")


class Clock:
    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(settings, clock):
    engine = create_database(settings.data_dir)
    migrate(engine)
    return AvailabilityStore(make_session_factory(engine), clock=clock)


def test_saved_results_reload_with_remaining_time(store, clock):
    store.save(FLIXTOR, MOVIE, Observation(included=True, seconds=21600))
    clock.now += timedelta(hours=1)
    [stored] = store.load()
    assert stored.source == FLIXTOR and stored.ref == MOVIE
    assert stored.observation.included
    assert stored.expires_in == 18000


def test_unverified_results_are_not_saved(store):
    store.save(FLIXTOR, MOVIE, UNVERIFIED)
    assert store.load() == []


def test_other_revision_rows_are_ignored_and_pruned(store):
    store.save(Source("flixtor", "old"), MOVIE, Observation(included=True, seconds=21600))
    assert store.prune((Source("flixtor", "new"),)) == 1
    assert store.load() == []


def test_touch_keeps_titles_recent_for_two_days(store, clock):
    store.touch(FLIXTOR, [MOVIE])
    [stored] = store.load()
    assert stored.seen_ago == 0 and stored.observation is None
    clock.now += timedelta(seconds=RECENT_SECONDS + 1)
    assert store.load() == []
    assert store.prune((FLIXTOR,)) == 1


def test_touch_keeps_a_saved_result_and_a_save_keeps_last_seen(store, clock):
    store.save(FLIXTOR, MOVIE, Observation(included=True, seconds=21600))
    clock.now += timedelta(hours=1)
    store.touch(FLIXTOR, [MOVIE])
    clock.now += timedelta(hours=1)
    store.save(FLIXTOR, MOVIE, Observation(seconds=900))
    [stored] = store.load()
    assert not stored.observation.included
    assert stored.expires_in == 900
    assert stored.seen_ago == 3600


def test_expired_unseen_rows_are_pruned(store, clock):
    store.save(FLIXTOR, MOVIE, Observation(seconds=900))
    clock.now += timedelta(seconds=901)
    assert store.prune((FLIXTOR,)) == 1


def test_load_restores_recent_titles_so_warming_continues(store):
    store.touch(FLIXTOR, [MOVIE])

    async def scenario():
        service = DiscoverAvailability(lambda *_: None, lambda: (0, ()), store=store)
        await service.load()
        return service

    service = asyncio.run(scenario())
    assert list(service.recent) == [MOVIE]
    assert (FLIXTOR, MOVIE) not in service.cache
