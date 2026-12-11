import logging
import os
from pathlib import Path
import stat

from alembic import command
from alembic.config import Config
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from family_cinema.db import create_database, migrate
from family_cinema.main import create_app


PATH = "/api/settings/flixtor"
SUPERVISOR = ("172.30.32.2", 12345)
HEADERS_KEY = "X-Family-Cinema-Flixtor"
HEADERS = {HEADERS_KEY: "1"}
EMAIL = "viewer@example.com"
PASSWORD = "  synthetic private Flixtor value  "


def admin_client(settings):
    app = create_app(settings.model_copy(update={"ingress_only": True}))
    return TestClient(app, client=SUPERVISOR, headers=HEADERS)


def save(client, **changes):
    return client.put(PATH, json={"enabled": True, "email": EMAIL, "password": PASSWORD, **changes})


def ciphertext(client):
    with client.app.state.session_factory() as session:
        return session.execute(text("SELECT password_ciphertext FROM flixtor_account")).scalar_one()


def test_credentials_are_encrypted_persist_and_are_write_only(settings):
    from family_cinema.flixtor_account import load_flixtor_credentials

    with admin_client(settings) as client:
        assert client.get(PATH).json() == {"enabled": False, "email": None, "password_saved": False,
                                         "status": "disabled", "last_successful_connection_at": None,
                                         "can_manage": True}
        response = save(client)
        assert response.is_success
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"enabled": True, "email": EMAIL, "password_saved": True,
                                   "status": "unverified", "last_successful_connection_at": None,
                                   "can_manage": True}
        encrypted = ciphertext(client)
        assert PASSWORD.encode() not in encrypted
        assert save(client).is_success
        assert ciphertext(client) != encrypted
        key_path = settings.data_dir / "flixtor.key"
        key = key_path.read_bytes()
        if os.name == "posix":
            assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    database = (settings.data_dir / "family_cinema.sqlite3").read_bytes()
    assert EMAIL.encode() in database
    assert PASSWORD.encode() not in database
    assert key not in database

    with admin_client(settings) as client:
        assert client.get(PATH).json()["password_saved"] is True
        with client.app.state.session_factory() as session:
            email, password = load_flixtor_credentials(session, settings.data_dir)
        assert email == EMAIL
        assert password.get_secret_value() == PASSWORD
        assert PASSWORD not in repr(password)
        responses = [client.get(PATH), client.get("/api/settings"),
                     client.post("/api/state-transfer/export", headers={"X-Family-Cinema-Transfer": "1"})]
        for response in responses:
            assert response.is_success
            assert PASSWORD.strip() not in response.text
        assert all(EMAIL not in response.text for response in responses[1:])


def test_blank_password_preserves_secret_through_changes_and_delete_clears_it(settings):
    from family_cinema.flixtor_account import load_flixtor_credentials

    with admin_client(settings) as client:
        assert save(client).is_success
        original = ciphertext(client)
        assert save(client, enabled=False, password="").json()["status"] == "disabled"
        assert ciphertext(client) == original
        with client.app.state.session_factory() as session:
            assert load_flixtor_credentials(session, settings.data_dir) is None
        assert client.put(PATH, json={"enabled": True, "email": "new@example.com"}).is_success
        with client.app.state.session_factory() as session:
            email, password = load_flixtor_credentials(session, settings.data_dir)
        assert email == "new@example.com"
        assert password.get_secret_value() == PASSWORD
        assert ciphertext(client) != original
        removed = client.delete(PATH).json()
        assert removed == client.get(PATH).json() == client.delete(PATH).json()
        assert removed["email"] is None and not removed["password_saved"] and not removed["enabled"]
        with client.app.state.session_factory() as session:
            assert session.execute(text("SELECT count(*) FROM flixtor_account")).scalar_one() == 0


@pytest.mark.parametrize("changes", [
    {"email": "invalid"}, {"email": None}, {"password": ""}, {"password": None},
    {"password": "x" * 1025}, {"enabled": "true"}, {"extra": "synthetic private Flixtor value"},
])
def test_validation_redacts_input_and_leaves_storage_untouched(settings, caplog, changes):
    with admin_client(settings) as client, caplog.at_level(logging.DEBUG):
        response = save(client, **changes)
        assert response.status_code == 422
        assert PASSWORD.strip() not in response.text
        assert PASSWORD.strip() not in caplog.text
        assert not client.get(PATH).json()["password_saved"]
        assert not (settings.data_dir / "flixtor.key").exists()


@pytest.mark.parametrize("damage", ["missing_key", "wrong_key", "ciphertext"])
def test_unreadable_secret_is_reported_safely_and_can_be_removed(settings, damage):
    from family_cinema.flixtor_account import FlixtorCredentialError, load_flixtor_credentials

    with admin_client(settings) as client:
        assert save(client).is_success
        key_path = settings.data_dir / "flixtor.key"
        if damage == "missing_key":
            key_path.unlink()
        elif damage == "wrong_key":
            key_path.write_bytes(b"x" * 32)
        else:
            truncated = ciphertext(client)[:-1]
            with client.app.state.session_factory.begin() as session:
                session.execute(text("UPDATE flixtor_account SET password_ciphertext = :data"),
                                {"data": truncated})
        encrypted = ciphertext(client)
        with client.app.state.session_factory() as session, pytest.raises(FlixtorCredentialError):
            load_flixtor_credentials(session, settings.data_dir)
        response = save(client, email="other@example.com", password="")
        assert response.status_code == 503
        assert PASSWORD.strip() not in response.text
        assert ciphertext(client) == encrypted
        if damage == "missing_key":
            assert not key_path.exists()
        assert client.delete(PATH).is_success


def test_restricts_writes_and_does_not_offer_an_authentication_request(settings):
    with admin_client(settings) as client:
        assert save(client).is_success
        assert client.put(PATH, json={"enabled": False}, headers={HEADERS_KEY: "0"}).status_code == 403
        assert client.delete(PATH, headers={HEADERS_KEY: "0"}).status_code == 403
        assert client.post(PATH + "/test").status_code == 404
    with TestClient(create_app(settings)) as direct:
        direct.headers.update({**HEADERS, "X-Forwarded-For": SUPERVISOR[0]})
        view = direct.get(PATH).json()
        assert not view["can_manage"] and view["email"] is None and not view["password_saved"]
        assert save(direct).status_code == 403
        assert direct.delete(PATH).status_code == 403


def test_migration_preserves_existing_settings_and_guards_downgrade(settings):
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    engine = create_database(settings.data_dir)
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "0012_media_references")
            connection.execute(text("INSERT INTO provider_keys (provider, key) VALUES ('tmdb', 'fixture-key')"))
        migrate(engine)
        with admin_client(settings) as client:
            assert client.get("/api/settings").json()["provider_keys"]["tmdb"]
            assert not client.get(PATH).json()["password_saved"]
            assert save(client).is_success
            with engine.begin() as connection, pytest.raises(RuntimeError, match="Remove the saved Flixtor account"):
                config.attributes["connection"] = connection
                command.downgrade(config, "0012_media_references")
            assert client.get(PATH).json()["password_saved"]
            assert client.delete(PATH).is_success
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0012_media_references")
            assert connection.execute(text("SELECT key FROM provider_keys WHERE provider = 'tmdb'")).scalar_one() == "fixture-key"
    finally:
        engine.dispose()
