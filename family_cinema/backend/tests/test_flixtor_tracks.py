import json

import httpx
import pytest

from family_cinema import flixtor_track_check
from family_cinema.models import TitleRef
from family_cinema.providers.flixtor import FlixtorService, FlixtorUnavailable
from family_cinema.providers.flixtor_tracks import summarize_player, summarize_playlist
from test_flixtor_episode_playback import EpisodeFeed, episode
from test_flixtor_lookup import credentials
from test_flixtor_playback import MEDIA_URL, PlaybackFeed, encoded

MASTER_WITH_RENDITIONS = "\n".join([
    "#EXTM3U",
    '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",LANGUAGE="en",NAME="English",DEFAULT=YES,AUTOSELECT=YES,'
    'URI="audio/en.m3u8?sig=synthetic-secret"',
    '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",LANGUAGE="es",NAME="Español",DEFAULT=NO,AUTOSELECT=YES,'
    'URI="audio/es.m3u8?sig=synthetic-secret"',
    '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",LANGUAGE="is",NAME="Íslenska",DEFAULT=NO,FORCED=NO,'
    'URI="subs/is.m3u8?sig=synthetic-secret"',
    '#EXT-X-STREAM-INF:BANDWIDTH=1000,RESOLUTION=1280x720,CODECS="avc1.64001f,mp4a.40.2",'
    'AUDIO="aud",SUBTITLES="subs"',
    "720.m3u8?sig=synthetic-secret",
    "",
])

PLAYER = {
    "file": MEDIA_URL,
    "tracks": [
        {"file": "https://subs.example.test/a/b/en.vtt?token=synthetic-secret", "label": "English",
         "kind": "captions", "default": True},
        {"file": "https://subs.example.test/a/b/is.srt", "label": "Íslenska", "kind": "captions"},
        {"file": "https://img.example.test/thumbs.vtt", "kind": "thumbnails"},
    ],
    "downloadId": "synthetic-download-id",
    "image": "https://img.example.test/poster.jpg?synthetic-secret",
}


def no_secrets(report):
    text = json.dumps(report, ensure_ascii=False)
    assert "synthetic" not in text
    assert "://" not in text
    assert "sig=" not in text and "token=" not in text


def test_playlist_summary_lists_renditions_without_their_addresses():
    summary = summarize_playlist(MASTER_WITH_RENDITIONS)
    assert summary["kind"] == "master"
    assert summary["renditions"] == [
        {"type": "AUDIO", "group": "aud", "language": "en", "name": "English",
         "default": True, "autoselect": True, "forced": False, "has_uri": True},
        {"type": "AUDIO", "group": "aud", "language": "es", "name": "Español",
         "default": False, "autoselect": True, "forced": False, "has_uri": True},
        {"type": "SUBTITLES", "group": "subs", "language": "is", "name": "Íslenska",
         "default": False, "autoselect": False, "forced": False, "has_uri": True},
    ]
    assert summary["variants"] == [
        {"bandwidth": 1000, "resolution": "1280x720", "codecs": "avc1.64001f,mp4a.40.2",
         "audio": "aud", "subtitles": "subs"},
    ]
    no_secrets(summary)


def test_media_playlist_summary_says_the_audio_is_muxed():
    summary = summarize_playlist("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nseg.ts\n#EXT-X-ENDLIST\n")
    assert summary == {"kind": "media", "renditions": [], "variants": []}


def test_player_summary_keeps_track_labels_and_drops_addresses_and_ids():
    summary = summarize_player(PLAYER)
    assert summary["keys"] == ["downloadId", "file", "image", "tracks"]
    assert summary["lists"] == {"tracks": [
        {"kind": "captions", "label": "English", "default": True,
         "file": {"host": "subs.example.test", "extension": "vtt"}},
        {"kind": "captions", "label": "Íslenska",
         "file": {"host": "subs.example.test", "extension": "srt"}},
        {"kind": "thumbnails", "file": {"host": "img.example.test", "extension": "vtt"}},
    ]}
    no_secrets(summary)


def test_player_summary_truncates_and_strips_control_characters():
    summary = summarize_player({"file": MEDIA_URL, "tracks": [{"label": "x\u0000\n" + "y" * 200}]})
    label = summary["lists"]["tracks"][0]["label"]
    assert label == "x" + "y" * 63


def run_report(feed, ref=None):
    subject = FlixtorService("https://flixtor.vip", transport=httpx.MockTransport(feed))
    try:
        return subject.track_report(ref or TitleRef(kind="movie", tmdb_id=1), "tt1160419", credentials())
    finally:
        subject.close()


@pytest.mark.parametrize("obfuscated", [False, True])
def test_movie_report_combines_player_tracks_and_stream_renditions(obfuscated):
    feed = PlaybackFeed()
    feed.master = MASTER_WITH_RENDITIONS
    feed.player_text = encoded(PLAYER) if obfuscated else json.dumps(PLAYER)
    report = run_report(feed)
    assert report["status"] == "found"
    assert report["stream"]["host"] == "media.xcdn.to"
    assert report["stream"]["cast_flag"] is True
    assert [item["language"] for item in report["stream"]["playlist"]["renditions"]] == ["en", "es", "is"]
    assert [item.get("label") for item in report["player"]["lists"]["tracks"]] == ["English", "Íslenska", None]
    # Only the top-level playlist is read; renditions and segments are not fetched.
    assert feed.manifest_calls == ["/hls/master"]
    no_secrets(report)


def test_episode_report_uses_the_exact_episode_player():
    feed = EpisodeFeed()
    report = run_report(feed, episode(2, 6))
    assert report["status"] == "found"
    assert feed.player_calls == ["/ajax/v4/e/555/2/6"]
    assert report["stream"]["playlist"]["kind"] == "master"


def test_report_without_a_title_match_is_not_found():
    feed = PlaybackFeed()
    feed.search_html = ""
    assert run_report(feed) == {"status": "not_found"}


def test_report_describes_a_stream_outside_the_cdn_without_reading_it():
    feed = PlaybackFeed()
    feed.player_text = json.dumps({**PLAYER, "file": "https://elsewhere.example.test/master.m3u8?sig=synthetic"})
    report = run_report(feed)
    assert report["status"] == "found"
    assert report["stream"] == {"host": "elsewhere.example.test", "cast_flag": False,
                                "playlist": None, "reason": "stream_url"}
    assert feed.manifest_calls == []
    no_secrets(report)


def test_report_raises_when_flixtor_is_unavailable():
    feed = PlaybackFeed()
    feed.home_status = 503
    with pytest.raises(FlixtorUnavailable):
        run_report(feed)


def test_command_requires_credentials_in_the_environment(monkeypatch, capsys):
    monkeypatch.delenv("FLIXTOR_EMAIL", raising=False)
    monkeypatch.delenv("FLIXTOR_PASSWORD", raising=False)
    assert flixtor_track_check.main(["tt1160419"]) == 2
    assert "FLIXTOR_EMAIL" in capsys.readouterr().err


@pytest.mark.parametrize("args", [["not-an-id"], ["tt1160419", "--season", "1"], ["tt1160419", "--episode", "1"]])
def test_command_rejects_bad_arguments(args, monkeypatch):
    monkeypatch.setenv("FLIXTOR_EMAIL", "viewer@example.com")
    monkeypatch.setenv("FLIXTOR_PASSWORD", "synthetic")
    with pytest.raises(SystemExit) as exit_info:
        flixtor_track_check.main(args)
    assert exit_info.value.code == 2


def test_command_prints_the_sanitized_report(monkeypatch, capsys):
    monkeypatch.setenv("FLIXTOR_EMAIL", "viewer@example.com")
    monkeypatch.setenv("FLIXTOR_PASSWORD", "synthetic private Flixtor value")
    monkeypatch.setenv("FLIXTOR_URL", "https://flixtor.vip")
    feed = EpisodeFeed()
    feed.master = MASTER_WITH_RENDITIONS
    monkeypatch.setattr(flixtor_track_check, "TRANSPORT", httpx.MockTransport(feed))
    assert flixtor_track_check.main(["tt0203259", "--season", "2", "--episode", "6"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "found"
    assert feed.player_calls == ["/ajax/v4/e/555/2/6"]
    no_secrets(report)
