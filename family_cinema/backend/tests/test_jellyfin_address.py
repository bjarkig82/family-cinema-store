import socket

import pytest

from family_cinema.providers.jellyfin import (
    JellyfinAddressError,
    is_encrypted,
    normalize_browser_url,
    normalize_server_url,
    require_allowed,
)


def addresses(*ips):
    def resolve(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0)) for ip in ips]

    return resolve


def test_normalize_server_url_accepts_lan_and_https():
    assert normalize_server_url("http://192.168.1.10:8096/") == "http://192.168.1.10:8096"
    assert normalize_server_url("https://media.example.com/jellyfin") == "https://media.example.com/jellyfin"


@pytest.mark.parametrize("raw", [
    "ftp://x",
    "http://user:pw@10.0.0.2",
    "http://10.0.0.2/?a=1",
    "http://10.0.0.2/#x",
    "192.168.1.10:8096",
    "",
    "http://192.168.1.10:8096\t",
    "http://192.168.1.10:8096\n",
    " http://192.168.1.10:8096",
    "http://192.168.1.10 :8096",
])
def test_normalize_server_url_rejects_unusable_addresses(raw):
    with pytest.raises(JellyfinAddressError):
        normalize_server_url(raw)


def test_normalize_server_url_limits_length():
    with pytest.raises(JellyfinAddressError):
        normalize_server_url("https://media.example.com/" + "a" * 2048)


def test_normalize_browser_url_allows_any_host_but_same_shape():
    assert normalize_browser_url("http://jellyfin.example.com/") == "http://jellyfin.example.com"
    assert normalize_browser_url("https://203.0.113.7:8920/web") == "https://203.0.113.7:8920/web"
    with pytest.raises(JellyfinAddressError):
        normalize_browser_url("http://user:pw@example.com")


def test_http_allowed_only_for_local_addresses():
    for url in ("http://10.1.2.3", "http://172.30.32.1", "http://127.0.0.1", "http://[fe80::1]"):
        require_allowed(url)
    require_allowed("http://[::ffff:192.168.1.10]")
    with pytest.raises(JellyfinAddressError, match="Use a secure https address"):
        require_allowed("http://203.0.113.7")


@pytest.mark.parametrize("url", ["http://100.64.0.1", "http://[2001:db8::1]", "http://[::ffff:203.0.113.7]"])
def test_http_refused_for_non_local_literals(url):
    with pytest.raises(JellyfinAddressError, match="Use a secure https address"):
        require_allowed(url)


def test_require_allowed_needs_http_or_https():
    with pytest.raises(JellyfinAddressError):
        require_allowed("ftp://192.168.1.10")


def test_http_hostname_must_resolve_only_to_local_addresses():
    require_allowed("http://jellyfin.home", resolve=addresses("192.168.1.10"))
    with pytest.raises(JellyfinAddressError, match="Use a secure https address"):
        require_allowed("http://jellyfin.home", resolve=addresses("192.168.1.10", "203.0.113.7"))

    def missing(*args, **kwargs):
        raise socket.gaierror("no such host")

    with pytest.raises(JellyfinAddressError, match="couldn't find that Jellyfin server"):
        require_allowed("http://jellyfin.home", resolve=missing)


def test_https_is_never_resolved():
    def fail(*args, **kwargs):
        pytest.fail("https addresses must not be resolved")

    require_allowed("https://media.example.com", resolve=fail)


def test_is_encrypted():
    assert is_encrypted("https://media.example.com")
    assert not is_encrypted("http://192.168.1.10:8096")


def test_address_message_does_not_ask_for_a_port_and_shows_in_the_browser():
    with pytest.raises(JellyfinAddressError) as refused:
        normalize_server_url("ftp://x")
    message = str(refused.value)
    assert message == ("Enter the full Jellyfin address, with http or https at the start, "
                       "such as the address you open Jellyfin at in a browser.")
    # The frontend hides messages that contain a URL scheme.
    assert "http:" not in message and "https:" not in message
