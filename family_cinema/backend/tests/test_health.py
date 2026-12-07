from fastapi.testclient import TestClient

from family_cinema.main import create_app


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_production_rejects_non_supervisor_peer(settings):
    settings = settings.model_copy(update={"ingress_only": True})
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/health", headers={"X-Forwarded-For": "172.30.32.2"}).status_code == 403


def test_supervisor_peer_is_allowed(settings):
    settings = settings.model_copy(update={"ingress_only": True})
    with TestClient(create_app(settings), client=("172.30.32.2", 12345)) as client:
        assert client.get("/api/health").status_code == 200
