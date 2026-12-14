import json
import logging

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from family_cinema.flixtor_account import FlixtorAccount, FlixtorUpdate, save_flixtor_settings
from family_cinema.main import create_app
from family_cinema.models import TitleRef
from family_cinema.providers.flixtor import FlixtorCredentials, FlixtorLookup, FlixtorService

EMAIL = "viewer@example.com"
PASSWORD = "synthetic private Flixtor value"
URL = "https://flixtor.vip/watch/movie/123/test-movie"
HOME = '<html><head><meta name="csrf-token" content="csrf-fixture" /></head></html>'


def results(*hrefs: str) -> str:
    return "".join(f'<div class="cflip" data-href="{href}"></div>' for href in hrefs)


class Feed:
    def __init__(self):
        self.calls = []
        self.home_status = 200
        self.home_html = HOME
        self.login_status = 200
        self.search_status = 200
        self.search_html = results("/watch/movie/123/test-movie")
        self.expire_once = False
        self.logins = 0
        self.searches = 0

    def __call__(self, request):
        self.calls.append((request.method, request.url.path))
        if request.url.path == "/":
            assert request.method == "GET"
            return httpx.Response(self.home_status, text=self.home_html)
        if request.url.path == "/ajax/viplogin":
            self.logins += 1
            assert request.method == "POST"
            assert json.loads(request.content) == {"uname": EMAIL, "passw": PASSWORD}
            assert request.headers["x-csrf-token"] == "csrf-fixture"
            if self.login_status != 200:
                return httpx.Response(self.login_status)
            return httpx.Response(200, headers={
                "Set-Cookie": "vipLogin=fixture; Path=/; Secure; HttpOnly; SameSite=Lax",
            })
        if request.url.path.startswith("/search/"):
            self.searches += 1
            if self.expire_once:
                self.expire_once = False
                return httpx.Response(302, headers={"Location": "/"})
            return httpx.Response(self.search_status, text=self.search_html)
        raise AssertionError(request.url.path)


def credentials() -> FlixtorCredentials:
    return FlixtorCredentials.from_pair(EMAIL, SecretStr(PASSWORD))


def service(feed: Feed) -> FlixtorService:
    return FlixtorService("https://flixtor.vip", transport=httpx.MockTransport(feed))


def lookup(service_: FlixtorService, kind: str = "movie", imdb_id: str | None = "tt1160419") -> FlixtorLookup:
    return service_.lookup(TitleRef(kind=kind, tmdb_id=42), imdb_id, credentials())


def test_finds_the_exact_page_and_reuses_the_signed_in_session_and_cache():
    feed = Feed()
    subject = service(feed)
    try:
        assert lookup(subject) == FlixtorLookup(status="found", url=URL)
        assert feed.logins == 1 and feed.searches == 1
        assert lookup(subject) == FlixtorLookup(status="found", url=URL)
        assert feed.logins == 1 and feed.searches == 1
        feed.search_html = results("/watch/tv/9/fixture-series")
        assert lookup(subject, "tv", "tt0108778").url == "https://flixtor.vip/watch/tv/9/fixture-series"
        assert feed.logins == 1 and feed.searches == 2
    finally:
        subject.close()


def test_renews_an_expired_flixtor_session_once():
    feed = Feed()
    feed.expire_once = True
    feed.search_html = results("/watch/movie/123/test-movie")
    subject = service(feed)
    try:
        assert lookup(subject) == FlixtorLookup(status="found", url=URL)
        assert feed.logins == 2 and feed.searches == 2
    finally:
        subject.close()


@pytest.mark.parametrize("html", [
    "",
    results("/watch/movie/1/one", "/watch/movie/2/two"),
    results("/watch/tv/9/fixture-series"),
    results("https://elsewhere.example/watch/movie/1/test"),
    results("//elsewhere.example/watch/movie/1/test"),
    results("/watch/movie/0/test"),
    results("/watch/movie/1/test?token=hidden"),
    results("/watch/movie/1/test#fragment"),
    results("/watch/movie/1/test.mp4"),
    results("/movies/1/test"),
])
def test_ignores_missing_ambiguous_or_invalid_results(html):
    feed = Feed()
    feed.search_html = html
    subject = service(feed)
    try:
        assert lookup(subject) == FlixtorLookup(status="not_found", url=None)
    finally:
        subject.close()


def test_missing_imdb_id_does_not_contact_flixtor():
    feed = Feed()
    subject = service(feed)
    try:
        assert lookup(subject, imdb_id=None) == FlixtorLookup(status="not_found", url=None)
        assert feed.calls == []
    finally:
        subject.close()


@pytest.mark.parametrize("change", ["login_status", "home_status", "home_html", "search_status"])
def test_provider_failures_are_reported_without_leaking_inputs(change):
    feed = Feed()
    if change == "login_status":
        feed.login_status = 401
    elif change == "search_status":
        feed.search_status = 401
    elif change == "home_status":
        feed.home_status = 503
    else:
        feed.home_html = "<html>no token</html>"
    subject = service(feed)
    try:
        assert lookup(subject) == FlixtorLookup(status="unavailable", url=None)
    finally:
        subject.close()


def test_credentials_are_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    feed = Feed()
    subject = service(feed)
    try:
        assert lookup(subject).status == "found"
    finally:
        subject.close()
    assert PASSWORD not in caplog.text


def tmdb_detail(request):
    assert request.url.path == "/3/movie/42"
    return httpx.Response(200, json={
        "id": 42, "title": "Test movie", "release_date": "2024-01-01",
        "external_ids": {"imdb_id": "tt1160419"},
    })


def local_settings(settings):
    return settings.model_copy(update={
        "flixtor_email": SecretStr(EMAIL),
        "flixtor_password": SecretStr(PASSWORD),
    })


def test_api_uses_the_cached_imdb_identifier_and_flixtor_account(settings):
    requests = []

    def tmdb(request):
        requests.append(request.url.path)
        return tmdb_detail(request)

    feed = Feed()
    app = create_app(local_settings(settings), tmdb_transport=httpx.MockTransport(tmdb),
                     flixtor_transport=httpx.MockTransport(feed))
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).status_code == 200
        response = client.get("/api/flixtor/title/movie/42")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"status": "found", "url": URL}
        assert requests == ["/3/movie/42"]
        assert client.get("/api/flixtor/title/movie/42").json() == {"status": "found", "url": URL}
        assert requests == ["/3/movie/42"]
        assert feed.logins == 1 and feed.searches == 1
        assert PASSWORD not in response.text


def test_api_records_a_successful_sign_in_for_the_saved_account(settings):
    requests = []

    def tmdb(request):
        requests.append(request.url.path)
        return tmdb_detail(request)

    feed = Feed()
    app = create_app(settings, tmdb_transport=httpx.MockTransport(tmdb),
                     flixtor_transport=httpx.MockTransport(feed))
    with TestClient(app) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).status_code == 200
        with app.state.session_factory.begin() as session:
            save_flixtor_settings(session, settings.data_dir, FlixtorUpdate(
                enabled=True, email=EMAIL, password=SecretStr(PASSWORD)), '"none"')
        assert client.get("/api/flixtor/title/movie/42").json() == {"status": "found", "url": URL}
        with app.state.session_factory() as session:
            assert session.get(FlixtorAccount, 1).last_successful_connection_at is not None
        assert requests == ["/3/movie/42"]
        assert feed.logins == 1 and feed.searches == 1


def test_api_is_quiet_without_credentials_or_with_a_disabled_saved_account(settings):
    feed = Feed()
    app = create_app(settings, flixtor_transport=httpx.MockTransport(feed))
    with TestClient(app) as client:
        assert client.get("/api/flixtor/title/movie/42").json() == {
            "status": "not_configured", "url": None,
        }
        assert feed.calls == []

    app = create_app(local_settings(settings), flixtor_transport=httpx.MockTransport(feed))
    with TestClient(app) as client:
        with app.state.session_factory.begin() as session:
            session.add(FlixtorAccount(id=1, enabled=False, email=EMAIL, password_ciphertext=b"synthetic"))
        assert client.get("/api/flixtor/title/movie/42").json() == {
            "status": "not_configured", "url": None,
        }
        assert feed.calls == []
