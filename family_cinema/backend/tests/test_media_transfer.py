import asyncio
from datetime import UTC, datetime, timedelta
from io import BytesIO
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from family_cinema.db import create_database, make_session_factory, migrate
from family_cinema.library import LibraryError, LibraryService, storage_from_settings
from family_cinema.main import create_app
from family_cinema.media_transfer import MediaTransferError, export_media, import_media, validate_media
from family_cinema.models import LibraryRecord
from family_cinema.playback import PlaybackError, PlaybackService
from family_cinema.retention import RetentionService
from family_cinema.settings import SettingRecord, SettingsPatch, patch_public_settings
from family_cinema.storage import OWNER_MARKER, StorageError
from test_ha import CAST, HAFixture
from test_playback import MP4, REF, playback


@pytest.fixture
def destination(settings):
    other = settings.model_copy(update={"data_dir": settings.data_dir.parent / "other-installation"})
    engine = create_database(other.data_dir)
    migrate(engine)
    factory = make_session_factory(engine)
    yield other, factory
    engine.dispose()


def test_transferred_reference_casts_without_acquiring_write_authority(playback, destination, settings):
    _, _, item, source_factory, _ = playback
    target, factory = destination
    path = settings.media_root / item.relative_path
    marker = settings.media_root / OWNER_MARKER
    original_marker = marker.read_bytes()
    with source_factory() as db:
        manifest = export_media(db, settings)
        owner = db.get(SettingRecord, "storage_owner").value
        assert owner not in manifest.model_dump_json()
    with factory() as db:
        validate_media(db, target, manifest)
        assert db.get(SettingRecord, "storage_owner") is None
        import_media(db, target, manifest)
        db.rollback()
        assert db.get(LibraryRecord, item.id) is None
        assert path.read_bytes() == MP4 and marker.read_bytes() == original_marker
        import_media(db, target, manifest)
        db.commit()

    def library(db):
        return LibraryService(db, storage_from_settings(db, target))

    with factory() as db:
        service = library(db)
        row, = service.list_items()
        assert row.read_only and row.protected and row.state == "ready" and row.ref == item.ref
        assert db.get(SettingRecord, "storage_owner").value != owner
        assert export_media(db, target) == manifest
        with pytest.raises(LibraryError, match="read-only"):
            service.set_protected(row.id, False)
        for automatic in (False, True):
            assert row.id in service.delete([row.id], confirmed=True, automatic=automatic).blocked
        with pytest.raises(StorageError):
            service.import_file(BytesIO(MP4), REF, name="another.mp4")
        with pytest.raises(MediaTransferError, match="no existing library"):
            import_media(db, target, manifest)
    fake = HAFixture()
    fake.media = "media-source://media_source/local/family_cinema/" + item.relative_path
    service = PlaybackService(factory, library, fake.adapter())
    cast = asyncio.run(service.start(item.id, CAST, registry_id="cast-registry"))
    assert cast.status == "starting" and cast.item_id == item.id
    assert marker.read_bytes() == original_marker and path.read_bytes() == MP4


@pytest.mark.parametrize("change", ["missing", "different_inode", "in_place", "symlink", "extra_link", "marker", "digest"])
def test_unverifiable_references_block_entire_library(playback, destination, settings, change):
    _, _, item, source_factory, source_library = playback
    other, target_factory = destination
    with source_factory() as db:
        source_library(db).import_file(BytesIO(MP4), REF, name="second.mp4")
        manifest = export_media(db, settings)
    path = settings.media_root / item.relative_path
    if change == "missing":
        path.unlink()
    elif change == "different_inode":
        path.rename(path.with_suffix(".old"))
        path.write_bytes(MP4)
        path.chmod(0o600)
    elif change == "in_place":
        path.write_bytes(b"x" * len(MP4))
    elif change == "symlink":
        path.rename(path.with_suffix(".old"))
        path.symlink_to(path.with_suffix(".old"))
    elif change == "extra_link":
        os.link(path, path.with_suffix(".link"))
    elif change == "marker":
        (settings.media_root / OWNER_MARKER).write_bytes(b"unverified")
    elif change == "digest":
        manifest.items[-1].sha256 = "0" * 64
    with target_factory() as db:
        for operation in (validate_media, import_media):
            with pytest.raises(MediaTransferError, match="could not be verified"):
                operation(db, other, manifest)
        assert not db.scalars(select(LibraryRecord)).all()
        assert db.get(SettingRecord, "storage_owner") is None


def test_later_file_change_is_unavailable_and_retention_never_removes_reference(playback, destination, settings):
    _, _, item, source_factory, _ = playback
    target, factory = destination
    with source_factory() as db:
        manifest = export_media(db, settings)
    def library(db):
        return LibraryService(db, storage_from_settings(db, target))
    with factory() as db:
        import_media(db, target, manifest)
        db.commit()
        patch_public_settings(db, SettingsPatch(retention_kind="age", retention_days=1, retention_grace_seconds=0))
    now = datetime.now(UTC) + timedelta(days=5)
    assert RetentionService(factory, library).run(now).deleted == []
    path = settings.media_root / item.relative_path
    assert path.read_bytes() == MP4
    path.write_bytes(b"x" * item.size)
    fake = HAFixture()
    service = PlaybackService(factory, library, fake.adapter())
    with factory() as db:
        assert library(db).get_item(item.id).state == "unavailable"
        with pytest.raises(MediaTransferError):
            export_media(db, target)
    with pytest.raises(PlaybackError):
        asyncio.run(service.start(item.id, CAST, registry_id="cast-registry"))
    assert not any(call[0] == "POST" for call in fake.calls)


def test_active_session_blocks_export(playback, settings):
    service, _, item, factory, _ = playback
    asyncio.run(service.start(item.id, CAST, registry_id="cast-registry"))
    with factory() as db, pytest.raises(MediaTransferError, match="Finish active playback"):
        export_media(db, settings)


def test_destination_with_cloned_storage_owner_cannot_import(playback, destination, settings):
    _, _, _, factory, _ = playback
    other, target_factory = destination
    with factory() as db:
        manifest = export_media(db, settings)
        owner = db.get(SettingRecord, "storage_owner").value
    with target_factory() as db:
        db.add(SettingRecord(name="storage_owner", value=owner))
        db.commit()
        with pytest.raises(MediaTransferError):
            validate_media(db, other, manifest)
        assert not db.scalars(select(LibraryRecord)).all()


def test_destination_uses_separate_writable_mount_and_can_play_reference(playback, destination, settings, monkeypatch):
    _, _, item, factory, _ = playback
    other, target_factory = destination
    mount = settings.media_root.parent
    second = mount / "Movies"
    second.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: path in (mount, second))
    with factory() as db:
        manifest = export_media(db, settings)
    with target_factory() as db:
        import_media(db, other, manifest)
        db.commit()
        patch_public_settings(db, SettingsPatch(storage_selection="Movies/family_cinema"))
        library = LibraryService(db, storage_from_settings(db, other))
        new = library.import_file(BytesIO(MP4), REF, name="new.mp4")
        assert new.root_id != item.root_id and not new.read_only
        assert all(row.state == "ready" for row in library.list_items())
        original, media_id, _, _ = PlaybackService._ready(library, item.id)
        assert original.read_only and media_id == "media-source://media_source/local/family_cinema/" + item.relative_path
        assert library.delete([new.id], confirmed=True).deleted == [new.id]


def test_one_mount_settings_choice_import_and_cast(playback, destination, settings):
    _, _, original, factory, _ = playback
    target, target_factory = destination
    with factory() as db:
        manifest = export_media(db, settings)
    with target_factory() as db:
        import_media(db, target, manifest)
        db.commit()
    read_only_path = settings.media_root / original.relative_path
    original_marker = (settings.media_root / OWNER_MARKER).read_bytes()
    fake = HAFixture()
    with TestClient(create_app(target, ha_adapter=fake.adapter())) as client:
        assert client.get("/api/settings").json()["storage_selection"] == "family_cinema"
        assert "family_cinema_store" in client.get("/api/storage").json()["available_roots"]
        assert not (settings.media_root.parent / "family_cinema_store").exists()
        response = client.patch("/api/settings", json={"storage_selection": "family_cinema_store"})
        assert response.is_success, response.text
        upload = client.post("/api/library/import", content=MP4, params={
            "operation_id": "e" * 32, "name": "new.mp4", "ref": REF.model_dump_json()
        }, headers={"Content-Type": "application/octet-stream"})
        assert upload.status_code == 201, upload.text
        saved = upload.json()
        assert not saved["read_only"] and saved["root_id"] != original.root_id
        states = {r["id"]: r["state"] for r in client.get("/api/library").json()}
        assert states == {original.id: "ready", saved["id"]: "ready"}
        fake.media = "media-source://media_source/local/family_cinema_store/" + saved["relative_path"]
        result = client.post("/api/playback/start", json={
            "item_id": saved["id"], "receiver_id": CAST, "registry_id": "cast-registry",
        })
        assert result.is_success and result.json()["item_id"] == saved["id"]
    assert read_only_path.read_bytes() == MP4
    assert (settings.media_root / OWNER_MARKER).read_bytes() == original_marker
