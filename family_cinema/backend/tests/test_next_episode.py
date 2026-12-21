"""Next episode on Now Playing and profile auto-play, with synthetic TMDB, Flixtor and receiver data."""
import json
import time
from datetime import UTC, date, datetime

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import SecretStr

from family_cinema.api import next_episode as api
from family_cinema.api.plex import PlexLookup
from family_cinema.jellyfin_account import JellyfinAccount
from family_cinema.flixtor_account import FlixtorUpdate, save_flixtor_settings
from family_cinema.ha import PlayerState
from family_cinema.main import create_app
from family_cinema.models import EpisodeRef, EpisodeSummary, SeasonSummary, TitleRef
from family_cinema.next_episode import find_next
from family_cinema.playback import PlaybackError, PlaybackService
from family_cinema.remote_cast import RemoteCast
from family_cinema.remote_media import RemoteCastIdentity
from family_cinema.providers.plex import PlexMatch
from family_cinema.providers.tmdb import TMDB_ATTRIBUTION
from ingress_identity import VIEWER_ID, identity_headers, ingress_client
from test_flixtor_cast_api import BODY, HEADERS, local_settings
from test_flixtor_episode_playback import EpisodeFeed
from test_flixtor_lookup import EMAIL, PASSWORD
from test_flixtor_playback import MEDIA_URL
from test_ha import state
from jellyfin_app import connect
from jellyfin_fixture import EPISODE_ID, NEXT_EPISODE_ID
from test_jellyfin_cast import NOW_PLAYING, PILOT, RECEIVER, STREAMING, VIEWER, Household
from test_ha_remote_cast import ReplacingFixture

SERIES = TitleRef(kind="tv", tmdb_id=42)
EPISODE = {**BODY, "kind": "tv", "season": 2, "episode": 6}
TODAY = date(2026, 12, 21)


def ref(season, episode):
    return EpisodeRef(series=SERIES, season=season, episode=episode)


def summary(season, episode, aired=date(2020, 1, 1)):
    return EpisodeSummary(ref=ref(season, episode), tmdb_id=season * 100 + episode, title=f"Episode {episode}",
                          air_date=aired, source_url="https://www.themoviedb.org/tv/42",
                          attribution=TMDB_ATTRIBUTION)


class Catalogue:
    """Season listings and the series' seasons, as CatalogueService gives them."""

    def __init__(self, seasons, counts=None):
        self.seasons = seasons
        self.counts = counts or {number: len(items) for number, items in seasons.items()}

    def episodes(self, series, season):
        return self.seasons.get(season, [])

    def get_cached_detail(self, series):
        return type("Detail", (), {"seasons": [
            SeasonSummary(season=number, name=f"Season {number}", episode_count=count)
            for number, count in self.counts.items()]})()

    def detail(self, series):
        raise AssertionError("the cached detail is enough")


def test_next_is_the_following_episode_in_the_season():
    service = Catalogue({1: [summary(1, 3), summary(1, 1), summary(1, 2)]})
    found = find_next(service, ref(1, 1), TODAY)
    assert (found.ref, found.title, found.reason) == (ref(1, 2), "Episode 2", None)


def test_after_a_season_finale_comes_the_first_episode_of_the_next_season_with_episodes():
    service = Catalogue({1: [summary(1, 1)], 2: [], 3: [summary(3, 2), summary(3, 1)]},
                        counts={0: 4, 1: 1, 2: 0, 3: 2})
    assert find_next(service, ref(1, 1), TODAY).ref == ref(3, 1)


def test_the_latest_episode_and_the_last_special_have_no_next_episode():
    service = Catalogue({0: [summary(0, 1)], 1: [summary(1, 1)]})
    latest = find_next(service, ref(1, 1), TODAY)
    assert (latest.ref, latest.reason) == (None, "This is the latest episode.")
    special = find_next(service, ref(0, 1), TODAY)
    assert (special.ref, special.reason) == (None, "This is the last special.")


@pytest.mark.parametrize("aired", [None, date(2026, 12, 22)])
def test_an_episode_that_has_not_aired_is_not_offered(aired):
    service = Catalogue({1: [summary(1, 1), summary(1, 2, aired)]})
    found = find_next(service, ref(1, 1), TODAY)
    assert (found.ref, found.reason) == (None, "S1 E2 hasn't aired yet.")


@pytest.mark.parametrize(("urls", "expected"), [
    (["https://app.plex.tv/desktop/#!/server/home/details?key=%2Flibrary%2Fmetadata%2F77",
      "https://app.plex.tv/desktop/#!/server/other/details?key=%2Flibrary%2Fmetadata%2F78"], "77"),
    ([], None),
    (["https://app.plex.tv/desktop/#!/server/home/details?key=%2Flibrary%2Fmetadata%2F77",
      "https://app.plex.tv/desktop/#!/server/home/details?key=%2Flibrary%2Fmetadata%2F79"], None),
])
def test_plex_needs_exactly_one_copy_on_the_same_server(monkeypatch, urls, expected):
    matches = [PlexMatch(server="Home", url=url) for url in urls]
    monkeypatch.setattr(api, "lookup_plex", lambda *args, **kwargs: PlexLookup(
        status="found" if matches else "not_found", matches=matches))
    monkeypatch.setattr(api, "catalogue_for", lambda *args: None)

    class State:
        @staticmethod
        def session_factory():
            from contextlib import nullcontext
            return nullcontext()

    if expected is None:
        with pytest.raises(HTTPException) as error:
            api._plex_rating_key(State, ref(2, 7), "home")
        assert error.value.status_code == 409
    else:
        assert api._plex_rating_key(State, ref(2, 7), "home") == expected


def tmdb(request):
    path = request.url.path
    if path == "/3/tv/42":
        return httpx.Response(200, json={
            "id": 42, "name": "Fixture series", "first_air_date": "1999-09-20",
            "external_ids": {"imdb_id": "tt0203259"},
            "seasons": [{"season_number": 2, "name": "Season 2", "episode_count": 7}],
        })
    if path == "/3/tv/42/season/2":
        return httpx.Response(200, json={"season_number": 2, "episodes": [
            {"id": 206, "episode_number": 6, "season_number": 2, "name": "Six", "air_date": "2001-02-06"},
            {"id": 207, "episode_number": 7, "season_number": 2, "name": "Seven", "air_date": "2001-02-13"},
        ]})
    return httpx.Response(404, json={"status_message": "not in fixture"})


class Viewer:
    """An ingress viewer with a Flixtor account and a simulated receiver."""

    def __init__(self, settings):
        self.headers = identity_headers(VIEWER_ID, admin=False)
        self.fixture = ReplacingFixture(status="idle")
        self.feed = EpisodeFeed()
        self.app = create_app(local_settings(settings.model_copy(update={"ingress_only": True})),
                              tmdb_transport=httpx.MockTransport(tmdb),
                              flixtor_transport=httpx.MockTransport(self.feed), ha_adapter=self.fixture.adapter())

    def __enter__(self):
        self.client = ingress_client(self.app).__enter__()
        with self.app.state.session_factory.begin() as session:
            save_flixtor_settings(session, self.app.state.settings.data_dir, FlixtorUpdate(
                enabled=True, email=EMAIL, password=SecretStr(PASSWORD)), '"none"')
        assert self.client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"},
                               headers=identity_headers(VIEWER_ID, admin=True)).is_success
        return self

    def __exit__(self, *exc):
        self.client.__exit__(*exc)

    def get(self, path):
        response = self.client.get(path, headers=self.headers)
        assert response.is_success, response.text
        return response.json()

    def post(self, path, body):
        return self.client.post(path, json=body, headers={**self.headers, **HEADERS})

    def cast(self):
        launched = self.post("/api/flixtor/cast", EPISODE)
        assert launched.is_success, launched.text
        return launched.json()["session_id"]

    def observe(self, current):
        self.fixture.states[0] = current
        self.client.portal.call(self.app.state.playback_service.observe,
                                PlayerState.from_ha(current, BODY["registry_id"]))
        time.sleep(0.002)

    def play_until(self, position, duration=2600):
        self.observe(state(status="playing", content=MEDIA_URL, media_position=position, media_duration=duration))

    def casts(self):
        return self.get("/api/flixtor/now-playing")

    def wait_for_cast_after(self, session_id, seconds=5):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            following = [cast for cast in self.casts() if cast["previous_id"] == session_id]
            if following:
                return following[0]
            time.sleep(0.05)
        return None


def plays(viewer):
    return [call[1] for call in viewer.fixture.posts() if call[1].endswith("/play_media")]


def test_next_episode_lookup_names_the_following_episode(settings):
    with Viewer(settings) as viewer:
        query = json.dumps({"series": {"kind": "tv", "tmdb_id": 42}, "season": 2, "episode": 6})
        assert viewer.get("/api/next-episode?ref=" + query) == {
            "ref": {"series": {"kind": "tv", "tmdb_id": 42}, "season": 2, "episode": 7},
            "title": "Seven", "reason": None}
        last = json.dumps({"series": {"kind": "tv", "tmdb_id": 42}, "season": 2, "episode": 7})
        assert viewer.get("/api/next-episode?ref=" + last)["reason"] == "This is the latest episode."
        movie = json.dumps({"kind": "movie", "tmdb_id": 42})
        assert viewer.client.get("/api/next-episode?ref=" + movie, headers=viewer.headers).status_code == 422


def test_autoplay_setting_follows_the_profile(settings):
    with Viewer(settings) as viewer:
        assert viewer.get("/api/profile/autoplay") == {"enabled": False}
        saved = viewer.client.put("/api/profile/autoplay", json={"enabled": True}, headers=viewer.headers)
        assert saved.json() == {"enabled": True}
        assert viewer.get("/api/profile/autoplay") == {"enabled": True}
        other = identity_headers("c" * 32, admin=False)
        assert viewer.client.get("/api/profile/autoplay", headers=other).json() == {"enabled": False}
        assert viewer.client.put("/api/profile/autoplay", json={"enabled": "yes"},
                                 headers=viewer.headers).status_code == 422


def test_play_next_casts_the_following_episode_to_the_same_tv_and_marks_this_one_watched(settings):
    with Viewer(settings) as viewer:
        first = viewer.cast()
        viewer.play_until(2500)
        assert viewer.post(f"/api/flixtor/now-playing/{first}/next", {"extra": 1}).status_code == 422
        response = viewer.post(f"/api/flixtor/now-playing/{first}/next", {})
        assert response.is_success, response.text
        second = response.json()["session_id"]
        assert second != first
        assert viewer.feed.player_calls == ["/ajax/v4/e/555/2/6", "/ajax/v4/e/555/2/7"]
        cast, = viewer.casts()
        assert (cast["id"], cast["previous_id"], cast["ref"]["episode"]) == (second, first, 7)
        history = {item["ref"]["episode"]: item["status"]
                   for item in viewer.get("/api/progress/history")["items"]}
        assert history[6] == "watched"
        # The cast it replaced is gone, so it cannot move on twice.
        assert viewer.post(f"/api/flixtor/now-playing/{first}/next", {}).status_code == 409


def test_play_next_reports_the_latest_episode_and_can_be_tried_again(settings):
    with Viewer(settings) as viewer:
        launched = viewer.post("/api/flixtor/cast", {**EPISODE, "episode": 7})
        session_id = launched.json()["session_id"]
        for _ in range(2):
            response = viewer.post(f"/api/flixtor/now-playing/{session_id}/next", {})
            assert response.status_code == 409
            assert response.json()["detail"] == "This is the latest episode."


def enable_autoplay(viewer):
    assert viewer.client.put("/api/profile/autoplay", json={"enabled": True}, headers=viewer.headers).is_success


def test_autoplay_starts_the_next_episode_when_one_plays_to_its_end(settings):
    with Viewer(settings) as viewer:
        enable_autoplay(viewer)
        first = viewer.cast()
        viewer.play_until(2560)
        viewer.observe(state())
        following = viewer.wait_for_cast_after(first)
        assert following is not None and following["ref"]["episode"] == 7
        assert viewer.feed.player_calls == ["/ajax/v4/e/555/2/6", "/ajax/v4/e/555/2/7"]
        assert len(plays(viewer)) == 2


@pytest.mark.parametrize("case", ["setting_off", "stopped_early", "stopped_from_remote", "tv_turned_off",
                                  "other_title"])
def test_autoplay_does_not_follow_an_episode_that_did_not_finish(settings, case):
    with Viewer(settings) as viewer:
        if case != "setting_off":
            enable_autoplay(viewer)
        first = viewer.cast()
        viewer.play_until(1200 if case == "stopped_early" else 2560)
        if case == "stopped_from_remote":
            stopped = viewer.post(f"/api/flixtor/now-playing/{first}/control", {"action": "stop"})
            assert stopped.status_code == 204, stopped.text
        ending = {"tv_turned_off": state(status="off"),
                  "other_title": state(status="playing", content="another-title")}.get(case, state())
        viewer.observe(ending)
        assert viewer.wait_for_cast_after(first, seconds=0.5) is None
        assert viewer.feed.player_calls == ["/ajax/v4/e/555/2/6"]
        assert len(plays(viewer)) == 1


def test_autoplay_reports_why_the_next_episode_did_not_start(settings):
    with Viewer(settings) as viewer:
        enable_autoplay(viewer)
        launched = viewer.post("/api/flixtor/cast", {**EPISODE, "episode": 7})
        first = launched.json()["session_id"]
        viewer.play_until(2560)
        viewer.observe(state())
        deadline = time.monotonic() + 5
        message = None
        while message is None and time.monotonic() < deadline:
            message = next((cast["autoplay_message"] for cast in viewer.casts()
                            if cast["id"] == first and cast["autoplay_message"]
                            and cast["autoplay_message"] != "Starting the next episode…"), None)
            time.sleep(0.05)
        assert message == "Couldn't start the next episode. This is the latest episode."
        assert len(plays(viewer)) == 1


def test_autoplay_checks_the_age_limit_again(settings, monkeypatch):
    def refuse(state, owner, ref):
        raise HTTPException(404, "Title unavailable for this account.")

    with Viewer(settings) as viewer:
        enable_autoplay(viewer)
        monkeypatch.setattr(api, "_require_age", refuse)
        first = viewer.cast()
        viewer.play_until(2560)
        viewer.observe(state())
        assert viewer.wait_for_cast_after(first, seconds=0.5) is None
        assert viewer.feed.player_calls == ["/ajax/v4/e/555/2/6"]


def test_only_an_episode_cast_moves_on_and_only_once():
    service = PlaybackService(None, None, None)
    identity = RemoteCastIdentity("cast-registry", b"digest", datetime.now(UTC))
    movie = RemoteCast(VIEWER_ID, TitleRef(kind="movie", tmdb_id=42), "media_player.screen", identity)
    service._remote_casts[movie.receiver_id] = movie
    with pytest.raises(PlaybackError, match="Only an episode"):
        service.claim_next(VIEWER_ID, movie.view.id, "flixtor")
    episode = RemoteCast(VIEWER_ID, ref(2, 6), "media_player.other", identity)
    service._remote_casts[episode.receiver_id] = episode
    assert service.claim_next(VIEWER_ID, episode.view.id, "flixtor") is episode
    with pytest.raises(PlaybackError, match="already starting"):
        service.claim_next(VIEWER_ID, episode.view.id, "flixtor")
    episode.release_next()
    assert service.claim_next(VIEWER_ID, episode.view.id, "flixtor") is episode
    with pytest.raises(PlaybackError, match="not found"):
        service.claim_next("c" * 32, episode.view.id, "flixtor")


JELLYFIN_NEXT = "/api/jellyfin/now-playing/{}/next"
ONE_COPY = "Jellyfin doesn't have one copy of S1 E2 on this server. Choose it from the title page."


def show_tmdb(request):
    path = request.url.path
    if path == "/3/tv/9/season/1":
        return httpx.Response(200, json={"season_number": 1, "episodes": [
            {"id": 91, "episode_number": 1, "season_number": 1, "name": "One", "air_date": "2001-02-06"},
            {"id": 92, "episode_number": 2, "season_number": 1, "name": "Two", "air_date": "2001-02-13"},
        ]})
    return httpx.Response(404, json={"status_message": "not in fixture"})


class JellyfinViewer(Household):
    """The Jellyfin household with catalogue episodes S1E1 and S1E2 and a connected account."""

    def __init__(self, settings, monkeypatch):
        super().__init__(settings, monkeypatch, tmdb_transport=httpx.MockTransport(show_tmdb))

    def __enter__(self):
        super().__enter__()
        assert self.client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"},
                               headers=identity_headers(VIEWER_ID, admin=True)).is_success
        connect(self.client)
        return self

    def episode_cast(self):
        response = self.cast(PILOT, EPISODE_ID)
        assert response.is_success, response.text
        return response.json()["session_id"]

    def next(self, session_id):
        return self.client.post(JELLYFIN_NEXT.format(session_id), json={}, headers={**VIEWER, **STREAMING})

    def casts(self):
        return self.client.get(NOW_PLAYING, headers=VIEWER).json()

    def wait_for(self, matches, seconds=5.0):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            found = [cast for cast in self.casts() if matches(cast)]
            if found:
                return found[0]
            time.sleep(0.05)
        return None

    def finish(self, session_id):
        self.playing(self.media_url(), position=115)
        self.receiver(state())
        return session_id


def test_jellyfin_play_next_casts_following_episode(settings, monkeypatch):
    with JellyfinViewer(settings, monkeypatch) as home:
        first = home.episode_cast()
        home.playing(home.media_url(), position=110)
        response = home.next(first)
        assert response.is_success, response.text
        second = response.json()["session_id"]
        assert second != first
        cast, = home.casts()
        assert (cast["id"], cast["previous_id"], cast["ref"]["episode"]) == (second, first, 2)
        assert home.ha.posts()[-1][1].endswith("/play_media")
        assert home.ha.posts()[-1][2]["entity_id"] == RECEIVER["receiver_id"]
        history = {item["ref"]["episode"]: item["status"]
                   for item in home.client.get("/api/progress/history", headers=VIEWER).json()["items"]}
        assert history[1] == "watched"
        assert home.next(first).status_code == 409


def test_jellyfin_autoplay_after_natural_finish(settings, monkeypatch):
    with JellyfinViewer(settings, monkeypatch) as home:
        assert home.client.put("/api/profile/autoplay", json={"enabled": True}, headers=VIEWER).is_success
        first = home.finish(home.episode_cast())
        following = home.wait_for(lambda cast: cast["previous_id"] == first)
        assert following is not None and following["ref"]["episode"] == 2


def test_jellyfin_next_episode_missing_explains(settings, monkeypatch):
    with JellyfinViewer(settings, monkeypatch) as home:
        assert home.client.put("/api/profile/autoplay", json={"enabled": True}, headers=VIEWER).is_success
        first = home.episode_cast()
        home.fake.hidden_items = {NEXT_EPISODE_ID}
        refused = home.next(first)
        assert refused.status_code == 409 and refused.json()["detail"] == ONE_COPY
        posts = len(home.ha.posts())
        home.finish(first)
        message = home.wait_for(lambda cast: cast["id"] == first and cast["autoplay_message"]
                                and cast["autoplay_message"] != "Starting the next episode…")
        assert message["autoplay_message"] == f"Couldn't start the next episode. {ONE_COPY}"
        assert len(home.ha.posts()) == posts


def test_jellyfin_next_episode_after_server_change(settings, monkeypatch):
    with JellyfinViewer(settings, monkeypatch) as home:
        first = home.episode_cast()
        with home.app.state.session_factory.begin() as session:
            session.get(JellyfinAccount, 1).server_id = "otherserver00000000000000000002"
        posts = len(home.ha.posts())
        refused = home.next(first)
        assert refused.status_code == 409 and refused.json()["detail"] == ONE_COPY
        assert len(home.ha.posts()) == posts
