from datetime import UTC, datetime
import logging

import httpx
from ingress_identity import VIEWER_ID, identity_headers, ingress_client

from family_cinema.main import create_app
from family_cinema.models import Attribution, CatalogueDetailRecord, ExternalIds, TitleDetail, TitleRef
from family_cinema.plex_account import PlexAccount


SETTINGS = "/api/settings/plex"
MOVIE = "/api/plex/title/movie/42"
SERIES = "/api/plex/title/tv/9"
ORIGIN = "https://192-0-2-1.fixture.plex.direct:32400"
ACCOUNT_TOKEN = "synthetic-account-secret"
SERVER_TOKEN = "synthetic-server-secret"
HEADERS = {"X-Family-Cinema-Plex": "1"}
VIEWER = identity_headers(VIEWER_ID, admin=False)


def container(**fields):
    return httpx.Response(200, json={"MediaContainer": fields})


def match(key):
    return {
        "server": "Friend’s Plex",
        "url": f"https://app.plex.tv/desktop/#!/server/friend/details?key=%2Flibrary%2Fmetadata%2F{key}",
    }


class PlexFixture:
    def __init__(self):
        self.approved = False
        self.revoked = False
        self.changed_at = None
        self.calls = []

    def __call__(self, request):
        host, path = request.url.host, request.url.path
        self.calls.append((host, path, dict(request.url.params)))
        if host == "plex.tv":
            assert request.headers.get("x-plex-token") is None
            if path == "/api/v2/pins":
                assert request.method == "POST"
                assert request.url.params["strong"] == "true"
                return httpx.Response(201, json={"id": 123, "code": "sign-in-code", "expiresIn": 900})
            assert path == "/api/v2/pins/123"
            return httpx.Response(200, json={
                "id": 123, "code": "sign-in-code", "authToken": ACCOUNT_TOKEN if self.approved else None,
            })
        if host == "clients.plex.tv":
            assert request.headers["x-plex-token"] == ACCOUNT_TOKEN
            if self.revoked:
                return httpx.Response(401)
            return httpx.Response(200, json=[
                {"provides": "server", "name": "Offline", "clientIdentifier": "offline",
                 "accessToken": "offline-server-key", "connections": [{"uri": "https://invalid.example"}]},
                {"provides": "server", "name": "Friend’s Plex", "clientIdentifier": "friend",
                 "accessToken": SERVER_TOKEN, "connections": [
                     {"uri": "http://192.0.2.1:32400", "local": True},
                     {"uri": "https://relay.plex.tv", "relay": True},
                     {"uri": ORIGIN},
                 ]},
            ])
        assert host == "192-0-2-1.fixture.plex.direct"
        assert request.headers["x-plex-token"] == SERVER_TOKEN
        if path == "/library/sections":
            sections = [{"key": "1", "type": "movie"}, {"key": "2", "type": "show"}, {"key": "3", "type": "movie"}]
            if self.changed_at is not None:
                sections = [{**section, "contentChangedAt": self.changed_at} for section in sections]
            return container(Directory=sections)
        if path == "/library/sections/1/all":
            if "title" in request.url.params:
                assert request.url.params["title"] == "Test Movie"
            assert request.url.params["includeGuids"] == "1"
            return container(Metadata=[
                {"type": "movie", "ratingKey": "1", "title": "Test Movie",
                 "Guid": [{"id": "tmdb://999"}, {"id": "imdb://tt0000042"}]},
            ])
        if path == "/library/sections/3/all":
            return container(Metadata=[
                {"type": "movie", "ratingKey": "71", "Guid": [{"id": "tmdb://42"}]},
            ])
        if path == "/library/sections/2/all":
            return container(Metadata=[
                {"type": "show", "ratingKey": "72", "guid": "com.plexapp.agents.thetvdb://1234?lang=en"},
            ])
        if path == "/library/metadata/72/allLeaves":
            return container(Metadata=[
                {"type": "episode", "ratingKey": "83", "parentIndex": 2, "index": 3, "grandparentRatingKey": "72"},
                {"type": "episode", "ratingKey": "84", "parentIndex": 1, "index": 4, "grandparentRatingKey": "72"},
            ])
        raise AssertionError(path)


def app_client(settings, fake):
    app = create_app(settings.model_copy(update={"ingress_only": True}), plex_transport=httpx.MockTransport(fake))
    return ingress_client(app, headers=HEADERS)


def store_titles(app):
    with app.state.session_factory.begin() as session:
        source = "https://www.themoviedb.org/"
        titles = [
            TitleDetail(ref=TitleRef(kind="movie", tmdb_id=42), title="Test Movie", source_url=source, certifications={},
                        external_ids=ExternalIds(imdb_id="tt0000042"),
                        attribution=Attribution(provider="tmdb", source_url=source, notice="TMDB")),
            TitleDetail(ref=TitleRef(kind="tv", tmdb_id=9), title="Test Series", source_url=source, certifications={},
                        external_ids=ExternalIds(tvdb_id=1234),
                        attribution=Attribution(provider="tmdb", source_url=source, notice="TMDB")),
        ]
        session.add_all([
            CatalogueDetailRecord(provider="tmdb", kind=title.ref.kind, tmdb_id=title.ref.tmdb_id,
                                  payload=title.model_dump_json(), fetched_at=datetime.now(UTC).replace(tzinfo=None))
            for title in titles
        ])


def connect(client, fake):
    begin = client.post(SETTINGS)
    assert begin.is_success
    assert begin.json()["authorization_url"].startswith("https://app.plex.tv/auth#?")
    assert client.put(SETTINGS).json() == begin.json()
    fake.approved = True
    assert client.put(SETTINGS).json() == {
        "status": "connected", "can_manage": True, "authorization_url": None,
    }


def test_plex_linking_and_household_exact_matches_persist(settings, caplog):
    caplog.set_level(logging.DEBUG)
    fake = PlexFixture()
    with app_client(settings, fake) as client:
        store_titles(client.app)
        assert client.get(MOVIE, headers=VIEWER).json()["status"] == "disconnected"
        assert client.post(SETTINGS, headers=VIEWER).status_code == 403
        assert client.post(SETTINGS, headers={"X-Family-Cinema-Plex": ""}).status_code == 403
        assert client.post(SETTINGS, json={"token": "unexpected"}).status_code == 422
        connect(client, fake)
        assert client.get(SETTINGS, headers=VIEWER).json() == {
            "status": "disconnected", "can_manage": False, "authorization_url": None,
        }
        with client.app.state.session_factory() as session:
            assert ACCOUNT_TOKEN.encode() not in session.get(PlexAccount, 1).token_ciphertext
        archive = client.post("/api/state-transfer/export", headers={"X-Family-Cinema-Transfer": "1"})
        assert archive.is_success
        assert ACCOUNT_TOKEN not in archive.text and "plex_account" not in archive.text

    with app_client(settings, fake) as client:
        assert client.get(SETTINGS).json()["status"] == "connected"
        for path, key in [(MOVIE, 71), (SERIES, 72), (SERIES + "/2/3", 83)]:
            response = client.get(path, headers=VIEWER)
            assert response.headers["cache-control"] == "no-store"
            assert response.json() == {"status": "found", "matches": [match(key)]}
        assert client.get(SERIES + "/2/4", headers=VIEWER).json()["matches"] == []
        assert client.delete(SETTINGS, headers=VIEWER).status_code == 403
        assert client.delete(SETTINGS).json()["status"] == "disconnected"
        assert client.get(MOVIE, headers=VIEWER).json() == {"status": "disconnected", "matches": []}
    assert ACCOUNT_TOKEN not in caplog.text and SERVER_TOKEN not in caplog.text
    hosts = {host for host, _, _ in fake.calls}
    assert hosts == {"plex.tv", "clients.plex.tv", "192-0-2-1.fixture.plex.direct"}


def test_revoked_connection_requires_reauthorization(settings):
    fake = PlexFixture()
    with app_client(settings, fake) as client:
        store_titles(client.app)
        connect(client, fake)
        fake.revoked = True
        assert client.get(MOVIE, headers=VIEWER).json()["matches"] == []
        assert client.get(SETTINGS).json()["status"] == "reauthorization_required"
        with client.app.state.session_factory() as session:
            assert session.get(PlexAccount, 1).token_ciphertext is None
