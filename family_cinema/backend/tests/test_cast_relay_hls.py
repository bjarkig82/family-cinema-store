"""The Cast media relay serving Jellyfin direct streams and proxied, rewritten HLS."""
import asyncio
import logging
import re
import socket
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from family_cinema.plex_relay import START_LEASE, HlsProxyLease, PlexRelay, PlexRelayError
from family_cinema.providers.jellyfin import JellyfinHls, JellyfinStream
from family_cinema.remote_media import HLS, PlexRelayMedia, RelayHlsMedia
from jellyfin_fixture import (MOVIE_ID, ORIGIN as SERVER, PLAY_SESSION_ID, SEGMENT_BYTES, STREAM_BYTES, TOKEN,
                              JellyfinFixture, streamed)

RELAY = "http://192.168.1.20:8100"
DEVICE = "family-cinema-test-device"
MPEGURL = "application/vnd.apple.mpegurl"
MASTER = f"{SERVER}/videos/{MOVIE_ID}/master.m3u8?MediaSourceId={MOVIE_ID}&PlaySessionId={PLAY_SESSION_ID}"
DIRECT = f"{SERVER}/Videos/{MOVIE_ID}/stream?static=true&mediaSourceId={MOVIE_ID}"
SERVED_NAME = re.compile(r"p[0-9]{1,5}\.m3u8|s[0-9]{1,5}\.(?:ts|mp4|m4s|aac|vtt)")
SECRETS = ("192.168.1.10", ":8096", "apikey", "api_key", TOKEN.lower())


class Recorder:
    """Wraps an upstream handler and keeps every request, headers included."""

    def __init__(self, handler):
        self.handler, self.requests = handler, []

    def __call__(self, request):
        self.requests.append(request)
        return self.handler(request)


def hls_source(url=MASTER):
    return JellyfinHls(url, SecretStr(TOKEN), DEVICE, PLAY_SESSION_ID)


def direct_source(url=DIRECT, mime="video/mp4"):
    return JellyfinStream(url, SecretStr(TOKEN), DEVICE, mime)


def relay_for(handler):
    return PlexRelay(RELAY, transport=httpx.MockTransport(handler))


def issue_hls(relay, valid=lambda: True, on_end=None, source=None):
    ended = []
    media, revoke = asyncio.run(relay.issue_hls(source or hls_source(), False, valid,
                                                on_end or (lambda: ended.append(1))))
    return media, revoke, ended


def base(media):
    return urlsplit(media.url).path.rsplit("/", 1)[0]


def served_uris(text):
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    return lines + re.findall(r'URI="([^"]*)"', text)


def assert_hidden(text):
    lowered = text.lower()
    for secret in SECRETS:
        assert secret not in lowered, secret
    assert "://" not in text


def crawl(client, media):
    """GET main.m3u8 and every playlist it references; return {name: response}."""
    pending, seen = ["main.m3u8"], {}
    while pending:
        name = pending.pop(0)
        if name in seen:
            continue
        response = seen[name] = client.get(f"{base(media)}/{name}")
        assert response.status_code == 200, (name, response.status_code)
        if name.endswith(".m3u8"):
            assert response.headers["content-type"] == MPEGURL
            assert response.headers["cache-control"] == "no-store"
            assert_hidden(response.text)
            for uri in served_uris(response.text):
                assert SERVED_NAME.fullmatch(uri), uri
                if uri.endswith(".m3u8"):
                    pending.append(uri)
    return seen


def secret_params(requests):
    return [name for request in requests for name in request.url.params.keys()
            if name.lower() in ("apikey", "api_key")]


def test_hls_playlists_hide_upstream_and_token():
    upstream = Recorder(JellyfinFixture())
    relay = relay_for(upstream)
    media, _revoke, _ended = issue_hls(relay)
    media.validate()
    assert re.fullmatch(re.escape(RELAY) + r"/relay-hls/[A-Za-z0-9_-]{43}/main\.m3u8", media.url)
    assert media.media_type == HLS
    seen = crawl(TestClient(relay.app), media)
    assert set(seen) == {"main.m3u8", "p0.m3u8"}
    assert served_uris(seen["p0.m3u8"].text) == ["s1.ts", "s2.ts"]
    assert [request.url.path for request in upstream.requests] == [
        f"/videos/{MOVIE_ID}/master.m3u8", f"/videos/{MOVIE_ID}/main.m3u8"]
    assert not secret_params(upstream.requests)
    assert all(f'Token="{TOKEN}"' in request.headers["authorization"] for request in upstream.requests)
    lease = relay.leases[base(media).rsplit("/", 1)[1]]
    assert TOKEN not in repr(lease) and "192.168.1.10" not in repr(lease)


def test_hls_rewrites_uri_attributes_and_absolute_same_origin_uris():
    video = f"{SERVER}/videos/{MOVIE_ID}"
    playlists = {
        "/videos/x/master.m3u8": (
            "#EXTM3U\n"
            f'#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",URI="subs/en.m3u8?ApiKey={TOKEN}"\n'
            f'#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH=1,URI="{video}/iframes.m3u8?api_Key={TOKEN}&x=1"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=2,SUBTITLES="subs"\n'
            f"{video}/main.m3u8?MediaSourceId=m&apikey={TOKEN}\n"
        ),
        f"/videos/{MOVIE_ID}/main.m3u8": (
            "#EXTM3U\n#EXT-X-VERSION:7\n"
            f'#EXT-X-KEY:METHOD=AES-128,URI="{video}/key.bin?API_KEY={TOKEN}"\n'
            f'#EXT-X-MAP:URI="hls1/main/-1.mp4?ApiKey={TOKEN}"\n'
            "#EXTINF:6.0,\n"
            f"hls1/main/0.m4s?ApiKey={TOKEN}\n"
            "#EXTINF:6.0,\n"
            f"{video}/hls1/main/1.m4s\n"
            "#EXT-X-ENDLIST\n"
        ),
        "/videos/x/subs/en.m3u8": f"#EXTM3U\n#EXTINF:6.0,\n../../{MOVIE_ID}/subs/0.vtt?ApiKey={TOKEN}\n",
        f"/videos/{MOVIE_ID}/iframes.m3u8": "#EXTM3U\n#EXT-X-ENDLIST\n",
    }

    def handler(request):
        assert f'Token="{TOKEN}"' in request.headers["authorization"]
        if request.url.path in playlists:
            return httpx.Response(200, text=playlists[request.url.path])
        return streamed(200, b"segment:" + request.url.path.encode(), {})

    upstream = Recorder(handler)
    relay = relay_for(upstream)
    media, _revoke, _ended = issue_hls(relay, source=hls_source(f"{SERVER}/videos/x/master.m3u8"))
    client = TestClient(relay.app)
    seen = crawl(client, media)
    master = seen["main.m3u8"].text
    assert 'URI="p0.m3u8"' in master and 'URI="p1.m3u8"' in master and "\np2.m3u8\n" in master
    # The crawl reads p2 (the variant line) before p0 and p1 (URI attributes).
    main = seen["p2.m3u8"].text
    assert 'METHOD=AES-128,URI="s3.ts"' in main and '#EXT-X-MAP:URI="s4.mp4"' in main
    assert served_uris(main) == ["s5.m4s", "s6.m4s", "s3.ts", "s4.mp4"]
    assert served_uris(seen["p0.m3u8"].text) == ["s7.vtt"]
    for name, path, kind in (("s4.mp4", "/hls1/main/-1.mp4", "video/mp4"),
                             ("s5.m4s", "/hls1/main/0.m4s", "video/iso.segment"),
                             ("s6.m4s", "/hls1/main/1.m4s", "video/iso.segment"),
                             ("s7.vtt", "/subs/0.vtt", "text/vtt")):
        response = client.get(f"{base(media)}/{name}")
        assert response.status_code == 200 and response.content == f"segment:/videos/{MOVIE_ID}{path}".encode()
        assert response.headers["content-type"] == kind
    # A key file is not a type the relay serves, so its URI is dropped.
    assert client.get(f"{base(media)}/s3.ts").status_code == 502
    paths = [request.url.path for request in upstream.requests]
    assert not secret_params(upstream.requests)
    assert f"/videos/{MOVIE_ID}/key.bin" not in paths
    iframes = upstream.requests[paths.index(f"/videos/{MOVIE_ID}/iframes.m3u8")]
    assert dict(iframes.url.params) == {"x": "1"}


def test_hls_replayed_playlist_reuses_paths_and_bounds_its_size(monkeypatch):
    relay = relay_for(JellyfinFixture())
    media, _revoke, _ended = issue_hls(relay)
    client = TestClient(relay.app)
    crawl(client, media)
    lease = relay.leases[base(media).rsplit("/", 1)[1]]
    assert len(lease.paths) == 3
    for _ in range(3):
        assert client.get(f"{base(media)}/p0.m3u8").text.count("s1.ts") == 1
        assert client.get(f"{base(media)}/main.m3u8").status_code == 200
    assert len(lease.paths) == 3

    monkeypatch.setattr("family_cinema.plex_relay.MAX_HLS_PATHS", 2)
    media, _revoke, _ended = issue_hls(relay)
    assert client.get(f"{base(media)}/main.m3u8").status_code == 200
    assert client.get(f"{base(media)}/p0.m3u8").status_code == 502
    monkeypatch.setattr("family_cinema.plex_relay.MAX_PLAYLIST_BYTES", 32)
    media, _revoke, _ended = issue_hls(relay)
    assert client.get(f"{base(media)}/main.m3u8").status_code == 502


def test_hls_segments_stream_with_header_auth():
    upstream = Recorder(JellyfinFixture())
    relay = relay_for(upstream)
    media, _revoke, _ended = issue_hls(relay)
    client = TestClient(relay.app)
    crawl(client, media)
    response = client.get(f"{base(media)}/s2.ts")
    assert response.status_code == 200 and response.content == SEGMENT_BYTES + b"1.ts"
    assert response.headers["content-type"] == "video/mp2t"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["access-control-allow-origin"] == "*"
    assert response.headers["x-content-type-options"] == "nosniff"
    segment = upstream.requests[-1]
    assert segment.url.path == f"/videos/{MOVIE_ID}/hls1/main/1.ts"
    assert f'Token="{TOKEN}"' in segment.headers["authorization"]
    assert not secret_params(upstream.requests)
    options = client.options(f"{base(media)}/s1.ts")
    assert options.status_code == 204
    assert options.headers["access-control-allow-private-network"] == "true"


def test_hls_upstream_waits_for_conversion_but_direct_streams_keep_their_timeout():
    upstream = Recorder(JellyfinFixture())
    relay = relay_for(upstream)
    media, _revoke, _ended = issue_hls(relay)
    client = TestClient(relay.app)
    crawl(client, media)
    assert client.get(f"{base(media)}/s1.ts").status_code == 200
    assert len(upstream.requests) == 3
    for request in upstream.requests:
        timeout = request.extensions["timeout"]
        assert (timeout["read"], timeout["connect"]) == (60, 4), request.url.path
    direct = Recorder(JellyfinFixture())
    relay = relay_for(direct)
    media, _revoke = asyncio.run(relay.issue(direct_source(), False, lambda: True))
    assert TestClient(relay.app).get(urlsplit(media.url).path).status_code == 200
    assert {(request.extensions["timeout"]["read"], request.extensions["timeout"]["connect"])
            for request in direct.requests} == {(12, 4)}


def test_hls_rejects_unknown_names_and_foreign_hosts():
    main = (
        "#EXTM3U\n#EXTINF:6.0,\nhls1/main/0.ts\n"
        "#EXTINF:6.0,\nhttp://203.0.113.7/videos/0.ts\n"
        "#EXTINF:6.0,\nhttps://192.168.1.10:8096/videos/1.ts\n"
        "#EXTINF:6.0,\nhttp://192.168.1.10:9999/videos/2.ts\n"
        '#EXT-X-SESSION-DATA:DATA-ID="x",VALUE="http://203.0.113.7/info"\n'
        f'#EXT-X-SESSION-DATA:DATA-ID="y",VALUE="apikey={TOKEN}"\n'
    )

    def handler(request):
        assert request.url.host == "192.168.1.10" and request.url.port == 8096
        if request.url.path.endswith(".m3u8"):
            return httpx.Response(200, text=main)
        return streamed(200, b"segment", {})

    upstream = Recorder(handler)
    relay = relay_for(upstream)
    media, _revoke, _ended = issue_hls(relay)
    client = TestClient(relay.app)
    text = crawl(client, media)["main.m3u8"].text
    assert "203.0.113.7" not in text and "SESSION-DATA" not in text
    assert served_uris(text) == ["s0.ts", "s1.ts", "s2.ts", "s3.ts"]
    assert client.get(f"{base(media)}/s0.ts").status_code == 200
    for name in ("s1.ts", "s2.ts", "s3.ts"):
        assert client.get(f"{base(media)}/{name}").status_code == 502
    assert len(upstream.requests) == 2
    for name in ("s99999.ts", "s4.ts", "p0.m3u8", "s0.mp4", "s0.mkv", "x.m3u8", "master.m3u8", "s00.ts"):
        assert client.get(f"{base(media)}/{name}").status_code == 404, name
    assert client.get(f"{base(media)}/main.m3u8?x=1").status_code == 404
    assert client.get(f"/relay-hls/{'A' * 43}/main.m3u8").status_code == 404
    assert client.get(f"/plex-media/{base(media).rsplit('/', 1)[1]}").status_code == 404
    assert len(upstream.requests) == 2


def test_hls_hides_a_server_hostname_without_dropping_tags_that_contain_it():
    main = (
        "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\n"
        '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="Main",URI="audio.m3u8"\n'
        '#EXT-X-SESSION-DATA:DATA-ID="x",VALUE="media"\n'
        '#EXT-X-SESSION-DATA:DATA-ID="y",VALUE="media.lan"\n'
        "#EXTINF:6.0,\nhls1/main/0.ts\n"
    )

    def handler(request):
        assert request.url.host == "media"
        return httpx.Response(200, text=main)

    relay = relay_for(handler)
    relay.jellyfin_resolve = lambda host, port, **_: [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                                                       ("192.168.1.10", port))]
    source = hls_source(MASTER.replace("192.168.1.10", "media"))
    media, _revoke, _ended = issue_hls(relay, source=source)
    text = TestClient(relay.app).get(f"{base(media)}/main.m3u8").text
    assert text == ("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\n"
                    '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="Main",URI="p0.m3u8"\n'
                    "#EXTINF:6.0,\ns1.ts\n")


def test_hls_http_hostname_that_resolves_public_is_never_fetched():
    upstream = Recorder(JellyfinFixture())
    relay = relay_for(upstream)
    relay.jellyfin_resolve = lambda host, port, **_: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port))]
    media, _revoke, _ended = issue_hls(relay, source=hls_source(MASTER.replace("192.168.1.10", "jellyfin.example")))
    assert TestClient(relay.app).get(f"{base(media)}/main.m3u8").status_code == 502
    assert upstream.requests == []


def test_hls_lease_activates_and_shares_the_lease_limit(monkeypatch):
    relay = relay_for(JellyfinFixture())
    media, _revoke, _ended = issue_hls(relay)
    lease = relay.leases[base(media).rsplit("/", 1)[1]]
    assert isinstance(lease, HlsProxyLease) and not lease.active
    TestClient(relay.app).get(f"{base(media)}/main.m3u8")
    assert lease.active
    monkeypatch.setattr("family_cinema.plex_relay.MAX_LEASES", 2)
    asyncio.run(relay.issue_playlists("#EXTM3U\n", "#EXTM3U\n", False, lambda: True))
    with pytest.raises(PlexRelayError, match="^Too many Cast streams are active\\.$"):
        issue_hls(relay)
    with pytest.raises(PlexRelayError, match="^Configure the Cast media relay"):
        issue_hls(PlexRelay(None))


def test_hls_revoke_and_expiry_call_on_end_once(monkeypatch, caplog):
    now = [1000.0]
    monkeypatch.setattr("family_cinema.plex_relay.monotonic", lambda: now[0])
    relay = relay_for(JellyfinFixture())

    _media, revoke, ended = issue_hls(relay)
    revoke()
    revoke()
    assert ended == [1] and not relay.leases

    # Expiry, removed by the monitor, then revoked by the cast.
    _media, revoke, ended = issue_hls(relay)
    now[0] += START_LEASE + 1
    asyncio.run(relay.revoke_invalid())
    assert ended == [1] and not relay.leases
    revoke()
    asyncio.run(relay.revoke_invalid())
    assert ended == [1]

    # Expiry, pruned when another lease is issued.
    _media, revoke, ended = issue_hls(relay)
    now[0] += START_LEASE + 1
    _other, other_revoke, other_ended = issue_hls(relay)
    assert ended == [1] and len(relay.leases) == 1
    revoke()
    assert ended == [1]
    other_revoke()
    assert other_ended == [1]

    # The cast stopped being valid.
    allowed = [True]
    _media, revoke, ended = issue_hls(relay, valid=lambda: allowed[0])
    allowed[0] = False
    asyncio.run(relay.revoke_invalid())
    revoke()
    assert ended == [1] and not relay.leases

    # Every lease at once, then the relay closing.
    _media, revoke, ended = issue_hls(relay)
    _media, _other_revoke, closed = issue_hls(relay)
    relay.revoke_all()
    revoke()
    assert ended == [1] and closed == [1]
    _media, revoke, ended = issue_hls(relay)
    asyncio.run(relay.close())
    revoke()
    assert ended == [1] and not relay.leases

    # A failing on_end still revokes, and logs nothing secret.
    def fail():
        raise RuntimeError(f"stop failed for {MASTER}?ApiKey={TOKEN}")

    relay = relay_for(JellyfinFixture())
    media, revoke, _ended = issue_hls(relay, on_end=fail)
    with caplog.at_level(logging.DEBUG):
        revoke()
        revoke()
    assert not relay.leases
    assert TestClient(relay.app).get(f"{base(media)}/main.m3u8").status_code == 404
    assert TOKEN not in caplog.text and "192.168.1.10" not in caplog.text
    assert len([record for record in caplog.records if record.name == "family_cinema.plex_relay"]) == 1


def test_jellyfin_direct_stream_uses_no_plex_params():
    upstream = Recorder(JellyfinFixture())
    relay = relay_for(upstream)
    media, revoke = asyncio.run(relay.issue(direct_source(), False, lambda: True))
    assert isinstance(media, PlexRelayMedia) and media.media_type == "video/mp4"
    media.validate()
    client = TestClient(relay.app)
    path = urlsplit(media.url).path
    assert client.head(path).headers["content-length"] == str(len(STREAM_BYTES))
    response = client.get(path, headers={"Range": "bytes=3-6"})
    assert response.status_code == 206 and response.content == STREAM_BYTES[3:7]
    assert [request.headers["range"] for request in upstream.requests] == ["bytes=0-0", "bytes=3-6"]
    for request in upstream.requests:
        assert request.url.path == f"/Videos/{MOVIE_ID}/stream"
        assert dict(request.url.params) == {"static": "true", "mediaSourceId": MOVIE_ID}
        assert f'Token="{TOKEN}"' in request.headers["authorization"]
    revoke()
    assert client.get(path).status_code == 404


def test_jellyfin_direct_stream_messages_and_address_checks():
    def not_seekable(request):
        return streamed(200, STREAM_BYTES, {})

    relay = relay_for(not_seekable)
    with pytest.raises(PlexRelayError, match="^Jellyfin could not start it\\.$"):
        asyncio.run(relay.issue(direct_source(), False, lambda: True, unsupported_message="Jellyfin could not start it."))

    def unreachable(request):
        raise httpx.ConnectError("synthetic failure", request=request)

    with pytest.raises(PlexRelayError, match="^Could not reach Jellyfin to prepare playback\\.$"):
        asyncio.run(relay_for(unreachable).issue(direct_source(), False, lambda: True))

    upstream = Recorder(JellyfinFixture())
    relay = relay_for(upstream)
    public = [False]

    def resolve(host, port, **_):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8" if public[0] else "192.168.1.10", port))]

    relay.jellyfin_resolve = resolve
    named = direct_source(DIRECT.replace("192.168.1.10", "jellyfin.example"))
    media, _revoke = asyncio.run(relay.issue(named, False, lambda: True))
    assert len(upstream.requests) == 1
    public[0] = True
    assert TestClient(relay.app).get(urlsplit(media.url).path).status_code == 502
    with pytest.raises(PlexRelayError, match="https"):
        asyncio.run(relay.issue(named, False, lambda: True))
    assert len(upstream.requests) == 1


def test_relay_hls_media_validation():
    good = f"{RELAY}/relay-hls/{'a' * 43}/main.m3u8"
    RelayHlsMedia(good).validate()
    assert RelayHlsMedia(good).media_type == HLS
    assert RelayHlsMedia(good).cast_content_type == HLS
    assert RelayHlsMedia(good, True).cast_content_type == "video"
    assert "relay-hls" not in repr(RelayHlsMedia(good))
    for bad in (good + "?x=1", good + "#f", good.replace("main", "p0"),
                f"https://192.168.1.20:8100/relay-hls/{'a' * 43}/main.m3u8",
                f"http://8.8.8.8:8100/relay-hls/{'a' * 43}/main.m3u8",
                f"http://u@192.168.1.20:8100/relay-hls/{'a' * 43}/main.m3u8",
                f"{RELAY}/cast-hls/{'a' * 43}/main.m3u8",
                f"{RELAY}/relay-hls/short/main.m3u8"):
        with pytest.raises(ValueError):
            RelayHlsMedia(bad).validate()
