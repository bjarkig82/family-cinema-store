import pytest

from family_cinema.remote_media import HLS, RemoteMedia

URL = "https://media.xcdn.to/hls/master?vp=1&sig=private"


def media(url=URL, mime=HLS, hosts=("xcdn.to",)):
    return RemoteMedia(url, mime, hosts)


def test_accepts_only_https_media_on_the_resolver_allowlist():
    assert media().url == URL
    assert media("https://other.xcdn.to/video/movie.mp4?sig=x", "video/mp4").media_type == "video/mp4"
    assert media("https://media.xcdn.to/video/movie.webm", "video/webm").media_type == "video/webm"
    assert "private" not in repr(media())


@pytest.mark.parametrize("url", [
    "http://media.xcdn.to/hls/master?vp=1",
    "https://example.com/hls/master?vp=1",
    "https://xcdn.to.example/hls/master?vp=1",
    "https://user:pass@media.xcdn.to/hls/master?vp=1",
    "https://media.xcdn.to:8443/hls/master?vp=1",
    "https://media.xcdn.to/hls/master?vp=1#fragment",
    "https://media.xcdn.to/hls/master?vp=1\\@example.com",
    "https://media.xcdn.to/hls/master?vp=1 private",
])
def test_rejects_unsafe_remote_targets(url):
    with pytest.raises(ValueError, match="Unsupported remote media"):
        media(url)


@pytest.mark.parametrize(("url", "mime"), [
    ("https://media.xcdn.to/video/movie.mp4", "video/webm"),
    ("https://media.xcdn.to/video/movie.mkv", "video/mp4"),
])
def test_progressive_container_must_match(url, mime):
    with pytest.raises(ValueError):
        media(url, mime)


def test_host_allowlist_is_mandatory():
    for hosts in ((), ("",), (".xcdn.to",), ("xcdn.to", "extra") * 5):
        with pytest.raises(ValueError):
            media(hosts=hosts)
