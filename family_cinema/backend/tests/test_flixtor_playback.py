import base64
import codecs
import json
import logging

import httpx
import pytest

from family_cinema.models import TitleRef
from family_cinema.providers import flixtor as module
from family_cinema.providers.flixtor import FlixtorService, FlixtorUnavailable
from family_cinema.remote_media import HLS, RemoteMedia
from test_flixtor_lookup import Feed, HOME, credentials

MEDIA_URL = "https://media.xcdn.to/hls/master?vp=1&sig=synthetic-secret"
WATCH = '<div class="rowclick" data-typ="m" data-pid="987"></div>'
MASTER = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\n720\n"
MEDIA = "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nsegment-0.ts\n#EXT-X-ENDLIST\n"


def rot47(value):
    return "".join(chr(33 + (ord(char) + 14) % 94) if 33 <= ord(char) <= 126 else char
                   for char in value)


def encoded(payload):
    transformed = rot47(json.dumps(payload))
    return codecs.encode(base64.b64encode(transformed.encode()).decode(), "rot13")


class PlaybackFeed(Feed):
    def __init__(self):
        super().__init__()
        self.watch_html = WATCH
        self.player_text = json.dumps({"file": MEDIA_URL, "tracks": [], "downloadId": ""})
        self.master = MASTER
        self.media = MEDIA
        self.cors = "*"
        self.manifest_mime = "application/x-mpegURL"
        self.manifest_status = 200
        self.manifest_calls = []
        self.expire_watch_once = False

    def __call__(self, request):
        if request.url.path == "/watch/movie/123/test-movie":
            if self.expire_watch_once:
                self.expire_watch_once = False
                return httpx.Response(302, headers={"Location": "/"})
            return httpx.Response(200, text=self.watch_html)
        if request.url.path == "/ajax/v4/m/987":
            return httpx.Response(200, text=self.player_text)
        if request.url.host == "media.xcdn.to":
            self.manifest_calls.append(request.url.path)
            if request.url.path == "/hls/master":
                text = self.master
            elif request.url.path == "/hls/720":
                text = self.media
            else:
                raise AssertionError(str(request.url))
            headers = {"Content-Type": self.manifest_mime}
            if self.cors is not None:
                headers["Access-Control-Allow-Origin"] = self.cors
            return httpx.Response(self.manifest_status, text=text, headers=headers)
        return super().__call__(request)


def playback(feed):
    subject = FlixtorService("https://flixtor.vip", transport=httpx.MockTransport(feed))
    try:
        return subject.playback(TitleRef(kind="movie", tmdb_id=42), "tt1160419", credentials())
    finally:
        subject.close()


@pytest.mark.parametrize("obfuscated", [False, True])
def test_resolves_cast_enabled_hls_and_validates_playlist_graph(obfuscated):
    feed = PlaybackFeed()
    if obfuscated:
        feed.player_text = encoded({"file": MEDIA_URL, "tracks": [{"label": "Íslenska"}]})
    result = playback(feed)
    assert isinstance(result, RemoteMedia)
    assert result.url == MEDIA_URL and result.media_type == HLS
    assert feed.manifest_calls == ["/hls/master", "/hls/720"]
    assert "synthetic-secret" not in repr(result)


@pytest.mark.parametrize("watch", [
    "<script>playVid('m', 987)</script>",
    '<script>playVid("m", 987)</script>',
    "<script>playVid('m', 987)</script>" + WATCH + '<div class="rowclick" data-typ="m" data-pid="988"></div>',
])
def test_uses_the_watch_pages_explicit_inline_movie_player(watch):
    feed = PlaybackFeed()
    feed.watch_html = watch
    assert playback(feed).url == MEDIA_URL


def test_rejects_conflicting_inline_movie_players():
    feed = PlaybackFeed()
    feed.watch_html = "<script>playVid('m', 987)</script><script>playVid('m', 988)</script>"
    assert playback(feed) is None


def test_renews_an_expired_session_during_playback_resolution():
    feed = PlaybackFeed()
    feed.expire_watch_once = True
    assert playback(feed).url == MEDIA_URL
    assert feed.logins == 2


@pytest.mark.parametrize(("change", "reason"), [
    ("no_vp", "cast_flag"), ("wrong_host", "stream_url"), ("http", "stream_url"),
    ("encrypted", "manifest_encryption"), ("encrypted_uri_method", "manifest_encryption"),
    ("duplicate_method", "manifest_encryption"), ("missing_method", "manifest_encryption"),
    ("session_key", "manifest_encryption"), ("no_cors", "manifest_cors"),
    ("external_segment", "manifest_resource_url"), ("live", "manifest_format"),
    ("not_playlist", "manifest_format"), ("invalid_json", "player_response"),
    ("multiple_pid", "movie_player"), ("missing_pid", "movie_player"),
    ("bad_manifest_mime", "manifest_content_type"),
])
def test_refuses_unsupported_or_unsafe_playback(change, reason, caplog):
    feed = PlaybackFeed()
    if change == "no_vp":
        feed.player_text = json.dumps({"file": MEDIA_URL.replace("vp=1", "vp=0")})
    elif change == "wrong_host":
        feed.player_text = json.dumps({"file": MEDIA_URL.replace("media.xcdn.to", "example.com")})
    elif change == "http":
        feed.player_text = json.dumps({"file": MEDIA_URL.replace("https:", "http:")})
    elif change == "encrypted":
        feed.media = feed.media.replace("#EXTINF:4,", '#EXT-X-KEY:METHOD=AES-128,URI="key"\n#EXTINF:4,')
    elif change == "encrypted_uri_method":
        feed.media = feed.media.replace("#EXTINF:4,",
            '#EXT-X-KEY:METHOD=AES-128,URI="https://media.xcdn.to/keys/METHOD=NONE"\n#EXTINF:4,')
    elif change == "duplicate_method":
        feed.media = feed.media.replace("#EXTINF:4,",
            '#EXT-X-KEY:METHOD=NONE,METHOD=AES-128,URI="key"\n#EXTINF:4,')
    elif change == "missing_method":
        feed.media = feed.media.replace("#EXTINF:4,", '#EXT-X-KEY:URI="key"\n#EXTINF:4,')
    elif change == "session_key":
        feed.master += '#EXT-X-SESSION-KEY:METHOD=AES-128,URI="key"\n'
    elif change == "no_cors":
        feed.cors = "null"
    elif change == "external_segment":
        feed.media = feed.media.replace("segment-0.ts", "http://192.168.1.1/admin")
    elif change == "live":
        feed.media = feed.media.replace("#EXT-X-ENDLIST\n", "")
    elif change == "not_playlist":
        feed.master = "not a playlist"
    elif change == "invalid_json":
        feed.player_text = "not json"
    elif change == "multiple_pid":
        feed.watch_html = WATCH + '<div class="rowclick" data-typ="m" data-pid="988"></div>'
    elif change == "missing_pid":
        feed.watch_html = '<div data-typ="m" data-pid="987"></div>'
    elif change == "bad_manifest_mime":
        feed.manifest_mime = "video/mp4"
    assert playback(feed) is None
    assert f"Flixtor Cast rejected tmdb_id=42 reason={reason}" in caplog.messages
    assert "synthetic-secret" not in caplog.text


def test_movie_only_and_sensitive_url_is_not_logged(caplog):
    feed = PlaybackFeed()
    subject = FlixtorService("https://flixtor.vip", transport=httpx.MockTransport(feed))
    try:
        assert subject.playback(TitleRef(kind="tv", tmdb_id=42), "tt1160419", credentials()) is None
        with caplog.at_level(logging.DEBUG):
            assert subject.playback(TitleRef(kind="movie", tmdb_id=42), "tt1160419", credentials()).url == MEDIA_URL
    finally:
        subject.close()
    assert "synthetic-secret" not in caplog.text


def test_temporary_provider_and_manifest_failures_are_distinct_from_unsupported_media():
    feed = PlaybackFeed()
    feed.search_status = 503
    with pytest.raises(FlixtorUnavailable):
        playback(feed)

    feed = PlaybackFeed()
    feed.manifest_status = 503
    with pytest.raises(FlixtorUnavailable):
        playback(feed)


def test_trickling_sign_in_response_cannot_exceed_resolution_deadline(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(module, "monotonic", lambda: clock[0])

    class Trickle(httpx.SyncByteStream):
        def __iter__(self):
            yield HOME[:20].encode()
            clock[0] = 11.0
            yield HOME[20:].encode()

    class TricklingFeed(PlaybackFeed):
        def __call__(self, request):
            if request.url.path == "/":
                return httpx.Response(200, headers={"Content-Type": "text/html; charset=utf-8"},
                                      stream=Trickle())
            return super().__call__(request)

    feed = TricklingFeed()
    subject = FlixtorService("https://flixtor.vip", transport=httpx.MockTransport(feed))
    try:
        with pytest.raises(FlixtorUnavailable):
            subject.playback(TitleRef(kind="movie", tmdb_id=42), "tt1160419", credentials(), deadline=10)
        assert clock[0] == 11.0 and feed.manifest_calls == []
    finally:
        subject.close()
