import asyncio
import re

import httpx
from pydantic import SecretStr
import pytest
from fastapi.testclient import TestClient

from family_cinema.plex_relay import PlexRelay, PlexRelayError
from family_cinema.providers.plex import PlexStream
from family_cinema.remote_media import HLS, RelayPlaylistMedia

ORIGIN = "http://192.168.1.20:8100"
MASTER = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nvideo.m3u8\n"
SUBTITLES = "#EXTM3U\n#EXTINF:1,\nhttps://example.invalid/en.vtt\n#EXT-X-ENDLIST\n"
MIME = "application/vnd.apple.mpegurl"


def issue(relay, valid=lambda: True, native_player=False):
    return asyncio.run(relay.issue_playlists(MASTER, SUBTITLES, native_player, valid))


def capability(media):
    return media.url.split("/")[-2]


def test_relay_serves_both_playlists_from_memory():
    relay = PlexRelay(ORIGIN)
    media, _revoke = issue(relay)
    media.validate()
    assert media.media_type == HLS and re.fullmatch(
        re.escape(ORIGIN) + r"/cast-hls/[A-Za-z0-9_-]{43}/master\.m3u8", media.url)
    client = TestClient(relay.app)
    base = f"/cast-hls/{capability(media)}"
    for name, body in (("master.m3u8", MASTER), ("subtitles.m3u8", SUBTITLES)):
        response = client.get(f"{base}/{name}")
        assert response.status_code == 200 and response.text == body
        assert response.headers["content-type"] == MIME
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["access-control-allow-origin"] == "*"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "no-referrer"
        head = client.head(f"{base}/{name}")
        assert head.status_code == 200 and head.content == b""
        assert head.headers["content-length"] == str(len(body.encode()))
    options = client.options(f"{base}/master.m3u8")
    assert options.status_code == 204
    assert options.headers["access-control-allow-methods"] == "GET, HEAD, OPTIONS"
    assert options.headers["access-control-allow-private-network"] == "true"


def test_relay_refuses_unknown_names_queries_and_revoked_leases():
    relay = PlexRelay(ORIGIN)
    media, revoke = issue(relay)
    client = TestClient(relay.app)
    base = f"/cast-hls/{capability(media)}"
    assert client.get(f"{base}/other.m3u8").status_code == 404
    assert client.get(f"{base}/master.m3u8?x=1").status_code == 404
    assert client.get(f"/cast-hls/{'A' * 43}/master.m3u8").status_code == 404
    assert client.get(f"{base}/master.m3u8").status_code == 200
    revoke()
    assert client.get(f"{base}/master.m3u8").status_code == 404

    allowed = [True]
    media, _ = issue(relay, valid=lambda: allowed[0])
    base = f"/cast-hls/{capability(media)}"
    assert client.get(f"{base}/subtitles.m3u8").status_code == 200
    allowed[0] = False
    assert client.get(f"{base}/subtitles.m3u8").status_code == 404
    asyncio.run(relay.revoke_invalid())
    assert not relay.leases


def test_relay_playlists_need_a_configured_relay():
    with pytest.raises(PlexRelayError, match=re.escape(
            "Subtitles need the Cast media relay. Ask an administrator to set it up.")):
        issue(PlexRelay(None))


def test_relay_playlist_lease_activates_on_master_get_and_counts_toward_limit(monkeypatch):
    relay = PlexRelay(ORIGIN)
    media, _ = issue(relay)
    lease = relay.leases[capability(media)]
    client = TestClient(relay.app)
    base = f"/cast-hls/{capability(media)}"
    client.head(f"{base}/master.m3u8")
    client.get(f"{base}/subtitles.m3u8")
    assert not lease.active
    client.get(f"{base}/master.m3u8")
    assert lease.active
    monkeypatch.setattr("family_cinema.plex_relay.MAX_LEASES", 2)
    issue(relay)
    with pytest.raises(PlexRelayError, match="^Too many Cast streams are active\\.$"):
        issue(relay)
    relay.revoke_all()
    assert not relay.leases


def test_subtitle_leases_count_toward_the_plex_limit_with_one_message(monkeypatch):
    async def upstream(request):
        return httpx.Response(206, headers={"Content-Range": "bytes 0-0/16"}, content=b"\0")

    relay = PlexRelay(ORIGIN, transport=httpx.MockTransport(upstream))
    source = PlexStream("http://192.168.1.30:32400/library/parts/1/file.mp4", "synthetic-client",
                        SecretStr("synthetic-token"), "video/mp4")
    monkeypatch.setattr("family_cinema.plex_relay.MAX_LEASES", 1)
    issue(relay)
    with pytest.raises(PlexRelayError, match="^Too many Cast streams are active\\.$"):
        asyncio.run(relay.issue(source, False, lambda: True))


def test_relay_playlist_media_validation():
    good = f"{ORIGIN}/cast-hls/{'a' * 43}/master.m3u8"
    RelayPlaylistMedia(good).validate()
    assert RelayPlaylistMedia(good, True).cast_content_type == "video"
    assert RelayPlaylistMedia(good).cast_content_type == HLS
    for bad in (good + "?x=1", good + "#f", good.replace("master", "other"),
                f"https://192.168.1.20:8100/cast-hls/{'a' * 43}/master.m3u8",
                f"http://8.8.8.8:8100/cast-hls/{'a' * 43}/master.m3u8",
                f"http://u@192.168.1.20:8100/cast-hls/{'a' * 43}/master.m3u8",
                f"{ORIGIN}/cast-hls/short/master.m3u8"):
        with pytest.raises(ValueError):
            RelayPlaylistMedia(bad).validate()
