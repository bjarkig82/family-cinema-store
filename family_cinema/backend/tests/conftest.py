import pytest
from fastapi.testclient import TestClient
from family_cinema.main import create_app
from family_cinema.relay_discovery import UNAVAILABLE, RelayProbe
from family_cinema.settings import Settings


@pytest.fixture(autouse=True)
def no_relay_detection(monkeypatch):
    """Keep tests off the real Supervisor; tests that need a relay pass relay_detect or plex_cast_url."""
    async def unavailable(ha, token, transport=None):
        return RelayProbe(None, UNAVAILABLE)

    monkeypatch.setattr("family_cinema.main.detect_relay_origin", unavailable)


@pytest.fixture
def settings(tmp_path):
    return Settings(
        data_dir=tmp_path / "data",
        media_root=tmp_path / "media" / "family_cinema",
        supervisor_token="fixture-supervisor-secret",
        ingress_only=False,
    )


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as test_client:
        yield test_client
