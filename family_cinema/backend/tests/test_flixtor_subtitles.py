import dataclasses
import json
import logging

import httpx
import pytest

from family_cinema.models import TitleRef
from family_cinema.providers.flixtor import FlixtorService, FlixtorUnavailable
from family_cinema.providers.flixtor_subtitles import (
    SUBTITLE_PLAYLIST,
    CaptionChoice,
    caption_tracks,
    choose_caption,
    subtitle_master,
    subtitle_playlist,
)
from family_cinema.providers.flixtor_tracks import _attributes
from test_flixtor_episode_playback import EpisodeFeed, episode
from test_flixtor_lookup import credentials
from test_flixtor_playback import MEDIA_URL, PlaybackFeed

ORIGIN = "https://flixtor.vip"
MASTER_URL = "https://media.xcdn.to/hls/master?vp=1&sig=synthetic"
VTT = "https://flixtor.vip/sub/a/en.vtt"

MASTER = "\n".join([
    "#EXTM3U",
    '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Original",DEFAULT=YES,URI="audio/a.m3u8"',
    '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="old",NAME="Old",URI="old.m3u8"',
    '#EXT-X-STREAM-INF:BANDWIDTH=1000,AUDIO="aud"',
    "v720/index.m3u8",
    '#EXT-X-STREAM-INF:BANDWIDTH=2000,AUDIO="aud",SUBTITLES="old"',
    "v1080/index.m3u8",
    "",
])


def caption(label, url=VTT, **extra):
    return {"kind": "captions", "label": label, "file": url, **extra}


def test_caption_tracks_keep_captions_on_the_flixtor_host():
    payload = {"tracks": [
        caption("English", default=True),
        caption("French", "https://flixtor.vip/sub/a/fr.vtt"),
        {"kind": "thumbnails", "file": "https://flixtor.vip/t/a.vtt"},
        caption("Evil", "https://evil.example/x.vtt"),
        caption("Token", VTT + "?token=x"),
        caption("Srt", "https://flixtor.vip/sub/a/en.srt"),
        caption("Plain", "http://flixtor.vip/sub/a/en.vtt"),
    ]}
    tracks = caption_tracks(payload, ORIGIN)
    assert [(t.label, t.default) for t in tracks] == [("English", True), ("French", False)]
    assert choose_caption(tracks, "French").url.endswith("fr.vtt")
    assert choose_caption(tracks, "german") is None
    assert VTT not in repr(tracks)


def test_caption_labels_are_cleaned_and_deduplicated():
    payload = {"tracks": [
        caption('Eng"lish\n'),
        caption("English", "https://flixtor.vip/sub/a/other.vtt"),
        caption("x" * 100, "https://flixtor.vip/sub/a/long.vtt"),
    ]}
    tracks = caption_tracks(payload, ORIGIN)
    assert [t.label for t in tracks] == ["English", "x" * 64]
    assert tracks[0].url == VTT


def test_subtitle_master_adds_one_rendition_and_absolute_variants():
    out = subtitle_master(MASTER, MASTER_URL, "English")
    lines = out.splitlines()
    assert out.endswith("\n")
    subs = [line for line in lines if "TYPE=SUBTITLES" in line]
    assert subs == ['#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="fc-subs",NAME="English",DEFAULT=YES,AUTOSELECT=YES,URI="subtitles.m3u8"']
    assert SUBTITLE_PLAYLIST == "subtitles.m3u8"
    assert lines.index(subs[0]) < min(i for i, line in enumerate(lines) if line.startswith("#EXT-X-STREAM-INF"))
    stream = [line for line in lines if line.startswith("#EXT-X-STREAM-INF")]
    assert len(stream) == 2
    assert all(line.endswith(',SUBTITLES="fc-subs"') and line.count("SUBTITLES=") == 1 for line in stream)
    uris = [line for line in lines if line and not line.startswith("#")]
    assert uris == ["https://media.xcdn.to/hls/v720/index.m3u8", "https://media.xcdn.to/hls/v1080/index.m3u8"]
    audio = next(line for line in lines if "TYPE=AUDIO" in line)
    assert _attributes(audio)["URI"] == "https://media.xcdn.to/hls/audio/a.m3u8"


def test_subtitle_master_absolutises_uris_on_other_tags():
    master = MASTER.replace("#EXT-X-STREAM-INF:BANDWIDTH=1000",
                            '#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH=100,URI="iframe/i.m3u8"\n#EXT-X-STREAM-INF:BANDWIDTH=1000', 1)
    out = subtitle_master(master, MASTER_URL, "English")
    iframe = next(line for line in out.splitlines() if line.startswith("#EXT-X-I-FRAME-STREAM-INF"))
    assert _attributes(iframe)["URI"] == "https://media.xcdn.to/hls/iframe/i.m3u8"
    assert 'URI="subtitles.m3u8"' in out


def test_caption_tracks_reject_unsafe_urls():
    bad = [
        "https://flixtor.vip/a\nhttps://evil.example/x.vtt",
        "https://flixtor.vip/a\t/en.vtt",
        "https://flixtor.vip/a b/en.vtt",
        "https://user@flixtor.vip/a.vtt",
        "https://flixtor.vip/a.vtt#x",
    ]
    payload = {"tracks": [caption(f"T{i}", url) for i, url in enumerate(bad)] + [caption("Good")]}
    assert [t.label for t in caption_tracks(payload, ORIGIN)] == ["Good"]


def test_subtitle_master_wraps_a_media_playlist():
    media = "#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\nseg0.ts\n#EXT-X-ENDLIST\n"
    out = subtitle_master(media, MASTER_URL, "English")
    assert out.splitlines() == [
        "#EXTM3U",
        '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="fc-subs",NAME="English",DEFAULT=YES,AUTOSELECT=YES,URI="subtitles.m3u8"',
        '#EXT-X-STREAM-INF:BANDWIDTH=1,SUBTITLES="fc-subs"',
        MASTER_URL,
    ]


def test_subtitle_master_label_cannot_break_the_tag():
    nasty = caption_tracks({"tracks": [caption('Eng"l,ish\nx')]}, ORIGIN)[0].label
    clean = caption_tracks({"tracks": [caption("Engl,ishx")]}, ORIGIN)[0].label
    out = subtitle_master(MASTER, MASTER_URL, nasty)
    line = next(l for l in out.splitlines() if "TYPE=SUBTITLES" in l)
    assert _attributes(line)["NAME"] == nasty == "Engl,ishx"
    assert len(out.splitlines()) == len(subtitle_master(MASTER, MASTER_URL, clean).splitlines())


def test_subtitle_playlist_is_one_vod_segment():
    out = subtitle_playlist(VTT, 8177.928)
    assert out.splitlines() == [
        "#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-TARGETDURATION:8178",
        "#EXTINF:8177.928,", VTT, "#EXT-X-ENDLIST",
    ]
    assert out.endswith("#EXT-X-ENDLIST\n")


# --- service: cast_stream and caption_choices ---

SERVICE_CAPTIONS = [
    {"kind": "captions", "label": "English", "file": "https://flixtor.vip/sub/a/en.vtt", "default": True},
    {"kind": "captions", "label": "French", "file": "https://flixtor.vip/sub/a/fr.vtt"},
]


def captioned(feed):
    feed.player_text = json.dumps({"file": MEDIA_URL, "tracks": SERVICE_CAPTIONS})
    return feed


def subject(feed):
    return FlixtorService("https://flixtor.vip", transport=httpx.MockTransport(feed))


MOVIE = TitleRef(kind="movie", tmdb_id=42)


def test_cast_stream_returns_captions_and_duration():
    feed = captioned(PlaybackFeed())
    service = subject(feed)
    try:
        stream = service.cast_stream(MOVIE, "tt1160419", credentials())
    finally:
        service.close()
    assert stream.duration == 4.0
    assert [c.label for c in stream.captions] == ["English", "French"]
    assert stream.playlist.startswith("#EXTM3U")
    assert "sig=" not in repr(stream)


def test_caption_choices_lists_labels_without_reading_playlists():
    feed = captioned(PlaybackFeed())
    service = subject(feed)
    try:
        choices = service.caption_choices(MOVIE, "tt1160419", credentials())
    finally:
        service.close()
    assert feed.manifest_calls == []
    assert choices == [CaptionChoice(label="English", default=True),
                       CaptionChoice(label="French", default=False)]


class CountingFeed(PlaybackFeed):
    def __init__(self):
        super().__init__()
        self.players = []

    def __call__(self, request):
        if request.url.path.startswith("/ajax/v4/"):
            self.players.append(request.url.path)
        return super().__call__(request)


def player_requests(feed):
    return feed.players


def test_caption_choices_are_cached_per_subject():
    feed = captioned(EpisodeFeed())
    service = subject(feed)
    try:
        service.caption_choices(episode(), "tt0203259", credentials())
        service.caption_choices(episode(), "tt0203259", credentials())
    finally:
        service.close()
    assert feed.player_calls == ["/ajax/v4/e/555/2/6"]


def test_caption_choices_miss_when_the_credentials_revision_changes():
    feed = captioned(CountingFeed())
    service = subject(feed)
    other = dataclasses.replace(credentials(), revision="other-revision")
    try:
        service.caption_choices(MOVIE, "tt1160419", credentials())
        service.caption_choices(MOVIE, "tt1160419", other)
    finally:
        service.close()
    assert player_requests(feed) == ["/ajax/v4/m/987"] * 2


def test_caption_choices_for_a_missing_title_are_empty_and_cached():
    feed = captioned(CountingFeed())
    feed.search_html = ""
    service = subject(feed)
    try:
        assert service.caption_choices(MOVIE, "tt1160419", credentials()) == []
        searches = feed.searches
        assert service.caption_choices(MOVIE, "tt1160419", credentials()) == []
    finally:
        service.close()
    assert feed.searches == searches and player_requests(feed) == []


def test_caption_choices_do_not_cache_a_temporary_failure():
    class Flaky(CountingFeed):
        down = True

        def __call__(self, request):
            if request.url.path == "/ajax/v4/m/987" and self.down:
                self.players.append(request.url.path)
                return httpx.Response(503)
            return super().__call__(request)

    feed = captioned(Flaky())
    service = subject(feed)
    try:
        with pytest.raises(FlixtorUnavailable):
            service.caption_choices(MOVIE, "tt1160419", credentials())
        feed.down = False
        choices = service.caption_choices(MOVIE, "tt1160419", credentials())
    finally:
        service.close()
    assert [c.label for c in choices] == ["English", "French"]
    assert player_requests(feed) == ["/ajax/v4/m/987"] * 2


def test_caption_choices_do_not_cache_a_rejected_player_payload(caplog):
    feed = CountingFeed()
    feed.player_text = "not json"
    service = subject(feed)
    try:
        with caplog.at_level(logging.WARNING):
            assert service.caption_choices(MOVIE, "tt1160419", credentials()) == []
        captioned(feed)
        choices = service.caption_choices(MOVIE, "tt1160419", credentials())
    finally:
        service.close()
    assert len(choices) == 2
    assert "reason=" in caplog.text and "tmdb_id=42" in caplog.text
    assert "https://" not in caplog.text and "sig=" not in caplog.text


class AudioFeed(PlaybackFeed):
    def __call__(self, request):
        if request.url.path == "/hls/audio":
            self.manifest_calls.append(request.url.path)
            return httpx.Response(200, text="#EXTM3U\n#EXTINF:9,\na.ts\n#EXT-X-ENDLIST\n", headers={
                "Content-Type": "application/x-mpegURL", "Access-Control-Allow-Origin": "*"})
        return super().__call__(request)


def cast(feed):
    service = subject(feed)
    try:
        return service.cast_stream(MOVIE, "tt1160419", credentials())
    finally:
        service.close()


def test_duration_comes_from_the_video_variant_not_a_listed_audio_rendition():
    feed = AudioFeed()
    feed.master = ('#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="x",URI="audio"\n'
                   '#EXT-X-STREAM-INF:BANDWIDTH=1000,AUDIO="a"\n720\n')
    stream = cast(feed)
    assert stream.duration == 4.0
    assert "/hls/audio" in feed.manifest_calls


def test_duration_of_a_media_playlist_file_is_its_own_sum():
    feed = PlaybackFeed()
    feed.master = "#EXTM3U\n#EXTINF:2.5,\na.ts\n#EXTINF:3,\nb.ts\n#EXT-X-ENDLIST\n"
    assert cast(feed).duration == 5.5


@pytest.mark.parametrize("kind", ["zero", "audio_only", "malformed"])
def test_stream_without_a_positive_video_duration_still_resolves_without_one(kind, caplog):
    """Off casts never depended on #EXTINF, so a missing duration only rules out subtitles."""
    feed = AudioFeed()
    if kind == "zero":
        feed.master = "#EXTM3U\n#EXTINF:0,\na.ts\n#EXT-X-ENDLIST\n"
    elif kind == "malformed":
        feed.master = "#EXTM3U\n#EXTINF:2,\na.ts\n#EXTINF:soon,\nb.ts\n#EXT-X-ENDLIST\n"
    else:
        feed.master = '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="x",URI="audio"\n'
    with caplog.at_level(logging.WARNING):
        stream = cast(feed)
    assert stream is not None and stream.media.url == MEDIA_URL
    assert stream.duration is None
    assert "reason=" not in caplog.text


@pytest.mark.parametrize("duration", [0, -1, float("nan"), float("inf")])
def test_subtitle_playlist_needs_a_finite_positive_duration(duration):
    with pytest.raises(ValueError):
        subtitle_playlist(VTT, duration)


def test_caption_choices_for_an_episode_use_the_episode_player():
    feed = captioned(EpisodeFeed())
    service = subject(feed)
    try:
        choices = service.caption_choices(episode(), "tt0203259", credentials())
    finally:
        service.close()
    assert feed.player_calls == ["/ajax/v4/e/555/2/6"]
    assert [c.label for c in choices] == ["English", "French"]
