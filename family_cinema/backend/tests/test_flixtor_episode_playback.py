import json
import logging

import httpx
import pytest

from family_cinema.models import EpisodeRef, TitleRef
from family_cinema.providers.flixtor import FlixtorService, FlixtorUnavailable
from family_cinema.remote_media import RemoteMedia
from test_flixtor_lookup import credentials, results
from test_flixtor_playback import MEDIA_URL, PlaybackFeed, encoded

SERIES_PATH = "/watch/tv/9/fixture-series"


def row(season: int, episode: int, pid: int = 555, typ: str = "e") -> str:
    return (f'<tr class="rowclick eplist pointer" role="button" data-typ="{typ}" data-pid="{pid}" '
            f'data-pes="{season}" data-pep="{episode}" data-epid="{season * 100 + episode}"></tr>')


SERIES = "<table>" + row(2, 7) + row(2, 6) + row(1, 6) + row(0, 1) + "</table><script>playVid()</script>"


class EpisodeFeed(PlaybackFeed):
    def __init__(self):
        super().__init__()
        self.search_html = results(SERIES_PATH)
        self.series_html = SERIES
        self.player_calls = []
        self.expire_series_once = False
        self.series_status = 200

    def __call__(self, request):
        if request.url.path == SERIES_PATH:
            if self.expire_series_once:
                self.expire_series_once = False
                return httpx.Response(302, headers={"Location": "/"})
            return httpx.Response(self.series_status, text=self.series_html)
        if request.url.path.startswith("/ajax/v4/e/"):
            self.player_calls.append(request.url.path)
            return httpx.Response(200, text=self.player_text)
        if request.url.path.startswith("/ajax/v4/m/"):
            raise AssertionError("episode casting must not use the movie player")
        return super().__call__(request)


def episode(season: int = 2, number: int = 6) -> EpisodeRef:
    return EpisodeRef(series=TitleRef(kind="tv", tmdb_id=42), season=season, episode=number)


def playback(feed, ref=None, **options):
    subject = FlixtorService("https://flixtor.vip", transport=httpx.MockTransport(feed))
    try:
        return subject.playback(ref or episode(), "tt0203259", credentials(), **options)
    finally:
        subject.close()


@pytest.mark.parametrize("obfuscated", [False, True])
def test_resolves_the_exact_episode_from_the_series_listing(obfuscated):
    feed = EpisodeFeed()
    if obfuscated:
        feed.player_text = encoded({"file": MEDIA_URL, "tracks": []})
    result = playback(feed)
    assert isinstance(result, RemoteMedia) and result.url == MEDIA_URL
    assert feed.player_calls == ["/ajax/v4/e/555/2/6"]
    assert feed.manifest_calls == ["/hls/master", "/hls/720"]


def test_resolves_a_season_zero_special():
    feed = EpisodeFeed()
    assert playback(feed, episode(0, 1)).url == MEDIA_URL
    assert feed.player_calls == ["/ajax/v4/e/555/0/1"]


def test_native_player_mode_skips_playlist_cors():
    feed = EpisodeFeed()
    feed.cors = None
    result = playback(feed, native_player=True)
    assert result.url == MEDIA_URL and result.native_player


@pytest.mark.parametrize("watch", [
    "<script>playVid('e', 555, 2, 6, false)</script>",
    '<script>playVid("e", 555, 2, 6)</script>' + row(2, 6),
])
def test_accepts_an_inline_player_for_the_same_episode(watch):
    feed = EpisodeFeed()
    feed.series_html = watch
    assert playback(feed).url == MEDIA_URL
    assert feed.player_calls == ["/ajax/v4/e/555/2/6"]


def test_ignores_an_inline_player_for_a_different_episode():
    feed = EpisodeFeed()
    feed.series_html = "<script>playVid('e', 999, 2, 7, false)</script>" + SERIES
    assert playback(feed).url == MEDIA_URL
    assert feed.player_calls == ["/ajax/v4/e/555/2/6"]


def test_renews_an_expired_session_while_reading_the_series_page():
    feed = EpisodeFeed()
    feed.expire_series_once = True
    assert playback(feed).url == MEDIA_URL
    assert feed.logins == 2


@pytest.mark.parametrize(("html", "label"), [
    (row(2, 7) + row(1, 6), "missing"),
    (row(2, 6) + row(2, 6, pid=556), "conflicting"),
    (row(2, 6, typ="m"), "movie_row"),
    ('<tr data-typ="e" data-pid="555" data-pes="2" data-pep="6"></tr>', "not_clickable"),
    (row(2, 6).replace('data-pid="555"', 'data-pid="0x1"'), "bad_pid"),
    ("<script>playVid('e', 555, 2, 6)</script><script>playVid('e', 556, 2, 6)</script>", "inline_conflict"),
    ("<script>playVid('e', 556, 2, 6)</script>" + row(2, 6), "inline_row_conflict"),
])
def test_refuses_a_missing_or_ambiguous_episode(html, label, caplog):
    feed = EpisodeFeed()
    feed.series_html = html
    assert playback(feed) is None, label
    assert feed.player_calls == []
    assert "Flixtor Cast rejected tmdb_id=42 season=2 episode=6 reason=episode_player" in caplog.messages


def test_refuses_a_series_without_an_exact_episode():
    feed = EpisodeFeed()
    assert playback(feed, TitleRef(kind="tv", tmdb_id=42)) is None
    assert feed.player_calls == []


def test_refuses_an_episode_whose_lookup_finds_a_movie_page(caplog):
    feed = EpisodeFeed()
    feed.search_html = results("/watch/movie/123/test-movie")
    assert playback(feed) is None
    assert "Flixtor Cast rejected tmdb_id=42 season=2 episode=6 reason=title_lookup" in caplog.messages


def test_episode_streams_keep_the_cast_flag_and_host_checks(caplog):
    feed = EpisodeFeed()
    feed.player_text = json.dumps({"file": MEDIA_URL.replace("vp=1", "vp=0")})
    assert playback(feed) is None
    assert "Flixtor Cast rejected tmdb_id=42 season=2 episode=6 reason=cast_flag" in caplog.messages
    assert "synthetic-secret" not in caplog.text


def test_temporary_series_page_failure_is_retryable():
    feed = EpisodeFeed()
    feed.series_status = 503
    with pytest.raises(FlixtorUnavailable):
        playback(feed)


def test_episode_media_url_is_not_logged(caplog):
    feed = EpisodeFeed()
    with caplog.at_level(logging.DEBUG):
        assert playback(feed).url == MEDIA_URL
    assert "synthetic-secret" not in caplog.text
