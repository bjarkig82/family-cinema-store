"""Offline scheduler, cancellation, restart and admin boundary checks."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import multiprocessing
import os
import sqlite3
import threading
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from ingress_identity import SUPERVISOR_PEER, identity_headers, ingress_client
import pytest

from family_cinema.api.imdb_cache import router
from family_cinema.imdb_cache import COOLDOWN, STALE_AFTER, CacheActionError, IMDbCacheService
from family_cinema.identity import can_manage
from family_cinema.main import create_app
from family_cinema.providers.imdb_snapshot import SnapshotError


class Clock:
    def __init__(self):
        self.now = datetime(2026, 1, 10, 12, tzinfo=UTC)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class Snapshot:
    def __init__(self, clock):
        self.clock = clock
        self.published = None
        self.on_refresh = None
        self.refreshes = 0
        self.unchanged = False

    def info(self):
        return self.published

    def read(self, tconst):
        if not self.published:
            return None
        return self.published, (7.4, 1234) if tconst == "tt1234567" else None

    def refresh(self, cancel, *, publish):
        self.refreshes += 1
        if self.on_refresh:
            self.on_refresh(cancel)
        if not self.unchanged:
            def replace():
                self.published = SimpleNamespace(rows=2, updated_at=self.clock())
            publish(replace)
        return self.published


@pytest.fixture
def service(tmp_path):
    clock = Clock()
    return IMDbCacheService(tmp_path, Snapshot(clock), clock=clock)


def test_default_off_durable_consent_and_conditional_check(service):
    assert not service.enabled
    service.run_due()
    assert service.status()["status"] == "disabled"
    assert service.snapshot.refreshes == 0
    with pytest.raises(CacheActionError) as exc:
        service.request_refresh()
    assert exc.value.status_code == 409
    service.set_enabled(True)
    assert service.status()["status"] == "scheduled"
    service.run_due()
    status = service.status()
    assert status["status"] == "ready" and status["rows"] == 2
    assert status["next_refresh_at"] == datetime(2026, 1, 11, 3, tzinfo=UTC)
    stamp = status["updated_at"]
    assert service.rating("tt1234567") == (7.4, 1234, stamp, False)
    assert service.rating("tt7654321") is None
    service.clock.now = status["next_refresh_at"]
    service.snapshot.unchanged = True
    service.run_due()
    status = service.status()
    assert status["updated_at"] == stamp and status["last_checked_at"] == service.clock()
    service.clock.advance(STALE_AFTER + 1)
    assert service.rating("tt1234567")[-1]
    restarted = IMDbCacheService(service.directory.parent, service.snapshot, clock=service.clock)
    assert restarted.enabled and restarted.status() == {**status, "status": "scheduled"}
    restarted.set_enabled(False)
    for _ in range(2):
        restarted.run_due()
    assert not service.enabled and service.rating("tt1234567") is None
    assert service.snapshot.info().rows == 2
    assert service.status()["rows"] == 0 and service.snapshot.refreshes == 2
    assert service.database.stat().st_mode & 0o077 == 0


def test_bounded_retries_manual_cooldown_and_recovery(service):
    service.set_enabled(True)
    service.run_due()
    with pytest.raises(CacheActionError) as exc:
        service.request_refresh()
    assert exc.value.status_code == 429
    def error(_):
        raise SnapshotError("invalid_dataset")
    service.snapshot.on_refresh = error
    service.clock.advance(COOLDOWN)
    service.request_refresh()
    service.request_refresh()
    for delay in (900, 3600):
        service.run_due()
        status = service.status()
        assert status["error"] == "invalid_dataset"
        assert status["next_refresh_at"] == service.clock() + timedelta(seconds=delay)
        assert service.rating("tt1234567")[-1]
        attempts = service.snapshot.refreshes
        service.run_due()
        assert attempts == service.snapshot.refreshes
        service.clock.advance(delay)
    service.run_due()
    expected = datetime(2026, 1, 11, 3, tzinfo=UTC)
    assert service.status()["next_refresh_at"] == expected
    service.set_enabled(False)
    service.set_enabled(True)
    assert service.status()["next_refresh_at"] == expected
    service.clock.now = expected
    service.snapshot.on_refresh = None
    service.run_due()
    assert service.status()["status"] == "ready" and not service.rating("tt1234567")[-1]


def test_single_flight_and_disable_from_independent_server(service):
    service.set_enabled(True)
    entered, finish = threading.Event(), threading.Event()
    def pause(_):
        entered.set()
        assert finish.wait(5)
    service.snapshot.on_refresh = pause
    other = IMDbCacheService(service.directory.parent, service.snapshot, clock=service.clock)
    with ThreadPoolExecutor(2) as executor:
        running = executor.submit(service.run_due)
        assert entered.wait(5)
        assert other.status()["status"] == "refreshing"
        other.request_refresh()
        other.run_due()
        other.set_enabled(False)
        other.set_enabled(True)
        finish.set()
        running.result(5)
    assert service.snapshot.info() is None
    assert service.status()["status"] == "scheduled" and service.snapshot.refreshes == 1
    service.clock.advance(COOLDOWN)
    other.run_due()
    assert service.status()["status"] == "ready"


def test_lifespan_shutdown_cancels_work_and_preserves_retry(service):
    entered = threading.Event()
    def block(cancel):
        entered.set()
        if cancel.wait(5):
            raise SnapshotError("cancelled")
        raise AssertionError("Worker did not cancel")
    service.snapshot.on_refresh = block
    service.start()
    try:
        service.set_enabled(True)
        assert entered.wait(5)
    finally:
        service.close()
    assert not service.thread.is_alive()
    assert service.status()["error"] == "interrupted"
    assert service.status()["next_refresh_at"] == service.clock() + timedelta(seconds=COOLDOWN)


def crash_during_refresh(directory):
    clock = Clock()
    snapshot = Snapshot(clock)
    snapshot.on_refresh = lambda _: os._exit(17)
    IMDbCacheService(directory, snapshot, clock=clock).run_due()


def test_real_process_exit_releases_lock_and_recovers_once(service):
    service.set_enabled(True)
    proc = multiprocessing.get_context("fork").Process(target=crash_during_refresh,
                                                       args=(service.directory.parent,))
    proc.start()
    proc.join(5)
    assert proc.exitcode == 17
    service.run_due()
    assert service.status()["error"] == "interrupted" and service.snapshot.refreshes == 0
    service.clock.advance(COOLDOWN)
    service.run_due()
    assert service.status()["status"] == "ready" and service.snapshot.refreshes == 1


def test_unreadable_snapshot_and_safe_error_codes(service):
    def fail(_):
        raise ValueError("fixture private diagnostic")
    service.set_enabled(True)
    service.snapshot.on_refresh = fail
    service.run_due()
    assert service.status()["error"] == "unavailable"
    def unavailable(*args):
        raise SnapshotError("unavailable")
    service.snapshot.info = service.snapshot.read = unavailable
    assert service.status()["error"] == "unavailable" and service.rating("tt1234567") is None


@pytest.mark.parametrize("name", ["directory", "scheduler.sqlite3", "worker.lock"])
def test_refuse_symlinks_before_opening_private_controls(tmp_path, name):
    outside = tmp_path / "outside"
    controls = tmp_path / "imdb-cache-control"
    if name == "directory":
        outside.mkdir()
        controls.symlink_to(outside, target_is_directory=True)
    else:
        outside.write_bytes(b"fixture")
        controls.mkdir(mode=0o700)
        (controls / name).symlink_to(outside)
    service = IMDbCacheService(tmp_path, None)
    assert not service.available and not service.enabled
    assert list(outside.iterdir()) == [] if outside.is_dir() else outside.read_bytes() == b"fixture"


def cache_api(service):
    app = FastAPI()
    app.include_router(router)
    app.state.settings = SimpleNamespace(ingress_only=True)
    app.state.imdb_cache = service

    def fixture_admin(request: Request):
        return request.client.host == SUPERVISOR_PEER[0] and (
            request.headers.get("x-remote-user-groups") == "system-admin")

    app.dependency_overrides[can_manage] = fixture_admin
    return app


@pytest.mark.parametrize("damage", ["corrupt", "missing_consent", "unsafe_mode"])
def test_startup_handles_damaged_controls_without_resetting_or_fetching(service, damage):
    if damage == "corrupt":
        service.database.write_bytes(b"invalid database fixture")
    elif damage == "missing_consent":
        with sqlite3.connect(service.database) as db:
            db.execute("DELETE FROM schedule")
    else:
        service.database.chmod(0o644)
    previous = service.database.read_bytes()
    restarted = IMDbCacheService(service.directory.parent, service.snapshot)
    restarted.start()
    restarted.run_due()
    assert restarted.thread is None and not restarted.enabled and restarted.rating("tt1234567") is None
    with TestClient(cache_api(restarted), client=SUPERVISOR_PEER, headers=identity_headers()) as client:
        assert client.get("/api/settings/imdb-cache").status_code == 503
        assert client.post("/api/settings/imdb-cache/enable",
                           headers={"X-Family-Cinema-IMDb": "1"}).status_code == 503
    assert service.database.read_bytes() == previous and service.snapshot.refreshes == 0


def test_admin_http_controls_are_bounded_and_take_no_external_parameters(service):
    app = cache_api(service)
    path = "/api/settings/imdb-cache"
    headers = {"X-Family-Cinema-IMDb": "1"}
    with TestClient(app, client=("10.0.0.2", 3333)) as direct:
        assert direct.get(path).status_code == 403
        assert direct.post(path + "/enable", headers={**headers, "X-Forwarded-For": "172.30.32.2"}).status_code == 403
    with TestClient(app, client=SUPERVISOR_PEER, headers=identity_headers()) as client:
        assert client.get(path).json()["status"] == "disabled"
        assert client.post(path + "/enable").status_code == 403
        assert client.post(path + "/enable?url=test", headers=headers).status_code == 400
        assert client.post(path + "/enable", headers=headers, json={"url": "fixture"}).status_code == 400
        assert client.post(path + "/refresh", headers=headers).status_code == 409
        assert client.post(path + "/enable", headers=headers).json()["status"] == "scheduled"
        service.run_due()
        assert client.post(path + "/refresh", headers=headers).status_code == 429
        assert client.post(path + "/disable", headers=headers).json()["status"] == "disabled"


def test_application_health_survives_unavailable_control_store(settings):
    settings = settings.model_copy(update={"ingress_only": True, "supervisor_token": None})
    settings.data_dir.mkdir()
    (settings.data_dir / "imdb-cache-control").write_bytes(b"existing fixture")
    with ingress_client(create_app(settings), client=("172.30.32.2", 3333)) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        assert client.get("/api/settings/imdb-cache").status_code == 503
        assert not client.app.state.imdb_cache.enabled
    assert (settings.data_dir / "imdb-cache-control").read_bytes() == b"existing fixture"
