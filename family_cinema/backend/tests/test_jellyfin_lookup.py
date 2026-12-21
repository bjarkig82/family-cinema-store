from ingress_identity import VIEWER_ID, identity_headers
from sqlalchemy import select

from family_cinema.jellyfin_account import JellyfinAccount
from family_cinema.models import HouseholdProfile
from jellyfin_app import SETTINGS, app_client, connect, store_titles
from jellyfin_fixture import COPY_MOVIE_ID, EPISODE_ID, MOVIE_ID, NEXT_EPISODE_ID, ORIGIN, SERVER_ID, JellyfinFixture

MOVIE = "/api/jellyfin/title/movie/42"
SERIES = "/api/jellyfin/title/tv/9"
VIEWER = identity_headers(VIEWER_ID, admin=False)


def test_movie_lookup_returns_copies_with_browser_link(settings):
    with app_client(settings, JellyfinFixture()) as client:
        store_titles(client.app)
        assert client.get(MOVIE, headers=VIEWER).json() == {"status": "disconnected", "matches": []}
        connect(client, browser_url="https://watch.example.com")
        body = client.get(MOVIE, headers=VIEWER).json()
        assert body["status"] == "found"
        assert [match["item_id"] for match in body["matches"]] == sorted([MOVIE_ID, COPY_MOVIE_ID])
        assert {match["library"] for match in body["matches"]} == {"Fixture Movies", "Fixture Family Movies"}
        for match in body["matches"]:
            assert match["url"] == (f"https://watch.example.com/web/#/details?id={match['item_id']}"
                                    f"&serverId={SERVER_ID}")


def test_lookup_link_uses_server_address_without_browser_url(settings):
    with app_client(settings, JellyfinFixture()) as client:
        store_titles(client.app)
        connect(client)
        urls = [match["url"] for match in client.get(MOVIE).json()["matches"]]
        assert all(url.startswith(ORIGIN + "/web/#/details?id=") and "serverId=" in url for url in urls)


def test_episode_lookup(settings):
    with app_client(settings, JellyfinFixture()) as client:
        store_titles(client.app)
        connect(client)
        found = client.get(SERIES + "/1/2").json()
        assert found["status"] == "found"
        assert [match["item_id"] for match in found["matches"]] == [NEXT_EPISODE_ID]
        assert client.get(SERIES + "/1/9").json() == {"status": "not_found", "matches": []}
        assert [match["item_id"] for match in client.get(SERIES + "/1/1").json()["matches"]] == [EPISODE_ID]


def test_revoked_token_returns_disconnected_and_expires(settings):
    fake = JellyfinFixture()
    with app_client(settings, fake) as client:
        store_titles(client.app)
        connect(client)
        fake.revoked = True
        assert client.get(MOVIE).json() == {"status": "disconnected", "matches": []}
        assert client.get(SETTINGS).json()["status"] == "reauthorization_required"
        with client.app.state.session_factory() as session:
            assert session.scalars(select(JellyfinAccount)).one().token_ciphertext is None


def test_lookup_after_server_change_is_disconnected(settings):
    fake = JellyfinFixture()
    with app_client(settings, fake) as client:
        store_titles(client.app)
        connect(client)
        assert client.get(MOVIE).json()["status"] == "found"
        fake.server_id = "otherserver00000000000000000002"
        assert client.post(SETTINGS + "/check").json()["result"] == "different_server"
        assert client.get(MOVIE).json() == {"status": "disconnected", "matches": []}
        calls = len(fake.calls)
        assert client.get(SERIES + "/1/2").json() == {"status": "disconnected", "matches": []}
        assert len(fake.calls) == calls


def test_unreachable_server_is_unavailable(settings):
    fake = JellyfinFixture()
    with app_client(settings, fake) as client:
        store_titles(client.app)
        connect(client)
        fake.timeout = True
        assert client.get(MOVIE).json() == {"status": "unavailable", "matches": []}


def test_age_limit_applies_to_lookup(settings):
    fake = JellyfinFixture()
    with app_client(settings, fake) as client:
        store_titles(client.app)
        connect(client)
        with client.app.state.session_factory.begin() as session:
            session.add(HouseholdProfile(id=VIEWER_ID, name="Child", age_limit=1))
        calls = len(fake.calls)
        for path in (MOVIE, SERIES + "/1/2"):
            refused = client.get(path, headers=VIEWER)
            assert refused.status_code == 404, path
            assert refused.json()["detail"] == "Title unavailable for this account."
        assert len(fake.calls) == calls
        assert client.get(MOVIE).json()["status"] == "found"
