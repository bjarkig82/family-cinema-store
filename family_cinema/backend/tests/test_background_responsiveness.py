import asyncio
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import datetime

from fastapi.testclient import TestClient
import pytest

from family_cinema.acquisition import JobService
from family_cinema.ha import PlayerState
from family_cinema.main import create_app
from family_cinema.models import LibraryRecord
from family_cinema.storage import STORAGE_LOCK
from test_settings_responsiveness import SlowOperation, settings_while_busy


@pytest.fixture
def client(settings, monkeypatch):
    # Exercise one real scheduler tick on demand, independent of wall-clock timing.
    async def parked(self):
        await asyncio.Event().wait()
    monkeypatch.setattr(JobService, "run_worker", parked)
    with TestClient(create_app(settings.model_copy(update={"supervisor_token": None}))) as app:
        yield app


def test_idle_acquisition_poll_does_not_access_storage(client, monkeypatch):
    service = client.app.state.job_service
    def unexpected(*args):
        raise AssertionError("Idle job poll opened media storage")
    monkeypatch.setattr(service, "library_factory", unexpected)
    client.portal.call(service.run_next)
    assert client.get("/api/jobs").json() == []


@pytest.mark.parametrize("entry", ["worker", "jobs"])
def test_recovery_can_wait_for_storage_without_stalling_settings(client, monkeypatch, entry):
    service = client.app.state.job_service
    with service.session_factory() as session:
        session.add(LibraryRecord(id="a"*32, root_id="a"*64, relative_path="a.mp4", name="a.mp4",
                                  ref_json='{"kind":"movie","tmdb_id":1}', size=0, state="staging",
                                  created_at=datetime.now(), file_device=0, file_inode=0))
        session.commit()
    original = service.library_factory
    gate = SlowOperation()
    def delayed(session):
        with gate:
            return original(session)
    monkeypatch.setattr(service, "library_factory", delayed)
    with ThreadPoolExecutor() as executor:
        recovery = (executor.submit(client.portal.call, service.run_next) if entry == "worker" else
                    executor.submit(client.get, "/api/jobs"))
        settings_while_busy(client, gate)
        recovery.result(timeout=5)


def test_idle_cast_poll_does_not_wait_for_media_lock(client):
    service = client.app.state.playback_service
    with ThreadPoolExecutor() as executor:
        with STORAGE_LOCK:
            poll = executor.submit(client.portal.call, service.sync_once)
            try:
                poll.result(timeout=2)
                done = True
            except TimeoutError:
                done = False
        poll.result(timeout=5)
    assert done


def test_cast_event_waiting_for_storage_does_not_block_settings(client, monkeypatch):
    gate = SlowOperation()
    monkeypatch.setattr("family_cinema.playback.STORAGE_LOCK", gate)
    service = client.app.state.playback_service
    with ThreadPoolExecutor() as executor:
        observation = executor.submit(client.portal.call, service.observe, PlayerState("media_player.test"))
        settings_while_busy(client, gate)
        assert observation.result(timeout=5) is None


def test_storage_selection_verifies_only_selected_mount(client, settings, monkeypatch):
    media = settings.media_root.parent
    media.mkdir(exist_ok=True)
    (media / "offline").mkdir()
    def is_mount(path, fd=None):
        if path == media / "offline":
            raise AssertionError("Saving the selected local root probed an unrelated mount")
        return path == media
    monkeypatch.setattr("family_cinema.storage.is_media_mount", is_mount)
    response = client.patch("/api/settings", json={"storage_selection": "family_cinema"})
    assert response.status_code == 200
    assert client.patch("/api/settings", json={"storage_selection": "missing/family_cinema"}).status_code == 409
