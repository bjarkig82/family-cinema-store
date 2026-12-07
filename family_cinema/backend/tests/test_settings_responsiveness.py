"""Other ingress requests can complete while storage or review persistence is slow."""
import asyncio
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import Event
from uuid import UUID

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import event, func, select

from family_cinema import main
from family_cinema.providers.commonsense import CommonSenseSync, ReviewRecord, SYNC_SETTING
from family_cinema.settings import SettingRecord, store_provider_key


@pytest.fixture
def client(settings, monkeypatch):
    # Drive sync explicitly, without a second scheduler observing the fixture credentials.
    async def idle_worker(self):
        await asyncio.Event().wait()
    monkeypatch.setattr(CommonSenseSync, "worker", idle_worker)
    with TestClient(main.create_app(settings.model_copy(update={"supervisor_token": None}))) as app_client:
        yield app_client


def test_region_save_does_not_wait_for_media_operations(client):
    entered = Event()
    def save():
        entered.set()
        return client.patch("/api/settings", json={"region": "GB"})
    with ThreadPoolExecutor() as pool:
        with main.STORAGE_LOCK:
            job = pool.submit(save)
            assert entered.wait(2)
            try:
                saved = job.result(timeout=2)
            except TimeoutError:
                saved = None
        job.result(timeout=5)
    assert saved is not None and saved.json()["region"] == "GB"


class SlowOperation:
    def __init__(self):
        self.entered = Event()
        self.release = Event()

    def __enter__(self):
        self.entered.set()
        self.release.wait(5)

    def __exit__(self, *args):
        pass


def settings_while_busy(client, gate):
    assert gate.entered.wait(4)
    with ThreadPoolExecutor() as pool:
        request = pool.submit(client.get, "/api/settings")
        try:
            result = request.result(timeout=2)
        except TimeoutError:
            result = None
        finally:
            gate.release.set()
    assert result is not None and result.status_code == 200


def test_waiting_storage_policy_write_keeps_settings_responsive(client, monkeypatch):
    gate = SlowOperation()
    monkeypatch.setattr(main, "STORAGE_LOCK", gate)
    with ThreadPoolExecutor() as pool:
        update = pool.submit(client.patch, "/api/settings", json={"storage_warning_pct": 25})
        settings_while_busy(client, gate)
        assert update.result(timeout=5).json()["storage_warning_pct"] == 25


def test_review_import_keeps_settings_responsive(client, monkeypatch):
    sessions = client.app.state.session_factory
    worker = CommonSenseSync(sessions, None)
    with sessions() as session:
        store_provider_key(session, "common_sense_media", SecretStr("synthetic-partner"))
    rows = [dict(id=str(UUID(int=i)), kind="movie", title_key=f"fixture {i}", release_year=2000,
                 updated=i, imdb_id=None, tmdb_id=i, payload='{"recommended_age":8}') for i in range(1, 302)]
    async def synthetic_pull(*args):
        return rows
    monkeypatch.setattr(worker, "_pull", synthetic_pull)
    gate = SlowOperation()
    def slow_disk(conn, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT INTO common_sense_reviews") and not gate.entered.is_set():
            with gate:
                pass
    engine = sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", slow_disk)
    try:
        job = client.portal.start_task_soon(worker.run_once)
        settings_while_busy(client, gate)
        assert job.result(timeout=5) == 86400
    finally:
        gate.release.set()
        event.remove(engine, "before_cursor_execute", slow_disk)
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(ReviewRecord)) == len(rows)


@pytest.mark.parametrize("provider", ["tmdb", "common_sense_media"])
def test_pending_credential_write_keeps_settings_responsive(client, provider):
    gate = SlowOperation()
    engine = client.app.state.session_factory.kw["bind"]
    def slow_write(conn, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT INTO provider_keys"):
            with gate:
                pass
    event.listen(engine, "before_cursor_execute", slow_write)
    try:
        with ThreadPoolExecutor() as pool:
            update = pool.submit(client.put, "/api/settings/provider-keys/" + provider,
                                 json={"key": "synthetic-key"})
            settings_while_busy(client, gate)
            assert update.result(timeout=5).json() == {"configured": True}
    finally:
        gate.release.set()
        event.remove(engine, "before_cursor_execute", slow_write)


def test_replacing_credentials_during_pull_never_publishes_old_reviews(client, monkeypatch):
    sessions = client.app.state.session_factory
    async def run():
        worker = CommonSenseSync(sessions, None)
        started, finish = asyncio.Event(), asyncio.Event()
        async def old_pull(*args):
            started.set()
            await finish.wait()
            return [dict(id=str(UUID(int=1)), kind="movie", title_key="old", release_year=2000,
                         updated=1, imdb_id=None, tmdb_id=1, payload="{}")]
        monkeypatch.setattr(worker, "_pull", old_pull)
        assert await worker.set_key(SecretStr("previous-fixture"))
        task = asyncio.create_task(worker.run_once())
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            assert await worker.set_key(SecretStr("new-fixture"))
        finally:
            finish.set()
        assert await task == 0
    client.portal.call(run)
    with sessions() as session:
        assert session.get(SettingRecord, SYNC_SETTING) is None
        assert not session.scalar(select(func.count()).select_from(ReviewRecord))
