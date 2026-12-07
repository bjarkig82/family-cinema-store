"""Verify portable references to indexed files; transfer never writes media."""
import hashlib
import os
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import or_, select

from .library import ACTIVE_RESERVATIONS, CHUNK_BYTES, MAX_IMPORT_BYTES, REF, LibraryService, valid_name
from .media_reference import MediaBinding, ReadOnlyMediaRoot
from .models import CastSessionRecord, DownloadJobRecord, LibraryRecord, MediaRef, TitleRef
from .settings import SettingRecord
from .storage import StorageManager


class MediaTransferError(ValueError):
    """Only fixed, user-safe messages cross the transfer boundary."""


class MediaEntry(MediaBinding):
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    root_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    name: str = Field(min_length=1, max_length=255)
    ref: MediaRef
    size: int = Field(gt=0, le=MAX_IMPORT_BYTES)
    file_device: int = Field(ge=0, le=2**63-1)
    file_inode: int = Field(gt=0, le=2**63-1)
    created_at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?$")

    @model_validator(mode="after")
    def exact_item(self):
        valid_name(self.name)
        datetime.fromisoformat(self.created_at)
        if isinstance(self.ref, TitleRef) and self.ref.kind != "movie":
            raise ValueError("An exact movie or episode is required")
        return self

    def as_reference(self):
        return LibraryRecord(
            id=self.id, name=self.name, ref_json=self.ref.model_dump_json(), size=self.size,
            root_id=self.root_id, relative_path=self.id + Path(self.name).suffix.lower(),
            file_device=self.file_device, file_inode=self.file_inode,
            created_at=datetime.fromisoformat(self.created_at), state="ready", protected=True,
            reference_json=MediaBinding(**self.model_dump(include=set(MediaBinding.model_fields))).model_dump_json(),
        )


class MediaManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    items: list[MediaEntry] = Field(max_length=10000)

    @model_validator(mode="after")
    def no_duplicates(self):
        if len({item.id for item in self.items}) != len(self.items):
            raise ValueError("Duplicate library item")
        return self


def _ensure_idle(session):
    cast = select(CastSessionRecord.id).where(or_(CastSessionRecord.active.is_(True),
                                                  CastSessionRecord.status == "waiting"))
    jobs = select(DownloadJobRecord.id).where(
        DownloadJobRecord.status.notin_(("completed", "failed", "cancelled")))
    pending = select(LibraryRecord.id).where(LibraryRecord.state.notin_(("ready", "deleted", "aborted")))
    if ACTIVE_RESERVATIONS or any(session.scalar(query.limit(1)) is not None for query in (cast, jobs, pending)):
        raise MediaTransferError("Finish active playback, downloads, and pending library operations before transferring.")


def _owned_roots(session, mount):
    owner = session.get(SettingRecord, "storage_owner")
    if owner is None:
        return {}
    manager = StorageManager(mount, owner_id=owner.value)
    roots = {}
    for selection in manager.available_roots():
        key = "root:" + hashlib.sha256(selection.encode()).hexdigest()[:56]
        binding = session.get(SettingRecord, key)
        if binding:
            roots[binding.value] = StorageManager(mount, owner_id=owner.value, selection=selection,
                                                  expected_root_id=binding.value)
    return roots


def _verified_binding(root, row) -> MediaBinding:
    # Check the opened descriptor and its visible directory entry on both sides
    # of the read. Size limits bound reads even if another process extends it.
    error = "An original library file or its ownership could not be verified on the shared media mount."
    try:
        with root.open_root() as (directory, identity):
            if identity != row.root_id or not LibraryService._matches(directory, row):
                raise MediaTransferError(error)
            flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(row.relative_path, flags, dir_fd=directory), "rb") as stream:
                info = os.fstat(stream.fileno())
                visible = os.stat(row.relative_path, dir_fd=directory, follow_symlinks=False)
                if (not os.path.samestat(info, visible) or info.st_dev != row.file_device
                        or info.st_ino != row.file_inode or not 0 < info.st_size == row.size <= MAX_IMPORT_BYTES):
                    raise MediaTransferError(error)
                checksum = hashlib.sha256()
                remaining = row.size
                while remaining:
                    chunk = stream.read(min(remaining, CHUNK_BYTES))
                    if not chunk:
                        raise MediaTransferError(error)
                    checksum.update(chunk)
                    remaining -= len(chunk)
                current = os.fstat(stream.fileno())
                if (stream.read(1) or (current.st_mtime_ns, current.st_ctime_ns) != (info.st_mtime_ns, info.st_ctime_ns)
                        or not LibraryService._matches(directory, row)):
                    raise MediaTransferError(error)
                binding = MediaBinding(selection=root.selection, sha256=checksum.hexdigest(),
                                       mtime_ns=info.st_mtime_ns, ctime_ns=info.st_ctime_ns)
                if row.reference_json and MediaBinding.model_validate_json(row.reference_json) != binding:
                    raise MediaTransferError(error)
                return binding
    except (OSError, ValueError):
        raise MediaTransferError(error) from None


def export_media(session, settings) -> MediaManifest:
    _ensure_idle(session)
    rows = session.scalars(select(LibraryRecord).where(LibraryRecord.state == "ready")
                           .order_by(LibraryRecord.id).limit(10001)).all()
    if len(rows) > 10000:
        raise MediaTransferError("The library exceeds the transfer item limit.")
    mount = settings.media_root.parent
    roots = _owned_roots(session, mount) if any(row.reference_json is None for row in rows) else {}
    entries = []
    try:
        for row in rows:
            if row.reference_json is None:
                root = roots[row.root_id]
            else:
                binding = MediaBinding.model_validate_json(row.reference_json)
                root = ReadOnlyMediaRoot(mount, binding.selection, row.root_id)
            binding = _verified_binding(root, row)
            entries.append(MediaEntry(**binding.model_dump(), id=row.id, root_id=row.root_id,
                                      name=row.name, ref=REF.validate_json(row.ref_json), size=row.size,
                                      file_device=row.file_device, file_inode=row.file_inode,
                                      created_at=row.created_at.isoformat()))
    except (KeyError, ValueError):
        raise MediaTransferError("Verify every indexed file on its original media mount before exporting.") from None
    return MediaManifest(items=entries)


def validate_media(session, settings, manifest: MediaManifest) -> None:
    _ensure_idle(session)
    if session.scalar(select(LibraryRecord.id).limit(1)) is not None:
        raise MediaTransferError("Import requires a destination with no existing library records.")
    target_owner = session.get(SettingRecord, "storage_owner")
    for entry in manifest.items:
        root = ReadOnlyMediaRoot(settings.media_root.parent, entry.selection, entry.root_id,
                                 destination_owner=target_owner.value if target_owner else None)
        _verified_binding(root, entry.as_reference())


def import_media(session, settings, manifest: MediaManifest) -> None:
    """Call inside the caller's locked transaction. No filesystem changes or commits."""
    validate_media(session, settings, manifest)
    session.add_all(entry.as_reference() for entry in manifest.items)
