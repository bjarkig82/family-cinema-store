import httpx
import pytest
from ingress_identity import ADMIN_ID, VIEWER_ID, identity_headers, ingress_client
from sqlalchemy import select

from family_cinema.jellyfin_account import JellyfinAccount
from family_cinema.main import create_app
from jellyfin_fixture import ORIGIN, PASSWORD, SERVER_ID, TOKEN, USERNAME, JellyfinFixture

SETTINGS = "/api/settings/jellyfin"
HEADERS = {"X-Family-Cinema-Jellyfin": "1"}
VIEWER = identity_headers(VIEWER_ID, admin=False)
OTHER_ADMIN = identity_headers("c" * 32)
SIGN_IN = {"server_url": ORIGIN, "username": USERNAME, "password": PASSWORD}


def app_client(settings, fake):
    app = create_app(settings.model_copy(update={"ingress_only": True}), jellyfin_transport=httpx.MockTransport(fake))
    return ingress_client(app, headers=HEADERS)


def signed_in(client, **body):
    response = client.post(SETTINGS + "/sign-in", json={**SIGN_IN, **body})
    assert response.is_success, response.text
    return response.json()


def row(client):
    with client.app.state.session_factory() as session:
        return session.scalars(select(JellyfinAccount)).one()


def test_password_sign_in_stores_encrypted_token_only(settings):
    fake = JellyfinFixture()
    with app_client(settings, fake) as client:
        view = signed_in(client, browser_url="https://watch.example.com")
        assert view["status"] == "connected"
        assert view["server_name"] == "Fixture Jellyfin"
        assert view["user_name"] == USERNAME
        assert view["encrypted"] is False
        assert view["browser_url"] == "https://watch.example.com"
        assert client.get(SETTINGS).json() == view
        assert row(client).token_ciphertext is not None
        assert PASSWORD not in client.post(SETTINGS + "/sign-in", json={**SIGN_IN, "extra": 1}).text
    stored = b"".join(file.read_bytes() for file in settings.data_dir.glob("family_cinema.sqlite3*"))
    assert TOKEN.encode() not in stored and PASSWORD.encode() not in stored
    assert (settings.data_dir / "jellyfin.key").is_file()


def test_invalid_sign_in_body_never_echoes_the_password(settings):
    with app_client(settings, JellyfinFixture()) as client:
        response = client.post(SETTINGS + "/sign-in", json={**SIGN_IN, "password": PASSWORD * 100, "extra": True})
        assert response.status_code == 422
        assert PASSWORD not in response.text
        assert client.post(SETTINGS + "/sign-in", json={**SIGN_IN, "password": "wrong"}).status_code == 422


def test_quick_connect_sign_in(settings):
    fake = JellyfinFixture()
    with app_client(settings, fake) as client:
        started = client.post(SETTINGS + "/quick-connect", json={"server_url": ORIGIN})
        assert started.json()["quick_connect_code"] == "123456"
        assert client.get(SETTINGS, headers=OTHER_ADMIN).json()["quick_connect_code"] is None
        assert client.post(SETTINGS + "/quick-connect", json={"server_url": ORIGIN},
                           headers=OTHER_ADMIN).status_code == 409
        waiting = client.put(SETTINGS + "/quick-connect").json()
        assert waiting["status"] == "disconnected" and waiting["quick_connect_code"] == "123456"
        fake.approved = True
        done = client.put(SETTINGS + "/quick-connect").json()
        assert done["status"] == "connected" and done["quick_connect_code"] is None
        assert done["user_name"] == USERNAME


def test_quick_connect_can_be_cancelled_or_disabled(settings):
    fake = JellyfinFixture()
    with app_client(settings, fake) as client:
        client.post(SETTINGS + "/quick-connect", json={"server_url": ORIGIN})
        assert client.delete(SETTINGS + "/quick-connect").json()["quick_connect_code"] is None
        fake.approved = True
        assert client.put(SETTINGS + "/quick-connect").json()["status"] == "disconnected"
        fake.quick_connect_enabled = False
        disabled = client.post(SETTINGS + "/quick-connect", json={"server_url": ORIGIN})
        assert disabled.status_code == 409
        assert "Quick Connect" in disabled.json()["detail"]


def test_viewer_cannot_manage_or_see_details(settings):
    with app_client(settings, JellyfinFixture()) as client:
        signed_in(client)
        seen = client.get(SETTINGS, headers=VIEWER).json()
        assert seen["status"] == "connected" and seen["can_manage"] is False
        assert seen["server_name"] is None and seen["user_name"] is None and seen["server_url"] is None
        assert client.post(SETTINGS + "/sign-in", json=SIGN_IN, headers=VIEWER).status_code == 403
        assert client.post(SETTINGS + "/sign-in", json=SIGN_IN, headers={"X-Family-Cinema-Jellyfin": ""}).status_code == 403
        for method, path in (("POST", "/check"), ("PUT", "/browser-url"), ("DELETE", ""), ("POST", "/quick-connect")):
            assert client.request(method, SETTINGS + path, headers={"X-Family-Cinema-Jellyfin": ""}).status_code == 403
            assert client.request(method, SETTINGS + path, headers=VIEWER).status_code == 403


def test_public_http_address_is_refused(settings):
    fake = JellyfinFixture()
    with app_client(settings, fake) as client:
        refused = client.post(SETTINGS + "/sign-in", json={**SIGN_IN, "server_url": "http://203.0.113.7:8096"})
        assert refused.status_code == 422
        assert "secure https address" in refused.json()["detail"]
        assert fake.calls == []


def test_admin_and_transcoding_flags_shown(settings):
    fake = JellyfinFixture()
    fake.administrator, fake.transcoding_allowed = True, False
    with app_client(settings, fake) as client:
        view = signed_in(client)
        assert view["administrator"] is True and view["transcoding_allowed"] is False


def test_outdated_server_is_refused(settings):
    fake = JellyfinFixture()
    fake.version = "10.8.0"
    with app_client(settings, fake) as client:
        response = client.post(SETTINGS + "/sign-in", json=SIGN_IN)
        assert response.status_code == 409 and "Update Jellyfin" in response.json()["detail"]


def test_unreachable_server_is_a_503(settings):
    fake = JellyfinFixture()
    fake.timeout = True
    with app_client(settings, fake) as client:
        response = client.post(SETTINGS + "/sign-in", json=SIGN_IN)
        assert response.status_code == 503 and "couldn't reach Jellyfin" in response.json()["detail"]


@pytest.mark.parametrize("change, result, status", [
    (lambda fake: None, "ok", "connected"),
    (lambda fake: setattr(fake, "revoked", True), "rejected", "reauthorization_required"),
    (lambda fake: setattr(fake, "timeout", True), "timeout", "connected"),
    (lambda fake: setattr(fake, "version", "10.8.0"), "outdated", "connected"),
])
def test_check_connection_results(settings, change, result, status):
    fake = JellyfinFixture()
    with app_client(settings, fake) as client:
        signed_in(client)
        fake.administrator, fake.transcoding_allowed = True, False
        change(fake)
        checked = client.post(SETTINGS + "/check").json()
        assert checked["result"] == result
        assert checked["view"]["status"] == status
        if result == "ok":
            assert checked["view"]["administrator"] is True and checked["view"]["transcoding_allowed"] is False
        if result == "rejected":
            assert row(client).token_ciphertext is None


def test_check_before_sign_in_is_a_conflict(settings):
    with app_client(settings, JellyfinFixture()) as client:
        assert client.post(SETTINGS + "/check").status_code == 409


def test_check_refuses_a_hostname_that_turned_public(settings):
    fake = JellyfinFixture()
    answers = {"addresses": ["192.168.1.10"]}

    def resolve(host, port, **_):
        return [(2, 1, 6, "", (address, port)) for address in answers["addresses"]]

    app = create_app(settings.model_copy(update={"ingress_only": True}),
                     jellyfin_transport=httpx.MockTransport(fake), jellyfin_resolve=resolve)
    with ingress_client(app, headers=HEADERS) as client:
        signed_in(client, server_url="http://jellyfin.example:8096")
        sent = len(fake.calls)
        answers["addresses"] = ["203.0.113.7"]
        assert client.post(SETTINGS + "/check").json()["result"] == "address_refused"
        assert len(fake.calls) == sent


def test_different_server_id_requires_sign_in(settings):
    fake = JellyfinFixture()
    with app_client(settings, fake) as client:
        signed_in(client)
        fake.server_id = "fixtureserver0000000000000000002"
        checked = client.post(SETTINGS + "/check").json()
        assert checked["result"] == "different_server"
        assert checked["view"]["status"] == "reauthorization_required"
        current = row(client)
        assert current.token_ciphertext is None and current.server_id == SERVER_ID
        # Signing in again replaces the connection with the new server.
        assert signed_in(client)["status"] == "connected"
        assert row(client).server_id == "fixtureserver0000000000000000002"


def test_browser_url_saved_and_validated(settings):
    with app_client(settings, JellyfinFixture()) as client:
        signed_in(client)
        saved = client.put(SETTINGS + "/browser-url", json={"browser_url": " https://watch.example.com/ "})
        assert saved.json()["browser_url"] == "https://watch.example.com"
        assert client.put(SETTINGS + "/browser-url", json={"browser_url": "javascript:alert(1)"}).status_code == 422
        assert client.get(SETTINGS).json()["browser_url"] == "https://watch.example.com"
        assert client.put(SETTINGS + "/browser-url", json={"browser_url": None}).json()["browser_url"] is None


def test_disconnect_signs_out_and_clears(settings):
    fake = JellyfinFixture()
    with app_client(settings, fake) as client:
        signed_in(client)
        view = client.delete(SETTINGS).json()
        assert ("POST", "/Sessions/Logout", {}) in fake.calls
        assert view["status"] == "disconnected" and view["user_name"] is None and view["server_url"] is None
        current = row(client)
        assert current.token_ciphertext is None and current.user_id is None and current.user_name is None
        assert current.reauthorization_required is False
        assert signed_in(client)["status"] == "connected"
