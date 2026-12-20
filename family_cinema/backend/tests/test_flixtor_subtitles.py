from family_cinema.providers.flixtor_subtitles import (
    SUBTITLE_PLAYLIST,
    caption_tracks,
    choose_caption,
    subtitle_master,
    subtitle_playlist,
)
from family_cinema.providers.flixtor_tracks import _attributes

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
