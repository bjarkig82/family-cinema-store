from datetime import UTC, datetime, timedelta

import pytest

from family_cinema.availability import AvailabilityRecord, WatchOffer
from family_cinema.models import EpisodeRef, TitleRef
from family_cinema.streaming import (
    LaunchTarget, canonical_netflix_title_url, choices, resolve_target, supported_services, valid_target,
)


NOW = datetime(2026, 12, 7, tzinfo=UTC)
MOVIE = TitleRef(kind="movie", tmdb_id=41)
SERIES = TitleRef(kind="tv", tmdb_id=41)
EPISODE = EpisodeRef(series=SERIES, season=2, episode=1)
LISTING = "https://www.themoviedb.org/movie/41/watch?locale=IS"


def listing(offers=None, **changes):
    values = dict(provider="tmdb", ref=MOVIE, region="IS", status="available", scope="title",
                  observed_status="available", scope_status="available", link=LISTING,
                  checked_at=NOW - timedelta(hours=1), expires_at=NOW + timedelta(hours=1),
                  offers=[WatchOffer(id=id_, name=name, type=kind) for id_, name, kind in
                          (offers if offers is not None else [(8, "Netflix", "flatrate")])])
    return AvailabilityRecord(**(values | changes))


@pytest.mark.parametrize(("id_", "name", "service", "target"), [
    (8, "Netflix", "netflix", LaunchTarget("url", "netflix://")),
    (175, "Netflix Kids", "netflix", LaunchTarget("url", "netflix://")),
    (1796, "Netflix Standard with Ads", "netflix", LaunchTarget("url", "netflix://")),
    (9, "Amazon Prime Video", "prime_video", LaunchTarget("url", "https://app.primevideo.com")),
    (119, "Amazon Prime Video", "prime_video", LaunchTarget("url", "https://app.primevideo.com")),
    (337, "Disney Plus", "disney_plus", LaunchTarget("url", "https://www.disneyplus.com")),
    (390, "Disney Plus", "disney_plus", LaunchTarget("url", "https://www.disneyplus.com")),
    (283, "Crunchyroll", "crunchyroll", LaunchTarget("app", "com.crunchyroll.crunchyroid")),
    (350, "Apple TV Plus", "apple_tv", LaunchTarget("app", "com.apple.atve.androidtv.appletv")),
    (384, "HBO Max", "hbo_max", LaunchTarget("app", "com.wbd.stream")),
    (616, "HBO Max Free", "hbo_max", LaunchTarget("app", "com.wbd.stream")),
])
def test_reviewed_provider_retains_market_name_offer_scope_and_app_identity(id_, name, service, target):
    choice, = choices(listing([(id_, name, "flatrate")]), MOVIE, "IS", now=NOW)
    assert (choice.provider_id, choice.name, choice.service, choice.offer_types) == (id_, name, service, ["flatrate"])
    assert choice.scope == "title" and choice.listing_url == LISTING
    assert choice.app_name == next(row.name for row in supported_services() if row.id == service)
    assert valid_target(target) and resolve_target(choice) == target
    assert choice.accepts_title_link == (service == "netflix")


def test_distinct_storefronts_channels_and_unknown_id_keep_listing():
    offers = [(2, "Apple TV Store", "buy"), (2, "Apple TV Store", "rent"), (2, "Apple TV Store", "rent"),
              (1825, "HBO Max Amazon Channel", "flatrate"), (4321, "Crunchyroll", "ads")]
    rows = choices(listing(offers), MOVIE, "IS", now=NOW)
    assert [row.name for row in rows] == ["Apple TV Store", "HBO Max Amazon Channel", "Crunchyroll"]
    assert rows[0].offer_types == ["buy", "rent"]
    assert all(row.listing_url == LISTING and row.service == "other" and not row.accepts_title_link for row in rows)
    assert all(resolve_target(row) is None for row in rows)
    rows = choices(listing([(8, "Netflix", "flatrate"), (8, "Netflix Amazon Channel", "buy")]), MOVIE, "IS", now=NOW)
    assert len(rows) == 1 and resolve_target(rows[0]) is None


@pytest.mark.parametrize("change", [
    {"provider": "mock"}, {"region": "US"}, {"ref": SERIES}, {"scope": "series"},
    {"status": "unknown"}, {"scope_status": "unknown"}, {"status": "stale"}, {"status": "not_checked"},
    {"last_error": "provider_unauthorized"}, {"checked_at": None}, {"checked_at": NOW + timedelta(minutes=5)},
    {"expires_at": NOW}, {"expires_at": NOW.replace(tzinfo=None)}, {"offers": []},
])
def test_lack_of_current_scoped_evidence_never_enables_handoff(change):
    record = listing().model_copy(update=change)
    assert choices(record, MOVIE, "IS", now=NOW) == []


@pytest.mark.parametrize("wrong_link", [
    "https://www.themoviedb.org/movie/41/watch?locale=US",
    "https://www.themoviedb.org/movie/42/watch?locale=IS",
    "https://www.themoviedb.org.attacker.example/movie/41/watch?locale=IS",
    "https://www.themoviedb.org/movie/41/watch?next=https://attacker.example",
    "\x00https://www.themoviedb.org/movie/41/watch?locale=IS",
])
def test_listing_link_must_belong_to_requested_market_and_title(wrong_link):
    choice, = choices(listing(link=wrong_link), MOVIE, "IS", now=NOW)
    assert choice.listing_url is None


def test_season_listing_never_becomes_an_episode_offer_or_title_launch():
    series = listing(ref=SERIES, scope="series", link="https://www.themoviedb.org/tv/41/watch?locale=IS")
    series_choice, = choices(series, SERIES, "IS", now=NOW)
    assert series_choice.accepts_title_link and series_choice.scope == "series"
    ep = listing(ref=EPISODE, scope="season", status="unknown", observed_status="unknown",
                 link="https://www.themoviedb.org/tv/41/season/2/watch?locale=IS")
    row, = choices(ep, EPISODE, "IS", now=NOW)
    assert row.scope == "season" and row.app_name == "Netflix" and not row.accepts_title_link
    with pytest.raises(ValueError):
        resolve_target(row, "https://www.netflix.com/title/81234567")
    assert not choices(ep, SERIES, "IS", now=NOW)


def test_household_netflix_page_is_canonicalized_and_uses_documented_tv_suffix():
    raw = "https://www.netflix.com/is/title/81234567?s=a&trkid=42&vlang=en"
    canonical = canonical_netflix_title_url(raw)
    assert canonical == "https://www.netflix.com/title/81234567"
    choice, = choices(listing(), MOVIE, "IS", now=NOW)
    target = resolve_target(choice, raw)
    assert target == LaunchTarget("url", canonical + "?source=30") and valid_target(target)
    assert not valid_target(LaunchTarget("url", canonical))
    other, = choices(listing([(337, "Disney Plus", "flatrate")]), MOVIE, "IS", now=NOW)
    with pytest.raises(ValueError):
        resolve_target(other, canonical)


@pytest.mark.parametrize("url", [
    "http://www.netflix.com/title/81234567", "https://www.netflix.com/watch/81234567",
    "https://www.netflix.com.evil.example/title/81234567", "https://user@www.netflix.com/title/81234567",
    "https://www.netflix.com:8443/title/81234567", "https://www.netflix.com/title/81234567#fragment",
    "https://www.netflix.com/title/81234567?next=https://example.com", "https://www.netflix.com/title/0",
    " https://www.netflix.com/title/81234567", "https://www.net\nflix.com/title/81234567",
    "https://www.netflix.com/title/%2F81234567", "https://www.netflix.com/title/81234567/../account",
    "https://www.netflix.com/title/81234567?s=user%0Aheader",
    "https://www.netflix.com/title/81234567?redirect=",
])
def test_rejects_other_targets_and_never_preserves_input_in_error(url):
    with pytest.raises(ValueError, match="^Use an official Netflix title link[.]$"):
        canonical_netflix_title_url(url)
    assert not valid_target(LaunchTarget("url", url))
    assert not valid_target(LaunchTarget("app", url))
