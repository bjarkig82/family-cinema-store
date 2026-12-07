"""Indexed local media; never delete unindexed or replaced files."""
import hashlib
import os
import re
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO, Callable
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError

from .models import DownloadJobRecord, LibraryItem, LibraryRecord, MediaRef, TitleRef
from .ha import MIMES
from .media_reference import MediaBinding, ReadOnlyMediaRoot
from .settings import Settings, SettingRecord, load_public_settings
from .storage import STORAGE_LOCK, StorageError, StorageManager, StoragePolicy

REF = TypeAdapter(MediaRef)
MAX_IMPORT_BYTES = 128 * 1024**3
CHUNK_BYTES = 1024**2
ACTIVE_RESERVATIONS: dict[str, tuple[str, int]] = {}
RECOVERABLE_STATES = ("staging", "finalizing", "deleting", "discarding", "retaining")
MEDIA_EXTENSIONS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".mpeg", ".mpg", ".ts"}


class LibraryError(StorageError):
    pass


class InvalidImportDescriptor(LibraryError):
    """This submission failed metadata validation before admission."""


class PendingImport(LibraryError):
    """Durable intent may still publish; retry by operation ID, never reupload."""
    def __init__(self, item_id: str, status: str = "finalizing"):
        self.item_id = item_id
        self.status = status
        super().__init__("Publication pending; check the original item ID")


class ConfirmationMismatch(LibraryError):
    pass


class DeleteConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    name: str = Field(min_length=1, max_length=255)
    size: int = Field(ge=0, strict=True)


class DeleteResult(BaseModel):
    deleted: list[str] = Field(default_factory=list)
    blocked: dict[str, str] = Field(default_factory=dict)


def storage_from_settings(session: Session, settings: Settings, *, selection=None) -> StorageManager:
    with STORAGE_LOCK:
        public = load_public_settings(session)
        selection = selection or public.storage_selection
        owner = session.get(SettingRecord, "storage_owner", populate_existing=True)
        if owner is None:
            owner = SettingRecord(name="storage_owner", value=uuid4().hex)
            session.add(owner)
            session.commit()
        owner_id = owner.value
        binding_key = "root:" + hashlib.sha256(selection.encode()).hexdigest()[:56]
        binding = session.get(SettingRecord, binding_key, populate_existing=True)

        def persist(identity: str):
            session.merge(SettingRecord(name=binding_key, value=identity))
            session.commit()

        return StorageManager(settings.media_root.parent, selection=selection,
                              policy=StoragePolicy(public.storage_warning_pct, public.storage_reserve_pct,
                                                   public.storage_reserve_bytes, public.library_cap_bytes),
                              owner_id=owner_id, expected_root_id=binding.value if binding else None,
                              persist_binding=persist)


def valid_name(name: str) -> str:
    if (not name or len(name) > 255 or name in (".", "..") or
            any(not c.isprintable() or c in "/\\" for c in name) or
            Path(name).suffix.lower() not in MEDIA_EXTENSIONS):
        raise LibraryError("Choose a supported local media filename")
    return name


class LibraryService:
    def __init__(self, session: Session, storage: StorageManager, *,
                 is_active: Callable[[str], bool] = lambda _: False,
                 current_storage: Callable[[], StorageManager] | None = None):
        self.session = session
        self.storage = storage
        self.storage.managed_bytes = self.managed_bytes
        self.is_active = is_active
        self.current_storage = current_storage

    def managed_bytes(self, root_id: str) -> int:
        return self.session.scalar(select(func.coalesce(func.sum(LibraryRecord.size), 0)).where(
            LibraryRecord.root_id == root_id, LibraryRecord.state.notin_(("deleted", "aborted"))
        )) or 0

    def pending_bytes(self, root_id: str, *, excluding: str | None = None) -> int:
        """Reserve active streams and queued jobs on this root, counting each transfer once."""
        with STORAGE_LOCK:
            active = sum(size for item_id, (root, size) in ACTIVE_RESERVATIONS.items()
                         if root == root_id and item_id != excluding)
            jobs = self.session.scalars(select(DownloadJobRecord).where(
                DownloadJobRecord.root_id == root_id,
                DownloadJobRecord.status.in_(("queued", "running", "cancelling"))))
            queued = sum(job.expected_bytes or 1 for job in jobs
                         if (excluding is None or job.stage_id != excluding)
                         and job.stage_id not in ACTIVE_RESERVATIONS)
            return active + queued

    def _current(self):
        if self.current_storage is not None:
            updated = self.current_storage()
            if updated.selection != self.storage.selection:
                raise LibraryError("Storage selection changed")
            self.storage.policy = updated.policy
            if updated.expected_root_id != self.storage.expected_root_id:
                raise LibraryError("Storage binding changed")

    @staticmethod
    def _item(record, state=None):
        state = state or record.state
        candidate = state == "ready" and Path(record.name).suffix.lower()[1:] in MIMES
        if candidate:
            reason = "Eligible container. File and receiver are verified at start. Codec support depends on the receiver."
        elif state == "ready":
            reason = "Cast supports MP4 and WebM containers"
        else:
            reason = "Completed managed file unavailable"
        return LibraryItem(cast_candidate=candidate, cast_reason=reason, id=record.id,
                           root_id=record.root_id, relative_path=record.relative_path,
                           name=record.name, ref=REF.validate_json(record.ref_json), size=record.size,
                           protected=bool(record.protected) or record.reference_json is not None,
                           read_only=record.reference_json is not None, state=state,
                           created_at=record.created_at.replace(tzinfo=UTC))

    @staticmethod
    def _names(record):
        if not re.fullmatch(r"[0-9a-f]{32}", record.id):
            raise LibraryError("Invalid indexed file")
        return ".part-" + record.id, record.id + Path(valid_name(record.name)).suffix.lower()

    @staticmethod
    def _file_status(fd, path, record, *, check_size=True):
        """Missing, matching, or mismatched identity; only use generated names."""
        try:
            info = os.stat(path, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return "missing"
        return ("matching" if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and
                stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1 and
                info.st_dev == record.file_device and info.st_ino == record.file_inode and
                (not check_size or info.st_size == record.size) else "mismatched")

    @classmethod
    def _matches(cls, fd, record, *, check_size=True):
        try:
            stage, final = cls._names(record)
            expected = stage if record.state in ("staging", "finalizing", "discarding") else final
            if record.relative_path != expected or cls._file_status(fd, expected, record, check_size=check_size) != "matching":
                return False
            if record.reference_json is not None:
                binding = MediaBinding.model_validate_json(record.reference_json)
                return binding.matches_times(os.stat(expected, dir_fd=fd, follow_symlinks=False))
            return True
        except (OSError, ValueError):
            return False

    def media_root(self, row):
        """The normal storage manager, or a read-only view bound to one source root."""
        if row.reference_json is None:
            return self.storage
        binding = MediaBinding.model_validate_json(row.reference_json)
        return ReadOnlyMediaRoot(self.storage.media_mount, binding.selection, row.root_id)

    def _publish_record(self, fd, record):
        stage, final = self._names(record)
        if record.state == "ready":
            if record.relative_path == final and self._file_status(fd, final, record) == "matching":
                return self._item(record)
            raise LibraryError("Published file unavailable")
        if record.state != "finalizing" or record.relative_path != stage:
            raise LibraryError("Invalid publication intent")
        staged = self._file_status(fd, stage, record)
        published = self._file_status(fd, final, record)
        if staged == "matching" and published == "missing":
            # Only the verified private namespace is mutable by this process UID;
            # atomically rename same-filesystem, after durable publication intent.
            os.rename(stage, final, src_dir_fd=fd, dst_dir_fd=fd)
        elif not (staged == "missing" and published == "matching"):
            raise LibraryError("Publication identity mismatch")
        os.fsync(fd)
        record.relative_path = final
        record.state = "ready"
        self.session.commit()
        return self._item(record)

    def _remove_record(self, fd, record):
        if record.reference_json is not None:
            raise LibraryError("Transferred references are read-only")
        stage, final = self._names(record)
        expected = stage if record.state == "discarding" else final
        if record.state not in ("discarding", "deleting", "retaining") or record.relative_path != expected:
            raise LibraryError("Invalid removal intent")
        status = self._file_status(fd, expected, record, check_size=record.state != "discarding")
        if status == "mismatched":
            raise LibraryError("Original managed file unavailable")
        if status == "matching":
            os.unlink(expected, dir_fd=fd)
        os.fsync(fd)
        if record.state in ("deleting", "retaining"):
            # Keep a small identity-only tombstone so retried confirmed requests
            # converge even after successful reconciliation of a lost response.
            record.state = "deleted"
        else:
            # Preserve proof that this operation ID cannot publish, even if
            # the response carrying that status is lost.
            record.state = "aborted"
        self.session.commit()

    def reconcile(self):
        """Recover only persisted, previously authorized intents in the selected private root."""
        with STORAGE_LOCK:
            try:
                self._current()
                with self.storage.open_root() as (fd, root_id):
                    records = self.session.scalars(select(LibraryRecord).where(
                        LibraryRecord.root_id == root_id,
                        LibraryRecord.reference_json.is_(None),
                        LibraryRecord.state.in_(RECOVERABLE_STATES))).all()
                    for record in records:
                        if record.id in ACTIVE_RESERVATIONS:
                            continue
                        try:
                            if record.state == "staging":
                                # JobService owns its interrupted stages, including uncertain outcomes.
                                if not self._job_owns(record.id):
                                    self.discard_stage(record.id)
                            elif record.state == "finalizing":
                                self._publish_record(fd, record)
                            elif record.state == "retaining":
                                # An automatic intent is not permanent authority to
                                # unlink after policy/progress changed. If unlink
                                # had not happened, restore ready; if it had, finish
                                # only the tombstone (no further file mutation).
                                _, final = self._names(record)
                                if record.relative_path != final:
                                    continue
                                status = self._file_status(fd, final, record)
                                if status == "matching":
                                    record.state = "ready"
                                    self.session.commit()
                                elif status == "missing":
                                    os.fsync(fd)
                                    record.state = "deleted"
                                    self.session.commit()
                            elif record.state == "discarding" or (not record.protected and not self.is_active(record.id)):
                                self._remove_record(fd, record)
                        except (StorageError, OSError, SQLAlchemyError):
                            self.session.rollback()
            except StorageError:
                pass

    def list_items(self, *, reconcile=True):
        with STORAGE_LOCK:
            if reconcile:
                self.reconcile()
            records = self.session.scalars(select(LibraryRecord).where(
                LibraryRecord.state.in_(("ready", "retaining"))
            ).order_by(LibraryRecord.created_at.desc(), LibraryRecord.id)).all()
            # Keep the household's sort order while checking each bound root once.
            groups = {}
            for row in records:
                groups.setdefault((row.root_id, row.reference_json is not None), []).append(row)
            ready = set()
            for rows in groups.values():
                try:
                    with self.media_root(rows[0]).open_root() as (fd, root_id):
                        ready.update(row.id for row in rows if row.root_id == root_id and self._matches(fd, row))
                except (StorageError, ValueError):
                    continue
            return [self._item(row, "ready" if row.id in ready else "unavailable") for row in records]

    def get_item(self, item_id: str) -> LibraryItem | None:
        return next((item for item in self.list_items() if item.id == item_id), None)

    def _job_owns(self, item_id):
        return self.session.scalar(select(DownloadJobRecord.id).where(
            (DownloadJobRecord.stage_id == item_id) | (DownloadJobRecord.library_item_id == item_id)
        ).limit(1)) is not None

    def import_status(self, item_id: str, *, manual=False):
        with STORAGE_LOCK:
            self.reconcile()
            row = self.session.get(LibraryRecord, item_id, populate_existing=True)
            if row is None:
                if manual:
                    status = 'uncertain' if self._job_owns(item_id) else 'not_received'
                    return {'id': item_id, 'status': status}
                return None
            if row.state == "finalizing":
                return {"id": item_id, "status": "finalizing"}
            if row.state in ("ready", "retaining"):
                return self.get_item(item_id)
            if row.state in ("staging", "discarding", "aborted"):
                if item_id in ACTIVE_RESERVATIONS:
                    return {"id": item_id, "status": "uploading"}
                # A recovered staging-only row proves the finalizing intent
                # never committed; the stage cannot asynchronously publish.
                cleaned = row.state == "aborted" or self.discard_stage(item_id)
                return {"id": item_id, "status": "not_published", "retryable": True,
                        "cleanup_pending": not cleaned, "same_id_retry": row.manual_expected_size is not None}
            if manual:
                status = 'removed' if row.state in ('deleting', 'deleted') else 'uncertain'
                return {'id': item_id, 'status': status}
            return None

    def removed_publication(self, item_id: str) -> LibraryItem | None:
        """Internal history proof: a deleting/deleted ID was durably ready.

        A removal tombstone must not appear in the playable library or
        change the public import-status endpoint's missing-item semantics.
        """
        with STORAGE_LOCK:
            row = self.session.get(LibraryRecord, item_id, populate_existing=True)
            if row is not None and row.state in ("deleting", "deleted"):
                return self._item(row, "unavailable")
            return None

    def set_protected(self, item_id: str, protected: bool) -> LibraryItem:
        with STORAGE_LOCK:
            self.reconcile()
            row = self.session.get(LibraryRecord, item_id, populate_existing=True)
            if row is None or row.state != "ready":
                raise LibraryError("Library item not found")
            if row.reference_json is not None and not protected:
                raise LibraryError("Transferred references are read-only")
            row.protected = protected
            self.session.commit()
            return self.get_item(item_id)

    def begin_manual(self, operation_id, ref, name, expected_size, *, retry=False):
        """Bind the upload descriptor before consuming the body; replay only the original result."""
        if not isinstance(operation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", operation_id):
            raise LibraryError("Invalid operation ID")
        if type(expected_size) is not int or not 0 < expected_size <= MAX_IMPORT_BYTES:
            raise InvalidImportDescriptor("Import size is outside supported bounds")
        ref = REF.validate_python(ref)
        try:
            name = valid_name(name)
        except LibraryError as error:
            raise InvalidImportDescriptor(str(error)) from None
        if isinstance(ref, TitleRef) and ref.kind != "movie":
            raise InvalidImportDescriptor("Choose the exact TV episode")
        with STORAGE_LOCK:
            if self._job_owns(operation_id):
                raise LibraryError("Import ID is already assigned")
            row = self.session.get(LibraryRecord, operation_id, populate_existing=True)
            if row is not None:
                if (row.manual_expected_size != expected_size or row.name != name or
                        ref != REF.validate_json(row.ref_json)):
                    raise LibraryError("Original import metadata differs")
                result = self.import_status(operation_id)
                if result is None:
                    status = "removed" if row.state in ("deleting", "deleted") else "uncertain"
                    return {"id": operation_id, "status": status}
                if not (retry and isinstance(result, dict) and result["status"] == "not_published"
                        and not result["cleanup_pending"]):
                    return result
            return ImportStage(self, ref, name, expected_size, 0, operation_id,
                               manual=True, previous=row)

    def begin_import(self, ref: MediaRef, *, name: str, expected_size: int | None = None,
                     reserved_bytes: int = 0, operation_id: str | None = None):
        if isinstance(ref, TitleRef) and ref.kind != "movie":
            raise LibraryError("Choose the exact TV episode")
        return ImportStage(self, REF.validate_python(ref), valid_name(name), expected_size, reserved_bytes, operation_id)

    def import_file(self, source: BinaryIO, ref: MediaRef, *, name: str, expected_size: int | None = None):
        # Callers provide an already authorized open stream, never a filesystem path or URL.
        stage = self.begin_import(ref, name=name, expected_size=expected_size)
        try:
            while chunk := source.read(CHUNK_BYTES):
                stage.write(chunk)
            return stage.finish()
        finally:
            stage.abort()

    def delete(self, ids: list[str], confirmed: bool,
               confirmations: list[DeleteConfirmation] | None = None, *, automatic=False) -> DeleteResult:
        if not confirmed:
            raise LibraryError("Explicit deletion confirmation required")
        result = DeleteResult()
        with STORAGE_LOCK:
            if confirmations is not None:
                provided = {item.id: item for item in confirmations}
                if len(provided) != len(confirmations) or len(set(ids)) != len(ids) or set(provided) != set(ids):
                    raise ConfirmationMismatch("Confirm the exact item names and sizes")
                for item_id in ids:
                    row = self.session.get(LibraryRecord, item_id, populate_existing=True)
                    if (row is None or row.state not in ("ready", "deleting", "retaining", "deleted") or
                            (row.name, row.size) != (provided[item_id].name, provided[item_id].size)):
                        raise ConfirmationMismatch("Confirmed item changed or no longer exists")
            for item_id in dict.fromkeys(ids):
                row = self.session.get(LibraryRecord, item_id, populate_existing=True)
                if row is None or row.state not in ("ready", "deleting", "retaining", "deleted"):
                    result.blocked[item_id] = "Library item not found"
                    continue
                if row.state == "deleted":
                    result.deleted.append(item_id)
                    continue
                if row.reference_json is not None:
                    result.blocked[item_id] = "Transferred references are read-only"
                    continue
                if row.protected or self.is_active(item_id):
                    result.blocked[item_id] = "Protected or active"
                    continue
                try:
                    self._current()
                    with self.storage.open_root() as (fd, root_id):
                        if row.root_id != root_id:
                            raise LibraryError("Original managed file unavailable")
                        if row.state in ("ready", "retaining"):
                            if not self._matches(fd, row):
                                raise LibraryError("Original managed file unavailable")
                            row.state = "retaining" if automatic else "deleting"
                            self.session.commit()
                        self._remove_record(fd, row)
                        result.deleted.append(item_id)
                except SQLAlchemyError:
                    self.session.rollback()
                    result.blocked[item_id] = "Deletion pending; retry"
                except StorageError:
                    result.blocked[item_id] = "Original managed file unavailable"
        return result

    def staged_ids(self) -> list[str]:
        self.reconcile()
        return list(self.session.scalars(select(LibraryRecord.id).where(LibraryRecord.state == "staging")))

    def discard_stage(self, item_id: str) -> bool:
        """Explicit restart reconciliation hook; never touches an unidentified file."""
        with STORAGE_LOCK:
            row = self.session.get(LibraryRecord, item_id, populate_existing=True)
            if row is None or row.state not in ("staging", "discarding") or item_id in ACTIVE_RESERVATIONS:
                return False
            try:
                self._current()
                with self.storage.open_root() as (fd, root_id):
                    if row.root_id != root_id:
                        return False
                    if row.state == "staging":
                        stage, final = self._names(row)
                        if row.relative_path != stage or self._file_status(fd, final, row) != "missing":
                            return False
                        # A missing stage and absent final need only a tombstone.
                        # Existing stages must still match the indexed device and inode.
                        if self._file_status(fd, stage, row, check_size=False) == "mismatched":
                            return False
                        row.state = "discarding"
                        self.session.commit()
                    self._remove_record(fd, row)
                    return True
            except SQLAlchemyError:
                self.session.rollback()
                return False
            except (StorageError, OSError):
                return False


class ImportStage:
    def __init__(self, service, ref, name, expected_size, reserved_bytes, operation_id=None, *, manual=False, previous=None):
        if expected_size is not None and not 0 < expected_size <= MAX_IMPORT_BYTES:
            raise LibraryError("Import size is outside supported bounds")
        if reserved_bytes < 0:
            raise LibraryError("Invalid storage reservation")
        self.service = service
        self.storage = service.storage
        self.expected_size = expected_size
        self.reserved_bytes = reserved_bytes
        if operation_id is not None and not re.fullmatch(r"[0-9a-f]{32}", operation_id):
            raise LibraryError("Invalid operation ID")
        self.id = operation_id or uuid4().hex
        self.path = ".part-" + self.id
        self.final_path = self.id + Path(name).suffix.lower()
        self.fd = None
        self.closed = False
        self.publication_pending = False
        self.size = 0
        with STORAGE_LOCK:
            service._current()
            if previous is None and service.session.get(LibraryRecord, self.id) is not None:
                raise LibraryError("Import operation already exists")
            try:
                self.storage.bind()
                service.reconcile()
                with self.storage.open_root() as (fd, self.root_id):
                    if previous is not None and (previous.state != "aborted" or previous.root_id != self.root_id):
                        raise LibraryError("Original import root or state changed")
                    pending = service.pending_bytes(self.root_id, excluding=self.id)
                    if not self.storage.can_write(expected_size or 1, reserved_bytes + pending,
                                                  expected_root_id=self.root_id):
                        raise LibraryError("Insufficient media storage")
                    try:
                        self.fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                          os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
                    except FileExistsError:
                        raise LibraryError("Original staging path is occupied") from None
                    info = os.fstat(self.fd)
                    self.record = previous or LibraryRecord(id=self.id, root_id=self.root_id, name=name,
                        ref_json=ref.model_dump_json(), manual_expected_size=expected_size if manual else None,
                        protected=False)
                    self.record.relative_path = self.path
                    self.record.file_device, self.record.file_inode = info.st_dev, info.st_ino
                    self.record.state, self.record.size = "staging", 0
                    self.record.created_at = datetime.now(UTC).replace(tzinfo=None)
                    try:
                        service.session.add(self.record)
                        service.session.commit()
                        ACTIVE_RESERVATIONS[self.id] = (self.root_id, expected_size or 0)
                    except Exception:
                        # No body has been consumed or finalizing intent attempted.
                        # The still-open descriptor identifies the exact empty file.
                        try:
                            current = os.stat(self.path, dir_fd=fd, follow_symlinks=False)
                            if os.path.samestat(info, current) and current.st_nlink == 1:
                                os.unlink(self.path, dir_fd=fd)
                                os.fsync(fd)
                        except FileNotFoundError:
                            pass
                        finally:
                            os.close(self.fd)
                            self.fd = None
                            service.session.rollback()
                        raise
            except StorageError as error:
                raise LibraryError(str(error)) from error

    def _require_current(self, fd, identity):
        self.service._current()
        if self.closed or identity != self.root_id or not self.service._matches(fd, self.record):
            raise LibraryError("Original staging file unavailable")

    def write(self, chunk: bytes):
        if not chunk:
            return
        with STORAGE_LOCK:
            if (self.size + len(chunk) > MAX_IMPORT_BYTES or
                    (self.expected_size is not None and self.size + len(chunk) > self.expected_size)):
                raise LibraryError("Import exceeds declared or supported size")
            try:
                with self.storage.open_root() as (fd, identity):
                    self._require_current(fd, identity)
                    pending = self.service.pending_bytes(self.root_id, excluding=self.id)
                    if not self.storage.can_write(len(chunk), self.reserved_bytes + pending,
                                                  expected_root_id=self.root_id):
                        raise LibraryError("Insufficient media storage")
                    view = memoryview(chunk)
                    while view:
                        written = os.write(self.fd, view)
                        if written <= 0:
                            raise LibraryError("Unable to write staging file")
                        self.size += written
                        view = view[written:]
                    self.record.size = self.size
                    self.service.session.commit()
                    ACTIVE_RESERVATIONS[self.id] = (self.root_id, max(0, (self.expected_size or 0) - self.size))
            except StorageError as error:
                raise LibraryError(str(error)) from error

    def finish(self):
        with STORAGE_LOCK:
            if self.size == 0 or self.expected_size is not None and self.expected_size != self.size:
                raise LibraryError("Imported file size does not match")
            durable_intent = False
            intent_attempted = False
            try:
                with self.storage.open_root() as (fd, identity):
                    self._require_current(fd, identity)
                    pending = self.service.pending_bytes(self.root_id, excluding=self.id)
                    if not self.storage.can_write(0, self.reserved_bytes + pending,
                                                  expected_root_id=self.root_id):
                        raise LibraryError("Insufficient media storage")
                    os.fsync(self.fd)
                    os.fsync(fd)
                    self.record.state = "finalizing"
                    # Commit acknowledgement can be lost after the DB persisted
                    # the intent. From here until confirmed otherwise, never
                    # discard this operation or allow the caller to reupload.
                    intent_attempted = True
                    self.publication_pending = True
                    self.service.session.commit()
                    durable_intent = True
                    # Durable intent exists before any mutation. No extra hardlink
                    # is created; after a crash reconciliation finds stage OR final.
                    try:
                        item = self.service._publish_record(fd, self.record)
                    except SQLAlchemyError:
                        self.service.session.rollback()
                        self.record = self.service.session.get(LibraryRecord, self.id, populate_existing=True)
                        item = self.service._publish_record(fd, self.record)
                    self.closed = True
                    ACTIVE_RESERVATIONS.pop(self.id, None)
                    # Once publication is durably ready, descriptor cleanup
                    # cannot turn a successful import into a failed response.
                    try:
                        os.close(self.fd)
                    except OSError:
                        pass
                    self.fd = None
                    return item
            except (SQLAlchemyError, StorageError) as error:
                # The initial finalizing commit may have succeeded even when
                # both rollback and the immediate read fail during an outage.
                confirmed_staging = False
                try:
                    self.service.session.rollback()
                    row = self.service.session.get(LibraryRecord, self.id, populate_existing=True)
                    if row is not None and row.state == "ready":
                        self.closed = True
                        ACTIVE_RESERVATIONS.pop(self.id, None)
                        try:
                            os.close(self.fd)
                        except OSError:
                            pass
                        self.fd = None
                        return self.service._item(row)
                    durable_intent = durable_intent or (row is not None and row.state == "finalizing")
                    confirmed_staging = row is not None and row.state == "staging" and not durable_intent
                except SQLAlchemyError:
                    # Keep the original operation ID even if the database
                    # cannot acknowledge rollback or answer the status read.
                    pass
                if durable_intent or (intent_attempted and not confirmed_staging):
                    self.publication_pending = True
                    raise PendingImport(self.id, "finalizing" if durable_intent else "uncertain") from error
                self.publication_pending = False
                raise LibraryError(str(error) if isinstance(error, StorageError)
                                   else "Unable to finalize import") from error

    def abort(self):
        with STORAGE_LOCK:
            if self.closed:
                return
            if self.fd is not None:
                try:
                    os.close(self.fd)
                except OSError:
                    if not self.publication_pending:
                        raise
                self.fd = None
            ACTIVE_RESERVATIONS.pop(self.id, None)
            if not self.publication_pending:
                self.service.session.rollback()
                self.service.discard_stage(self.id)
            self.closed = True
