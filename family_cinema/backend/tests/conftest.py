import pytest
from fastapi.testclient import TestClient
from family_cinema.main import create_app
from family_cinema.settings import Settings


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
