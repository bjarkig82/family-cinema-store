"""Durable, single-transfer acquisition queue with fail-closed publication."""
import asyncio
import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from .library import CHUNK_BYTES, MAX_IMPORT_BYTES, RECOVERABLE_STATES, REF, LibraryError, LibraryService, PendingImport, valid_name
from .models import DownloadJob, DownloadJobRecord, JobIntent, LibraryItem, LibraryRecord, MediaRef, TitleRef
from .providers.acquisition import AcquisitionSource, AuthorizedMediaStream
from .storage import STORAGE_LOCK, StorageError

OPEN_TIMEOUT = 15
CHUNK_TIMEOUT = 30
TRANSFER_TIMEOUT = 12 * 60 * 60
MAX_QUEUED = 100
PENDING = ("running", "cancelling", "finalizing", "uncertain")
VIDEO_EXTENSIONS = {
    "video/mp4": {".mp4", ".m4v"}, "video/x-m4v": {".m4v", ".mp4"},
    "video/webm": {".webm"}, "video/x-matroska": {".mkv"}, "video/quicktime": {".mov"},
    "video/x-msvideo": {".avi"}, "video/mpeg": {".mpeg", ".mpg"}, "video/mp2t": {".ts"},
}


class JobError(Exception):
    pass


class JobService:
    """One instance per app; no external worker or arbitrary source URLs."""

    def __init__(self, session_factory, library_factory, sources: list[AcquisitionSource] | None = None):
        self.session_factory = session_factory
        self.library_factory = library_factory
        self.sources = {}
        for source in sources or []:
            if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", source.source_id)
                    or source.source_id in self.sources):
                raise ValueError("Invalid acquisition registration")
            self.sources[source.source_id] = source
        self._active_id = None
        self._preparing = False
        self._transfer_task = None
        self._wake = asyncio.Event()

    @staticmethod
    def _public(row):
        return DownloadJob(id=row.id, ref=REF.validate_json(row.ref_json), source_id=row.source_id,
                           intent=row.intent, status=row.status, received_bytes=row.received_bytes,
                           expected_bytes=row.expected_bytes, error=row.error,
                           library_item_id=row.library_item_id,
                           created_at=row.created_at.replace(tzinfo=UTC))

    def _source(self, source_id):
        source = self.sources.get(source_id)
        if source is None or source.configured is not True:
            raise JobError("Authorized acquisition source not configured")
        return source

    @staticmethod
    def _valid_ref(ref):
        ref = REF.validate_python(ref)
        if isinstance(ref, TitleRef) and ref.kind != "movie":
            raise JobError("Choose the exact TV episode")
        return ref

    async def _open(self, source_id, ref):
        source = self._source(source_id)
        try:
            return await asyncio.wait_for(source.open(ref), OPEN_TIMEOUT)
        except Exception:
            raise JobError("Unable to open authorized source") from None

    @staticmethod
    def _metadata(stream):
        if not isinstance(stream, AuthorizedMediaStream) or stream.entitled is not True:
            raise JobError("Copy authorization not confirmed")
        size = stream.expected_size
        if size is not None and (type(size) is not int or not 0 < size <= MAX_IMPORT_BYTES):
            raise JobError("Declared media size outside supported bounds")
        try:
            name = valid_name(stream.name)
        except (LibraryError, TypeError):
            raise JobError("Invalid authorized media filename") from None
        if not isinstance(stream.mime, str) or Path(name).suffix.lower() not in VIDEO_EXTENSIONS.get(stream.mime, ()):
            raise JobError("Media type does not match a supported filename")
        return name, stream.mime, size

    @staticmethod
    async def _close(stream):
        if isinstance(stream, AuthorizedMediaStream):
            try:
                await asyncio.wait_for(stream.aclose(), OPEN_TIMEOUT)
            except Exception:
                # Cleanup failure cannot reverse completed publication.
                pass

    async def _probe(self, source_id, ref):
        stream = await self._open(source_id, ref)
        try:
            return self._metadata(stream)
        finally:
            await self._close(stream)

    def _admit(self, session, size):
        library = self.library_factory(session)
        try:
            root_id = library.storage.bind()
            if not library.storage.can_write(size or 1, library.pending_bytes(root_id),
                                             expected_root_id=root_id):
                raise JobError("Insufficient media storage")
        except StorageError:
            raise JobError("Media storage unavailable") from None
        count = len(session.scalars(select(DownloadJobRecord.id).where(
            DownloadJobRecord.status == "queued")).all())
        if count >= MAX_QUEUED:
            raise JobError("Acquisition queue is full")
        return root_id

    async def enqueue(self, ref: MediaRef, source_id: str, intent: JobIntent = "watch_and_save"):
        ref = self._valid_ref(ref)
        if intent not in ("watch_now", "watch_and_save", "save_for_later"):
            raise JobError("Invalid acquisition intent")
        name, mime, size = await self._probe(source_id, ref)
        with STORAGE_LOCK, self.session_factory() as session:
            row = DownloadJobRecord(id=uuid4().hex, ref_json=ref.model_dump_json(), source_id=source_id,
                                    intent=intent, status="queued", received_bytes=0, expected_bytes=size,
                                    root_id=self._admit(session, size), name=name, mime=mime,
                                    created_at=datetime.now(UTC).replace(tzinfo=None))
            session.add(row)
            session.commit()
            result = self._public(row)
        self._wake.set()
        return result

    def list_jobs(self):
        self.reconcile()
        with self.session_factory() as session:
            rows = session.scalars(select(DownloadJobRecord).order_by(
                DownloadJobRecord.created_at.desc(), DownloadJobRecord.id)).all()
            items = {}
            if any(row.status == "completed" for row in rows):
                items = {item.id: item for item in self.library_factory(session).list_items(reconcile=False)}
            jobs = []
            for row in rows:
                job = self._public(row)
                item = items.get(row.library_item_id)
                if row.status == "completed" and item and item.root_id == row.root_id and item.ref == job.ref:
                    job.cast_candidate, job.cast_reason = item.cast_candidate, item.cast_reason
                jobs.append(job)
            return jobs

    @staticmethod
    def _get(session, job_id):
        row = session.get(DownloadJobRecord, job_id)
        if row is None:
            raise JobError("Acquisition job not found")
        return row

    def _update(self, job_id, **changes):
        with STORAGE_LOCK, self.session_factory() as session:
            row = self._get(session, job_id)
            for key, value in changes.items():
                setattr(row, key, value)
            session.commit()

    def _require_running(self, job_id):
        """Call under STORAGE_LOCK before any staging/write/publication.

        Task.cancel only accelerates interruption; the committed job state
        is authoritative even if an adapter absorbs cooperative cancellation.
        """
        with self.session_factory() as session:
            status = self._get(session, job_id).status
            if status == "cancelling":
                raise asyncio.CancelledError
            if status != "running":
                raise JobError("Acquisition job is no longer running")

    def cancel(self, job_id):
        with STORAGE_LOCK, self.session_factory() as session:
            row = self._get(session, job_id)
            if row.status == "cancelled":
                return
            if row.status == "queued":
                row.status = "cancelled"
            elif row.status in ("running", "cancelling") and self._active_id == job_id:
                row.status = "cancelling"
            else:
                raise JobError("Job cannot be cancelled in its current state")
            session.commit()
        if self._active_id == job_id and self._transfer_task is not None:
            self._transfer_task.cancel()

    async def retry(self, job_id):
        self.reconcile()
        with STORAGE_LOCK, self.session_factory() as session:
            row = self._get(session, job_id)
            if row.status not in ("failed", "cancelled"):
                raise JobError("Only confirmed uncompleted jobs can be retried")
            # If an operation was created, only positive proof of
            # nonpublication permits a new attempt.
            if row.stage_id:
                proof = self.library_factory(session).import_status(row.stage_id)
                if not isinstance(proof, dict) or proof["status"] != "not_published" or proof["cleanup_pending"]:
                    raise JobError("Original import cleanup or publication status pending")
            ref, source_id = REF.validate_json(row.ref_json), row.source_id
            original_status = row.status
            original_stage = row.stage_id
        name, mime, size = await self._probe(source_id, ref)
        with STORAGE_LOCK, self.session_factory() as session:
            row = self._get(session, job_id)
            if row.status != original_status or row.stage_id != original_stage:
                raise JobError("Job state changed")
            row.root_id = self._admit(session, size)
            row.name, row.mime, row.expected_bytes = name, mime, size
            row.status, row.received_bytes, row.error = "queued", 0, None
            row.stage_id, row.library_item_id = None, None
            session.commit()
            result = self._public(row)
        self._wake.set()
        return result

    def reconcile(self):
        """Reconcile library intents before inspecting interrupted jobs.

        No automatic restart of interrupted source reads; queued requests have
        not begun, and can be processed normally after rechecking entitlement.
        """
        try:
            # Do not touch mounted storage when neither jobs nor library intents need recovery.
            with self.session_factory() as session:
                pending_jobs = session.scalar(select(DownloadJobRecord.id).where(
                    DownloadJobRecord.status.in_(PENDING)).limit(1))
                if not pending_jobs and not session.scalar(select(LibraryRecord.id).where(
                    LibraryRecord.reference_json.is_(None), LibraryRecord.state.in_(RECOVERABLE_STATES)).limit(1)):
                    return
            with STORAGE_LOCK, self.session_factory() as session:
                library = self.library_factory(session)
                library.reconcile()
                rows = session.scalars(select(DownloadJobRecord).where(
                    DownloadJobRecord.status.in_(PENDING))).all()
                for row in rows:
                    if row.id == self._active_id:
                        continue
                    proof = library.import_status(row.stage_id) if row.stage_id else None
                    if proof is None and row.stage_id:
                        # A deletion can follow ready publication before the
                        # job's separate completion commit was acknowledged.
                        proof = library.removed_publication(row.stage_id)
                    if isinstance(proof, LibraryItem):
                        row.status, row.library_item_id, row.error = "completed", proof.id, None
                        row.received_bytes = proof.size
                    elif isinstance(proof, dict) and proof["status"] == "not_published":
                        row.status = "cancelled" if row.status == "cancelling" else "failed"
                        row.error = None if row.status == "cancelled" else row.error or "Transfer interrupted; retry explicitly"
                    elif proof is None and row.status in ("running", "cancelling"):
                        # No finish could have been attempted; the job has a
                        # durable pre-publication state and no indexed stage.
                        row.status = "cancelled" if row.status == "cancelling" else "failed"
                        row.stage_id = None
                        row.error = None if row.status == "cancelled" else row.error or "Transfer interrupted; retry explicitly"
                    else:
                        row.status = proof["status"] if isinstance(proof, dict) and proof["status"] == "finalizing" else "uncertain"
                        row.error = "Publication pending; check original operation"
                    session.commit()
        except (SQLAlchemyError, StorageError):
            # A database/storage outage cannot establish nonpublication.
            return

    def _prepare_next(self):
        self.reconcile()
        with self.session_factory() as session:
            queued = session.scalar(select(DownloadJobRecord.id).where(DownloadJobRecord.status == "queued").limit(1))
        if not queued:
            return None
        with STORAGE_LOCK, self.session_factory() as session:
            row = session.scalars(select(DownloadJobRecord).where(
                DownloadJobRecord.status == "queued").order_by(
                DownloadJobRecord.created_at, DownloadJobRecord.id).limit(1)).first()
            if row is None:
                return
            job_id = row.id
            # Associate the original ID before creating the stage, including
            # crash recovery between stage creation and the first chunk.
            row.status, row.stage_id = "running", uuid4().hex
            session.commit()
            self._active_id = job_id
            return job_id

    def _unclaim(self, job_id):
        # Shutdown raced the claim. No source or stage has been opened.
        with STORAGE_LOCK, self.session_factory() as session:
            row = self._get(session, job_id)
            if row.status in ("running", "cancelling"):
                row.status = "queued" if row.status == "running" else "cancelled"
                row.stage_id = None
                session.commit()

    async def run_next(self):
        """Process at most one queued job, with cancellation isolated to it."""
        if self._active_id is not None or self._preparing:
            return False
        self._preparing = True
        prepare = asyncio.create_task(asyncio.to_thread(self._prepare_next))
        try:
            job_id = await asyncio.shield(prepare)
        except asyncio.CancelledError:
            job_id = await prepare
            if job_id:
                try:
                    await asyncio.to_thread(self._unclaim, job_id)
                finally:
                    self._active_id = None
            raise
        finally:
            self._preparing = False
        if job_id is None:
            return False
        self._transfer_task = asyncio.create_task(self._transfer(job_id))
        try:
            # API cancellation targets the transfer, not the enclosing
            # worker. Conversely, app shutdown must stop the worker even if
            # the transfer handles cancellation to persist its own state.
            await asyncio.shield(self._transfer_task)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                self._transfer_task.cancel()
                try:
                    await self._transfer_task
                except asyncio.CancelledError:
                    pass
                raise
        finally:
            self._transfer_task = None
            self._active_id = None
        return True

    async def _transfer(self, job_id):
        stream = stage = None
        publication_started = False
        status, error, item_id = "failed", "Transfer failed", None
        try:
            with STORAGE_LOCK, self.session_factory() as session:
                self._require_running(job_id)
                row = self._get(session, job_id)
                ref = REF.validate_json(row.ref_json)
                source_id, stage_id, root_id = row.source_id, row.stage_id, row.root_id
                metadata = row.name, row.mime, row.expected_bytes
            async with asyncio.timeout(TRANSFER_TIMEOUT):
                stream = await self._open(source_id, ref)
                with STORAGE_LOCK:
                    self._require_running(job_id)
                if self._metadata(stream) != metadata:
                    raise JobError("Authorized source metadata changed")
                with self.session_factory() as stage_session:
                    library = self.library_factory(stage_session)
                    try:
                        with STORAGE_LOCK:
                            self._require_running(job_id)
                            if library.storage.bind() != root_id:
                                raise JobError("Storage selection changed")
                            stage = library.begin_import(ref, name=metadata[0], expected_size=metadata[2],
                                                         operation_id=stage_id)
                        chunks = aiter(stream.chunks)
                        while True:
                            try:
                                chunk = await asyncio.wait_for(anext(chunks), CHUNK_TIMEOUT)
                            except StopAsyncIteration:
                                break
                            except Exception:
                                # Adapter exceptions may contain private provider data.
                                raise JobError("Unable to read authorized source") from None
                            with STORAGE_LOCK:
                                self._require_running(job_id)
                                if not isinstance(chunk, bytes) or not 0 < len(chunk) <= CHUNK_BYTES:
                                    raise JobError("Invalid authorized stream chunk")
                                stage.write(chunk)
                                self._update(job_id, received_bytes=stage.size)
                        with STORAGE_LOCK:
                            # This covers EOF even when cancellation was
                            # suppressed while awaiting the final read.
                            self._require_running(job_id)
                            if stage.size == 0 or (metadata[2] is not None and stage.size != metadata[2]):
                                raise JobError("Media size does not match")
                            self._update(job_id, status="finalizing")
                            publication_started = True
                            item = stage.finish()
                            item_id, status, error = item.id, "completed", None
                    finally:
                        if stage is not None:
                            stage.abort()
        except PendingImport as pending:
            status, error = pending.status, "Publication pending; check original operation"
        except asyncio.CancelledError:
            # Only prepublication tasks are cancellable. No awaits occur
            # during the finalizing transition or atomic commit.
            with self.session_factory() as session:
                cancelled_by_user = self._get(session, job_id).status == "cancelling"
            if cancelled_by_user:
                status, error = "cancelled", None
            else:
                status, error = "failed", "Transfer interrupted; retry explicitly"
        except (JobError, LibraryError) as failure:
            if status != "completed":
                error = str(failure)
        except Exception:
            # Do not expose adapter exceptions or credentials.
            if status != "completed":
                error = "Transfer failed"
        finally:
            # Finish/abort session teardown can fail after committing. Keep
            # the durable original ID unless an actual result is known.
            if publication_started and status not in ("completed", "finalizing", "uncertain"):
                status, error = "uncertain", "Publication pending; check original operation"
            try:
                with STORAGE_LOCK, self.session_factory() as session:
                    # Even a source error racing a durably accepted cancel
                    # must not overwrite its intent with a generic failure.
                    row = self._get(session, job_id)
                    if not publication_started and row.status == "cancelling":
                        status, error = "cancelled", None
                    if stage is None and not publication_started:
                        # Construction might have committed a stage before
                        # raising; reconcile the saved original ID first.
                        row.status = "cancelling" if status == "cancelled" else "running"
                        row.error = error
                    else:
                        row.status, row.error, row.library_item_id = status, error, item_id
                    session.commit()
            except SQLAlchemyError:
                pass
            if stream is not None:
                await self._close(stream)

    async def run_worker(self):
        """Bounded one-at-a-time worker; periodically recover pending commits."""
        while True:
            self._wake.clear()
            try:
                if await self.run_next():
                    continue
            except (SQLAlchemyError, StorageError):
                pass
            try:
                await asyncio.wait_for(self._wake.wait(), 1)
            except TimeoutError:
                pass
