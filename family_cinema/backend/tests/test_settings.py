from fastapi.testclient import TestClient

from family_cinema.main import create_app


def test_settings_redact_secrets(client):
    response = client.get("/api/settings")
    assert response.status_code == 200
    assert "fixture-supervisor-secret" not in response.text
    assert "supervisor_token" not in response.json()
    assert response.json()["theme"] == "auto"
    assert response.json()["region"] == "IS"
    assert response.json()["provider_keys"]["tmdb"] is False


def test_patch_rejects_unknown_and_secret_keys(client):
    for key in ("supervisor_token", "provider_keys", "data_dir", "unknown"):
        response = client.patch("/api/settings", json={key: "fixture-secret"})
        assert response.status_code == 422
        assert "fixture-secret" not in response.text


def test_patch_validation(client):
    assert client.patch("/api/settings", json={"theme": "dark"}).json()["theme"] == "dark"
    assert client.patch("/api/settings", json={"theme": "bad"}).status_code == 422
    assert client.patch("/api/settings", json={"availability_cache_hours": 0}).status_code == 422


def test_saved_region_takes_precedence_after_restart(settings):
    with TestClient(create_app(settings)) as client:
        client.patch("/api/settings", json={"region": "US"}).raise_for_status()
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/settings").json()["region"] == "US"


def test_key_is_write_only_and_persistent(client, settings):
    response = client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-metadata-secret"})
    assert response.status_code == 200
    assert response.json() == {"configured": True}
    assert "fixture-metadata-secret" not in client.get("/api/settings").text
    assert client.get("/api/settings").json()["provider_keys"]["tmdb"] is True
    assert client.patch("/api/settings", json={"theme": "light"}).status_code == 200
    with TestClient(create_app(settings)) as restarted:
        assert restarted.get("/api/settings").json()["provider_keys"]["tmdb"] is True
        assert restarted.get("/api/settings").json()["theme"] == "light"
        assert restarted.put("/api/settings/provider-keys/tmdb", json={"key": ""}).json() == {"configured": False}


def test_invalid_key_does_not_echo_input(client):
    response = client.put("/api/settings/provider-keys/tmdb", json={"unexpected": "fixture-metadata-secret"})
    assert response.status_code == 422
    assert "fixture-metadata-secret" not in response.text
    assert client.put("/api/settings/provider-keys/flixtor", json={"key": "fixture-key"}).status_code == 404
