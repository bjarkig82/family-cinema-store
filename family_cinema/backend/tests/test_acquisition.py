"""Only authorized, injected local byte fixtures. No network sources."""
import asyncio
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from family_cinema.acquisition import JobService, JobError
from family_cinema.providers.acquisition import AuthorizedMediaStream
from family_cinema.library import LibraryService, storage_from_settings, PendingImport
from family_cinema.main import create_app
from family_cinema.models import TitleRef, DownloadJobRecord
from family_cinema.db import create_database, make_session_factory, migrate
from family_cinema.settings import Settings, SettingsPatch, patch_public_settings

REF = TitleRef(kind="movie", tmdb_id=7)
GIB = 1024**3


def test_shutdown_during_claim_leaves_unopened_job_queued(jobs, monkeypatch):
    service, source, sessions, *_ = jobs
    claimed, release = Event(), Event()
    original_prepare = service._prepare_next
    def wait_after_claim():
        job_id = original_prepare()
        claimed.set()
        assert release.wait(3)
        return job_id
    monkeypatch.setattr(service, "_prepare_next", wait_after_claim)
    async def scenario():
        queued = await service.enqueue(REF, source.source_id)
        opens = source.opened
        worker = asyncio.create_task(service.run_next())
        assert await asyncio.to_thread(claimed.wait, 2)
        worker.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await worker
        with sessions() as session:
            row = session.get(DownloadJobRecord, queued.id)
            assert row.status == "queued" and row.stage_id is None
        assert source.opened == opens and service._active_id is None
    asyncio.run(scenario())


class FixtureSource:
    source_id = "owned-fixture"
    configured = True
    expected = 4
    entitled = True
    opened = 0

    def __init__(self, chunks=None):
        self.chunks = chunks or self.normal

    async def normal(self):
        yield b"ab"
        yield b"cd"

    async def open(self, ref):
        self.opened += 1
        return AuthorizedMediaStream(name="fixture.mp4", mime="video/mp4", expected_size=self.expected,
                                     entitled=self.entitled, chunks=self.chunks())


@pytest.fixture
def jobs(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    capacity = SimpleNamespace(total=100*GIB, free=50*GIB)
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: path == media)
    monkeypatch.setattr("family_cinema.storage.disk_usage", lambda fd: capacity)
    settings = Settings(data_dir=tmp_path / "data", media_root=media / "family_cinema", ingress_only=False)
    engine = create_database(settings.data_dir)
    migrate(engine)
    factory = make_session_factory(engine)
    source = FixtureSource()

    def library(session):
        return LibraryService(session, storage_from_settings(session, settings),
                              current_storage=lambda: storage_from_settings(session, settings))

    service = JobService(factory, library, [source])
    yield service, source, factory, library, capacity, settings
    engine.dispose()


def test_unknown_unconfigured_and_unconfirmed(jobs):
    service, source, *_ = jobs

    async def scenario():
        with pytest.raises(JobError):
            await service.enqueue(REF, "unknown")
        source.configured = False
        with pytest.raises(JobError):
            await service.enqueue(REF, source.source_id)
        assert source.opened == 0
        source.configured = True
        source.entitled = False
        with pytest.raises(JobError):
            await service.enqueue(REF, source.source_id)
        assert service.list_jobs() == []

    asyncio.run(scenario())


def test_two_queued_jobs_reserve_and_complete_once(jobs):
    service, source, factory, library, _, settings = jobs
    with factory() as session:
        patch_public_settings(session, SettingsPatch(library_cap_bytes=8))

    async def scenario():
        first = await service.enqueue(REF, source.source_id)
        second = await service.enqueue(REF, source.source_id, "save_for_later")
        with pytest.raises(JobError):
            await service.enqueue(REF, source.source_id)
        assert first.intent == "watch_and_save"
        from family_cinema.library import LibraryError
        with factory() as session, pytest.raises(LibraryError, match="Insufficient"):
            library(session).begin_manual('f'*32, REF, 'manual.mp4', 1)
        await service.run_next()
        await service.run_next()
        await service.run_next()
        service.reconcile()
        out = {job.id: job for job in service.list_jobs()}
        assert out[first.id].status == out[second.id].status == "completed"
        assert out[first.id].library_item_id != out[second.id].library_item_id
        assert out[first.id].received_bytes == out[first.id].expected_bytes == 4
        assert all(job.cast_candidate for job in out.values())
        with factory() as session:
            items = library(session).list_items()
            assert len(items) == 2
            assert all((settings.media_root / item.relative_path).read_bytes() == b"abcd" for item in items)
        with pytest.raises(JobError):
            await service.retry(first.id)

    asyncio.run(scenario())


def test_indeterminate_and_low_disk_mid_job(jobs):
    service, source, factory, library, capacity, settings = jobs
    source.expected = None

    async def chunks():
        yield b"ab"
        capacity.free = 10*GIB
        yield b"cd"

    source.chunks = chunks

    async def scenario():
        job = await service.enqueue(REF, source.source_id, "watch_now")
        assert job.expected_bytes is None
        await service.run_next()
        result = service.list_jobs()[0]
        assert result.status == "failed" and result.received_bytes == 2
        with factory() as session:
            assert library(session).list_items() == []
        assert not list(settings.media_root.glob(".part-*"))
        capacity.free = 50*GIB
        source.chunks = source.normal
        retried = await service.retry(job.id)
        assert retried.id == job.id and retried.received_bytes == 0
        await service.run_next()
        assert service.list_jobs()[0].status == "completed"

    asyncio.run(scenario())


@pytest.mark.parametrize("lost_connection", [False, True])
def test_cancel_or_connection_loss_never_publishes(jobs, lost_connection):
    service, source, factory, library, _, settings = jobs

    async def scenario():
        entered = asyncio.Event()

        async def chunks():
            yield b"ab"
            entered.set()
            if lost_connection:
                raise OSError("private adapter detail")
            await asyncio.Event().wait()

        source.chunks = chunks
        job = await service.enqueue(REF, source.source_id)
        active = asyncio.create_task(service.run_next())
        await asyncio.wait_for(entered.wait(), 1)
        if not lost_connection:
            service.cancel(job.id)
        await active
        result = service.list_jobs()[0]
        assert result.status == ("failed" if lost_connection else "cancelled")
        assert "private adapter detail" not in (result.error or "")
        with factory() as session:
            assert library(session).list_items() == []
        assert not list(settings.media_root.glob(".part-*"))

    asyncio.run(scenario())


def test_known_size_mismatch_and_restart_cleanup(jobs):
    service, source, factory, library, _, settings = jobs

    async def short():
        yield b"ab"

    source.chunks = short

    async def scenario():
        job = await service.enqueue(REF, source.source_id)
        await service.run_next()
        assert service.list_jobs()[0].status == "failed"
        assert not list(settings.media_root.glob(".part-*"))
        job = await service.retry(job.id)
        with factory() as session:
            stage = library(session).begin_import(REF, name="fixture.mp4", expected_size=4)
            stage.write(b"ab")
            row = session.get(DownloadJobRecord, job.id)
            row.status = "running"
            row.stage_id = stage.id
            session.commit()
            # Simulate a process exiting after writing a known indexed stage.
            import os
            from family_cinema.library import ACTIVE_RESERVATIONS
            os.close(stage.fd)
            ACTIVE_RESERVATIONS.pop(stage.id)
        fresh = JobService(factory, library, [source])
        fresh.reconcile()
        assert fresh.list_jobs()[0].status == "failed"
        assert not list(settings.media_root.glob(".part-*"))

    asyncio.run(scenario())


def test_pending_original_id_never_replays(jobs, monkeypatch):
    service, source, factory, library, *_ = jobs
    from family_cinema.library import ImportStage
    original_finish = ImportStage.finish

    def lost_ack(stage):
        item = original_finish(stage)
        raise PendingImport(item.id, "uncertain")

    async def scenario():
        job = await service.enqueue(REF, source.source_id)
        monkeypatch.setattr(ImportStage, "finish", lost_ack)
        await service.run_next()
        service.reconcile()
        out = service.list_jobs()[0]
        assert out.status == "completed"
        assert out.id == job.id and out.library_item_id
        assert source.opened == 2
        with factory() as session:
            assert [item.id for item in library(session).list_items()] == [out.library_item_id]
        with pytest.raises(JobError):
            await service.retry(job.id)

    asyncio.run(scenario())


def test_jobs_routes_disabled_by_default(settings):
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/jobs").json() == []
        assert client.post("/api/jobs", json={"ref": REF.model_dump(), "source_id": "flixtor"}).status_code == 409
        assert client.post("/api/jobs", json={"ref": REF.model_dump(), "source_id": "x", "url": "https://invalid"}).status_code == 422


def test_opening_job_still_reserves_capacity(jobs):
    service, source, factory, *_ = jobs
    with factory() as session:
        patch_public_settings(session, SettingsPatch(library_cap_bytes=6))
    other = FixtureSource()
    other.source_id = "second-fixture"
    service.sources[other.source_id] = other

    async def scenario():
        first = await service.enqueue(REF, source.source_id)
        entered, resume = asyncio.Event(), asyncio.Event()
        original = source.open

        async def delayed(ref):
            entered.set()
            await resume.wait()
            return await original(ref)

        source.open = delayed
        worker = asyncio.create_task(service.run_next())
        await asyncio.wait_for(entered.wait(), 1)
        try:
            with pytest.raises(JobError):
                await service.enqueue(REF, other.source_id)
        finally:
            resume.set()
            await worker
        assert service.list_jobs()[0].id == first.id
        assert service.list_jobs()[0].status == "completed"

    asyncio.run(scenario())


def test_worker_shutdown_cleans_partial_without_hanging(jobs):
    service, source, factory, library, _, settings = jobs

    async def scenario():
        entered = asyncio.Event()

        async def chunks():
            yield b"ab"
            entered.set()
            await asyncio.Event().wait()

        source.chunks = chunks
        await service.enqueue(REF, source.source_id)
        worker = asyncio.create_task(service.run_worker())
        await asyncio.wait_for(entered.wait(), 1)
        worker.cancel()
        done, _ = await asyncio.wait([worker], timeout=1)
        if not done:
            # A second cancellation in the idle wait allows this RED test
            # to recover instead of leaving a hanging event loop.
            worker.cancel()
            await asyncio.wait([worker], timeout=1)
        assert done, "Worker ignored shutdown while streaming"
        assert service.list_jobs()[0].status in ("failed", "cancelled")
        assert not list(settings.media_root.glob(".part-*"))
        with factory() as session:
            assert library(session).list_items() == []

    asyncio.run(scenario())


def test_pending_unavailable_status_does_not_allow_retry(jobs, monkeypatch):
    service, source, factory, library, *_ = jobs
    from family_cinema.library import ImportStage
    original = ImportStage.finish

    def lost_ack(stage):
        item = original(stage)
        raise PendingImport(item.id, "uncertain")

    async def scenario():
        job = await service.enqueue(REF, source.source_id)
        monkeypatch.setattr(ImportStage, "finish", lost_ack)
        await service.run_next()
        original_status = LibraryService.import_status
        monkeypatch.setattr(LibraryService, "import_status", lambda self, item_id: None)
        assert service.list_jobs()[0].status == "uncertain"
        with pytest.raises(JobError):
            await service.retry(job.id)
        with pytest.raises(JobError):
            service.cancel(job.id)
        assert source.opened == 2
        monkeypatch.setattr(LibraryService, "import_status", original_status)
        service.reconcile()
        assert service.list_jobs()[0].status == "completed"
        assert source.opened == 2

    asyncio.run(scenario())


def test_verified_nonpublication_after_uncertain_allows_retry(jobs, monkeypatch):
    service, source, factory, library, _, settings = jobs
    from family_cinema.library import ImportStage
    original = ImportStage.finish

    def uncertain_before_intent(stage):
        stage.publication_pending = True
        raise PendingImport(stage.id, "uncertain")

    async def scenario():
        job = await service.enqueue(REF, source.source_id)
        monkeypatch.setattr(ImportStage, "finish", uncertain_before_intent)
        await service.run_next()
        # The preserved staging-only record proves nonpublication on recovery.
        service.reconcile()
        assert service.list_jobs()[0].status == "failed"
        assert not list(settings.media_root.glob(".part-*"))
        with factory() as session:
            assert library(session).list_items() == []
        assert source.opened == 2
        monkeypatch.setattr(ImportStage, "finish", original)
        assert (await service.retry(job.id)).id == job.id
        await service.run_next()
        assert service.list_jobs()[0].status == "completed"
        with factory() as session:
            assert len(library(session).list_items()) == 1

    asyncio.run(scenario())


def test_registered_fixture_api_worker(settings, monkeypatch):
    import time
    settings.media_root.parent.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: path == settings.media_root.parent)
    monkeypatch.setattr("family_cinema.storage.disk_usage", lambda fd: SimpleNamespace(total=100*GIB, free=50*GIB))
    source = FixtureSource()
    with TestClient(create_app(settings, acquisition_sources=[source])) as client:
        response = client.post("/api/jobs", json={"ref": REF.model_dump(), "source_id": source.source_id,
                                                   "intent": "watch_now"})
        assert response.status_code == 201
        job_id = response.json()["id"]
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            row = client.get("/api/jobs").json()[0]
            if row["status"] == "completed":
                break
            time.sleep(.025)
        assert row["id"] == job_id and row["status"] == "completed"
        items = client.get("/api/library").json()
        assert len(items) == 1 and items[0]["id"] == row["library_item_id"]
        assert client.post(f"/api/jobs/{job_id}/retry").status_code == 409
        assert client.post(f"/api/jobs/{job_id}/cancel").status_code == 409


def test_accepted_cancel_survives_adapter_suppressing_cancellation(jobs):
    service, source, factory, library, _, settings = jobs

    async def scenario():
        entered = asyncio.Event()

        async def chunks():
            yield b"ab"
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # Simulate a trusted adapter that delays/absorbs cooperative
                # cancellation and delivers another buffered owned chunk.
                yield b"cd"

        source.chunks = chunks
        job = await service.enqueue(REF, source.source_id)
        worker = asyncio.create_task(service.run_next())
        await asyncio.wait_for(entered.wait(), 1)
        service.cancel(job.id)
        await worker
        result = service.list_jobs()[0]
        assert result.status == "cancelled"
        assert result.received_bytes == 2
        assert result.library_item_id is None
        with factory() as session:
            assert library(session).list_items() == []
        assert not list(settings.media_root.glob(".part-*"))

    asyncio.run(scenario())


@pytest.mark.parametrize("tombstone_state", ["deleting", "deleted"])
def test_deleted_publication_history_completes_pending_job(jobs, monkeypatch, tombstone_state):
    service, source, factory, library, *_ = jobs
    from family_cinema.library import ImportStage
    from family_cinema.models import LibraryRecord
    original = ImportStage.finish

    def lost_ack(stage):
        item = original(stage)
        raise PendingImport(item.id, "uncertain")

    async def scenario():
        job = await service.enqueue(REF, source.source_id)
        monkeypatch.setattr(ImportStage, "finish", lost_ack)
        await service.run_next()
        # A previously published library item is removed while the job still
        # lacks an acknowledged completion update.
        with factory() as session:
            row = session.get(DownloadJobRecord, job.id)
            item_id = row.stage_id
            assert row.status == "uncertain"
            if tombstone_state == "deleted":
                assert library(session).delete([item_id], confirmed=True).deleted == [item_id]
            else:
                item = session.get(LibraryRecord, item_id)
                item.state = "deleting"
                session.commit()
        if tombstone_state == "deleting":
            # Simulate mount unavailable while deletion is still durable.
            monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: False)
        service.reconcile()
        out = service.list_jobs()[0]
        assert out.status == "completed"
        assert out.library_item_id == item_id
        assert out.received_bytes == 4
        with pytest.raises(JobError):
            await service.retry(job.id)
        assert source.opened == 2
        with factory() as session:
            assert library(session).list_items() == []
            assert session.get(LibraryRecord, item_id).state == tombstone_state

    asyncio.run(scenario())


@pytest.mark.parametrize("phase", ["open", "eof"])
def test_cancel_at_open_or_eof_never_publishes(jobs, phase):
    service, source, factory, library, _, settings = jobs

    async def scenario():
        job = await service.enqueue(REF, source.source_id)
        entered = asyncio.Event()
        original = source.open

        async def swallow_cancel():
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                pass

        if phase == "open":
            async def delayed_open(ref):
                await swallow_cancel()
                return await original(ref)
            source.open = delayed_open
        else:
            async def chunks():
                yield b"abcd"
                await swallow_cancel()
            source.chunks = chunks

        worker = asyncio.create_task(service.run_next())
        await asyncio.wait_for(entered.wait(), 1)
        service.cancel(job.id)
        await worker
        result = service.list_jobs()[0]
        assert result.status == "cancelled"
        assert result.received_bytes == (0 if phase == "open" else 4)
        assert result.library_item_id is None
        with factory() as session:
            assert library(session).list_items() == []
        assert not list(settings.media_root.glob(".part-*"))

    asyncio.run(scenario())
