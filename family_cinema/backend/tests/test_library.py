from io import BytesIO
from uuid import uuid4
from pathlib import Path
from types import SimpleNamespace

import pytest

from family_cinema.library import LibraryService, LibraryError
from family_cinema.models import TitleRef, EpisodeRef
from family_cinema.storage import StorageManager
from family_cinema.db import create_database, make_session_factory, migrate

REF = TitleRef(kind="movie", tmdb_id=7)
EPISODE = EpisodeRef(series=TitleRef(kind="tv", tmdb_id=9), season=0, episode=1)
GIB = 1024**3


@pytest.fixture
def library(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: path == media)
    capacity = SimpleNamespace(total=100*GIB, free=50*GIB)
    engine = create_database(tmp_path / "data")
    migrate(engine)
    factory = make_session_factory(engine)
    with factory() as session:
        storage = StorageManager(media, usage=lambda fd: capacity)
        storage.bind()
        yield LibraryService(session, storage), media, capacity
    engine.dispose()


def test_import_persist_confirm_and_protection(library):
    service, media, _ = library
    unrelated = media / "family_cinema" / "unrelated.mp4"
    unrelated.write_bytes(b"mine")
    item = service.import_file(BytesIO(b"owned media"), REF, name="movie.mp4", expected_size=11)
    assert item.size == 11 and item.ref == REF and item.state == "ready"
    assert service.storage.resolve(item.relative_path).read_bytes() == b"owned media"
    assert service.list_items() == [item]
    assert service.storage.status().managed == 11
    with pytest.raises(LibraryError):
        service.delete([item.id], confirmed=False)
    service.set_protected(item.id, True)
    assert item.id in service.delete([item.id], confirmed=True).blocked
    service.set_protected(item.id, False)
    service.is_active = lambda item_id: item_id == item.id
    assert item.id in service.delete([item.id], confirmed=True).blocked
    service.is_active = lambda _: False
    assert service.delete([item.id], confirmed=True).deleted == [item.id]
    assert unrelated.read_bytes() == b"mine"
    assert service.list_items() == []


def test_stale_root_file_replacement_and_interrupted_copy(library):
    service, media, capacity = library
    item = service.import_file(BytesIO(b"123"), EPISODE, name="episode.mkv", expected_size=3)
    path = service.storage.resolve(item.relative_path)
    path.rename(path.with_name("original.mkv"))
    path.write_bytes(b"123")
    assert service.list_items()[0].state == "unavailable"
    assert service.delete([item.id], confirmed=True).blocked
    assert path.read_bytes() == b"123"
    root = media / "family_cinema"
    root.rename(media / "old")
    root.mkdir(mode=0o700)
    assert service.delete([item.id], confirmed=True).blocked
    assert (media / "old" / item.relative_path).exists()
    with pytest.raises(LibraryError):
        service.import_file(BytesIO(b"123"), REF, name="x.mp4", expected_size=4)
    assert list(root.iterdir()) == []
    root.rmdir()
    (media / "old").rename(root)
    stage = service.begin_import(REF, name="x.mp4")
    stage.write(b"123")
    capacity.free = 10*GIB
    with pytest.raises(LibraryError):
        stage.write(b"456")
    stage.abort()
    assert not list(root.glob(".part-*"))


def test_api_upload_and_settings(client, settings, monkeypatch):
    media = settings.media_root.parent
    media.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: path == media)
    monkeypatch.setattr("family_cinema.storage.disk_usage", lambda fd: SimpleNamespace(total=100*GIB, free=50*GIB))
    assert client.patch("/api/settings", json={"media_root": "/etc"}).status_code == 422
    assert client.patch("/api/settings", json={"storage_warning_pct": 25}).status_code == 200
    response = client.post("/api/library/import", params={"operation_id": uuid4().hex, "name": "movie.mp4", "ref": REF.model_dump_json()},
                           content=b"authorized fixture", headers={"Content-Type": "application/octet-stream"})
    assert response.status_code == 201, response.text
    item = response.json()
    assert client.get("/api/library").json() == [item]
    assert client.get("/api/storage").json()["managed"] == len(b"authorized fixture")
    assert client.post("/api/library/delete", json={"ids":[item["id"]], "confirmed":False}).status_code == 409
    assert client.patch("/api/library/"+item["id"], json={"protected": True}).status_code == 200
    assert client.post("/api/library/delete", json={"ids":[item["id"]], "confirmed":True, "items":[{key:item[key] for key in ("id","name","size")}]}).json()["blocked"]


def test_active_imports_reserve_remaining_bytes(library):
    service, _, _ = library
    from family_cinema.storage import StoragePolicy
    service.storage.policy = StoragePolicy(library_cap_bytes=10)
    first = service.begin_import(REF, name="first.mp4", expected_size=8)
    try:
        with pytest.raises(LibraryError):
            service.begin_import(REF, name="second.mp4", expected_size=3)
        first.write(b"1234")
        with pytest.raises(LibraryError):
            service.begin_import(REF, name="second.mp4", expected_size=3)
        second = service.begin_import(REF, name="second.mp4", expected_size=2)
        try:
            second.write(b"ab")
            second.finish()
        finally:
            second.abort()
        first.write(b"5678")
        first.finish()
        assert service.storage.status().managed == 10
    finally:
        first.abort()


def test_switch_mount_preserves_previous_and_reopen(client, settings, monkeypatch):
    from fastapi.testclient import TestClient
    from family_cinema.main import create_app

    media = settings.media_root.parent
    network = media / "network"
    media.mkdir()
    network.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: path in (media, network))
    monkeypatch.setattr("family_cinema.storage.disk_usage", lambda fd: SimpleNamespace(total=100*GIB, free=50*GIB))
    item = client.post("/api/library/import", params={"operation_id": uuid4().hex, "name": "movie.mp4", "ref": REF.model_dump_json()},
                       content=b"fixture", headers={"Content-Type": "application/octet-stream"}).json()
    assert client.patch("/api/settings", json={"storage_selection": "network/family_cinema"}).status_code == 200
    assert client.get("/api/library").json()[0]["state"] == "unavailable"
    assert client.post("/api/library/delete", json={"ids":[item["id"]], "confirmed":True, "items":[{key:item[key] for key in ("id","name","size")}]}).json()["blocked"]
    assert (settings.media_root / item["relative_path"]).read_bytes() == b"fixture"
    assert client.patch("/api/settings", json={"storage_selection":"family_cinema"}).status_code == 200
    with TestClient(create_app(settings)) as restarted:
        assert restarted.get("/api/library").json() == [item]


def test_confirmation_mismatch_rejects_entire_request(client, settings, monkeypatch):
    media = settings.media_root.parent
    media.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: path == media)
    monkeypatch.setattr("family_cinema.storage.disk_usage", lambda fd: SimpleNamespace(total=100*GIB, free=50*GIB))
    item = client.post("/api/library/import", params={"operation_id": uuid4().hex, "name": "movie.mp4", "ref": REF.model_dump_json()},
                       content=b"fixture", headers={"Content-Type": "application/octet-stream"}).json()
    response = client.post("/api/library/delete", json={"ids":[item["id"]], "confirmed":True,
        "items":[{"id":item["id"], "name":"different.mp4", "size":item["size"]}]})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "confirmation_mismatch"
    assert client.get("/api/library").json() == [item]


def test_bound_root_replacement_fails_closed_after_restart(client, settings, monkeypatch):
    from fastapi.testclient import TestClient
    from family_cinema.main import create_app
    media = settings.media_root.parent
    media.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: path == media)
    monkeypatch.setattr("family_cinema.storage.disk_usage", lambda fd: SimpleNamespace(total=100*GIB, free=50*GIB))
    params = {"operation_id": uuid4().hex, "name":"movie.mp4", "ref":REF.model_dump_json()}
    headers = {"Content-Type":"application/octet-stream"}
    assert client.post("/api/library/import", params=params, content=b"fixture", headers=headers).status_code == 201
    settings.media_root.rename(media / "old")
    settings.media_root.mkdir(mode=0o700)
    with TestClient(create_app(settings)) as restarted:
        assert restarted.get("/api/storage").json()["unavailable"]
        assert restarted.post("/api/library/import", params=params | {"operation_id": uuid4().hex}, content=b"fixture", headers=headers).status_code == 409
        assert not list(settings.media_root.iterdir())


def test_finalize_recovers_after_ready_commit_failure(library, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    service, _, _ = library
    stage = service.begin_import(REF, name="fixture.mp4", expected_size=3)
    stage.write(b"abc")
    original_commit = service.session.commit
    failed = False

    def interrupted_commit():
        nonlocal failed
        if not failed and stage.record.state == "ready":
            failed = True
            raise SQLAlchemyError("fixture interrupted index commit")
        original_commit()

    monkeypatch.setattr(service.session, "commit", interrupted_commit)
    try:
        item = stage.finish()
        assert item.id == stage.id and item.state == "ready"
        assert failed
        assert not list(service.storage.root.glob(".part-*"))
        assert service.storage.resolve(item.relative_path).read_bytes() == b"abc"
    finally:
        stage.abort()


def test_delete_retries_after_index_commit_failure(library, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    service, _, _ = library
    item = service.import_file(BytesIO(b"abc"), REF, name="fixture.mp4", expected_size=3)
    path = service.storage.resolve(item.relative_path)
    original_commit = service.session.commit
    failed = False

    def interrupted_commit():
        nonlocal failed
        if not failed and not path.exists():
            failed = True
            raise SQLAlchemyError("fixture interrupted delete commit")
        original_commit()

    monkeypatch.setattr(service.session, "commit", interrupted_commit)
    first = service.delete([item.id], confirmed=True)
    assert failed
    if first.blocked:
        assert service.delete([item.id], confirmed=True).deleted == [item.id]
    else:
        assert first.deleted == [item.id]
    assert not path.exists()
    assert service.list_items() == []


def test_restart_reconciles_persisted_publication_intent(library, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.orm import Session
    service, media, capacity = library
    stage = service.begin_import(REF, name="fixture.mp4", expected_size=3)
    stage.write(b"abc")
    original_commit = service.session.commit

    def failed_ready_commit():
        if stage.record.state == "ready":
            raise SQLAlchemyError("fixture simulated restart")
        original_commit()

    monkeypatch.setattr(service.session, "commit", failed_ready_commit)
    try:
        with pytest.raises(LibraryError):
            stage.finish()
    finally:
        stage.abort()
    with Session(bind=service.session.bind, expire_on_commit=False) as restarted_session:
        storage = StorageManager(media, owner_id=service.storage.owner_id,
            expected_root_id=service.storage.expected_root_id, usage=lambda fd: capacity)
        restarted = LibraryService(restarted_session, storage)
        restarted.reconcile()
        assert restarted.get_item(stage.id).state == "ready"
        assert not list(storage.root.glob(".part-*"))


def test_deletion_retry_idempotent_after_reconciliation(library):
    service, _, _ = library
    from family_cinema.library import DeleteConfirmation
    item = service.import_file(BytesIO(b"abc"), REF, name="fixture.mp4")
    confirmation = [DeleteConfirmation(id=item.id, name=item.name, size=item.size)]
    assert service.delete([item.id], True, confirmation).deleted == [item.id]
    assert service.delete([item.id], True, confirmation).deleted == [item.id]
    assert service.storage.status().managed == 0


def test_staging_directory_fsync_precedes_finalizing_intent(library, monkeypatch):
    import os
    import stat
    service, _, _ = library
    stage = service.begin_import(REF, name="fixture.mp4", expected_size=3)
    stage.write(b"abc")
    sync = os.fsync
    commit = service.session.commit
    events = []

    def tracked_sync(fd):
        events.append("directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        sync(fd)

    def tracked_commit():
        if stage.record.state == "finalizing":
            assert events[:2] == ["file", "directory"]
        commit()

    monkeypatch.setattr("family_cinema.library.os.fsync", tracked_sync)
    monkeypatch.setattr(service.session, "commit", tracked_commit)
    try:
        assert stage.finish().state == "ready"
    finally:
        stage.abort()


def test_pending_upload_returns_operation_and_can_poll(client, settings, monkeypatch):
    media = settings.media_root.parent
    media.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: path == media)
    monkeypatch.setattr("family_cinema.storage.disk_usage", lambda fd: SimpleNamespace(total=100*GIB, free=50*GIB))
    original = LibraryService._publish_record

    def interrupted(self, fd, record):
        raise LibraryError("fixture publication interrupted")

    monkeypatch.setattr(LibraryService, "_publish_record", interrupted)
    response = client.post("/api/library/import", params={"operation_id": uuid4().hex, "name":"movie.mp4","ref":REF.model_dump_json()},
        content=b"fixture", headers={"Content-Type":"application/octet-stream"})
    assert response.status_code == 202, response.text
    pending = response.json()
    assert pending["status"] == "finalizing"
    assert client.get("/api/library/"+pending["id"]).status_code == 202
    monkeypatch.setattr(LibraryService, "_publish_record", original)
    ready = client.get("/api/library/"+pending["id"])
    assert ready.status_code == 200 and ready.json()["state"] == "ready"
    assert [row["id"] for row in client.get("/api/library").json()] == [pending["id"]]


@pytest.mark.parametrize("persisted", [True, False])
def test_indeterminate_first_commit_preserves_operation_id(client, settings, monkeypatch, persisted):
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.orm import Session
    from family_cinema.models import LibraryRecord
    media = settings.media_root.parent
    media.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: path == media)
    monkeypatch.setattr("family_cinema.storage.disk_usage", lambda fd: SimpleNamespace(total=100*GIB, free=50*GIB))
    original_commit, original_get, original_rollback = Session.commit, Session.get, Session.rollback
    original_close = Session.close
    outage = False
    interrupted = False
    observed_id = None

    def lost_ack(session):
        nonlocal outage, interrupted, observed_id
        for row in session.dirty:
            if not interrupted and isinstance(row, LibraryRecord) and row.state == "finalizing":
                observed_id = row.id
                interrupted = True
                if persisted:
                    original_commit(session)
                outage = True
                raise SQLAlchemyError("fixture commit acknowledgement lost")
        original_commit(session)

    def unavailable_get(session, *args, **kwargs):
        if outage:
            raise SQLAlchemyError("fixture database unavailable")
        return original_get(session, *args, **kwargs)

    def unavailable_rollback(session):
        original_rollback(session)
        if outage:
            raise SQLAlchemyError("fixture rollback acknowledgement unavailable")

    def unavailable_close(session):
        original_close(session)
        if outage:
            raise SQLAlchemyError("fixture connection close acknowledgement unavailable")

    monkeypatch.setattr(Session, "commit", lost_ack)
    monkeypatch.setattr(Session, "get", unavailable_get)
    monkeypatch.setattr(Session, "rollback", unavailable_rollback)
    monkeypatch.setattr(Session, "close", unavailable_close)
    params = {"operation_id": uuid4().hex, "name":"movie.mp4", "ref":REF.model_dump_json()}
    headers = {"Content-Type":"application/octet-stream"}
    response = client.post("/api/library/import", params=params, content=b"fixture", headers=headers)
    assert response.status_code == 202, response.text
    pending = response.json()
    assert pending == {"id":observed_id, "status":"uncertain"}
    poll = client.get("/api/library/" + observed_id)
    assert poll.status_code == 202 and poll.json() == pending
    outage = False
    recovered = client.get("/api/library/" + observed_id)
    assert recovered.status_code == 200
    if persisted:
        assert recovered.json()["state"] == "ready"
        assert [item["id"] for item in client.get("/api/library").json()] == [observed_id]
    else:
        assert recovered.json()["status"] == "not_published"
        assert recovered.json()["retryable"] is True
        assert client.get("/api/library/" + observed_id).json()["status"] == "not_published"
        assert client.get("/api/library").json() == []
        retried = client.post("/api/library/import", params=params | {"retry":True}, content=b"fixture", headers=headers)
        assert retried.status_code == 201
        assert [item["id"] for item in client.get("/api/library").json()] == [retried.json()["id"]]
    assert not list(settings.media_root.glob(".part-*"))

def test_orphan_manual_stage_recovers_when_original_root_returns(library):
    import os
    from family_cinema.library import ACTIVE_RESERVATIONS
    service, media, _ = library
    stage = service.begin_import(REF, name="interrupted.mp4", expected_size=7)
    stage.write(b"cut")
    unrelated = service.storage.root / ".part-unindexed"
    unrelated.write_bytes(b"keep")
    service.reconcile()
    assert stage.record.state == "staging"
    os.close(stage.fd)
    ACTIVE_RESERVATIONS.pop(stage.id)
    root = service.storage.root
    root.rename(media / "offline")
    service.reconcile()
    assert stage.record.state == "staging"
    (media / "offline").rename(root)
    service.list_items()
    service.session.refresh(stage.record)
    assert stage.record.state == "aborted"
    assert service.storage.status().managed == 0 and not (root / stage.path).exists()
    assert unrelated.read_bytes() == b"keep"


def test_manual_operation_replay_binds_exact_metadata(client, settings, monkeypatch):
    media = settings.media_root.parent
    media.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: path == media)
    monkeypatch.setattr("family_cinema.storage.disk_usage", lambda fd: SimpleNamespace(total=100*GIB, free=50*GIB))
    ident = "d" * 32
    params = {"operation_id": ident, "name": "original.mp4", "ref": REF.model_dump_json()}
    def post(params, content=b"fixture"):
        return client.post("/api/library/import", params=params, content=content,
                           headers={"Content-Type":"application/octet-stream"})
    original = post(params).json()
    recovered = client.get("/api/library/" + ident)
    assert recovered.status_code == 200 and recovered.json() == original
    assert post(params).json() == original
    for change in ({"name":"other.mp4"}, {"ref":EPISODE.model_dump_json()}):
        assert post(params | change).status_code == 409
    assert post(params, b"longer fixture").status_code == 409
    assert post(params | {"operation_id":"bad"}).status_code == 422
    assert [row["id"] for row in client.get("/api/library").json()] == [ident]
    assert client.get("/api/storage").json()["managed"] == len(b"fixture")


def test_known_cast_containers_explained(library):
    service, _, _ = library
    for name, expected in [("fixture.mkv",False), ("fixture.MP4",True), ("fixture.webm",True)]:
        item = service.import_file(BytesIO(b"synthetic"), REF, name=name)
        assert item.cast_candidate is expected and item.cast_reason

def test_manual_binding_migration_preserves_prior_files_and_requires_receiver_reselection(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text
    from family_cinema.settings import load_public_settings
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    engine = create_database(tmp_path / "data")
    try:
        with engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "0009_progress_evidence")
            conn.execute(text("""INSERT INTO library_items
                (id,root_id,relative_path,name,ref_json,size,protected,state,created_at,file_device,file_inode)
                VALUES (:id,'root','legacy.mp4','legacy.mp4',:ref,7,1,'ready','2025-01-01',1,2)"""),
                {"id":"e"*32,"ref":REF.model_dump_json()})
            conn.execute(text("INSERT INTO app_settings (name,value) VALUES ('public',:value)"),
                         {"value": '{"theme":"dark","preferred_receiver":"media_player.fixture"}'})
            command.upgrade(config, "0010_manual_import")
            assert conn.execute(text("SELECT size,protected,state,manual_expected_size FROM library_items")).one() == (
                7, 1, "ready", None)
            command.upgrade(config, "head")
            command.check(config)
        with make_session_factory(engine)() as db:
            settings = load_public_settings(db)
            assert settings.theme == "dark" and settings.preferred_receiver is None
    finally:
        engine.dispose()


def test_same_manual_id_uploading_and_aborted_are_never_implicitly_replayed(library):
    service, _, _ = library
    ident = "a"*32
    stage = service.begin_manual(ident, REF, "fixture.mp4", 4)
    stage.write(b"ab")
    assert service.begin_manual(ident, REF, "fixture.mp4", 4) == {"id":ident, "status":"uploading"}
    stage.abort()
    result = service.begin_manual(ident, REF, "fixture.mp4", 4)
    assert result["status"] == "not_published" and not result["cleanup_pending"]
    with pytest.raises(LibraryError):
        service.begin_manual(ident, EPISODE, "fixture.mp4", 4, retry=True)
    again = service.begin_manual(ident, REF, "fixture.mp4", 4, retry=True)
    try:
        again.write(b"done")
        assert again.finish().id == ident
    finally:
        again.abort()
    assert service.storage.status().managed == 4
    assert len(service.list_items()) == 1


def test_reconciliation_preserves_replaced_manual_stage_and_unrelated_final(library):
    import os
    from family_cinema.library import ACTIVE_RESERVATIONS
    service, _, _ = library
    stage = service.begin_manual("e"*32, REF, "fixture.mp4", 4)
    stage.write(b"ab")
    os.close(stage.fd)
    ACTIVE_RESERVATIONS.pop(stage.id)
    partial = service.storage.root / stage.path
    partial.rename(partial.with_suffix(".original"))
    partial.write_bytes(b"keep")
    final = service.storage.root / stage.final_path
    final.write_bytes(b"mine")
    service.reconcile()
    assert service.import_status(stage.id)["cleanup_pending"]
    assert partial.read_bytes() == b"keep" and final.read_bytes() == b"mine"
    final.rename(final.with_suffix(".unrelated"))
    assert service.import_status(stage.id)["cleanup_pending"] and partial.read_bytes() == b"keep"

def test_app_startup_reclaims_interrupted_manual_bytes(settings, monkeypatch):
    import os
    from fastapi.testclient import TestClient
    from family_cinema.library import ACTIVE_RESERVATIONS, storage_from_settings
    from family_cinema.main import create_app
    media = settings.media_root.parent
    media.mkdir()
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: path == media)
    monkeypatch.setattr("family_cinema.storage.disk_usage", lambda fd: SimpleNamespace(total=100*GIB, free=50*GIB))
    with TestClient(create_app(settings)) as first:
        with first.app.state.session_factory() as db:
            service = LibraryService(db, storage_from_settings(db, settings))
            stage = service.begin_manual("b"*32, REF, "partial.mp4", 6)
            stage.write(b"part")
            os.close(stage.fd)
            ACTIVE_RESERVATIONS.pop(stage.id)
    with TestClient(create_app(settings)) as restarted:
        assert restarted.get("/api/storage").json()["managed"] == 0
        assert not (settings.media_root / stage.path).exists()
        status = restarted.get("/api/library/" + stage.id, params={"manual":True}).json()
        assert status["status"] == "not_published" and status["same_id_retry"]

def test_invalid_manual_descriptor_identifies_rejected_submission(client):
    ident = "a"*32
    for name, ref, data in [("wrong.txt", REF.model_dump_json(), b"fixture"),
                            ("valid.mp4", '{"kind":"tv","tmdb_id":9}', b"fixture"),
                            ("empty.mp4", REF.model_dump_json(), b"")]:
        rejected = client.post("/api/library/import", params={
            "operation_id":ident, "name":name, "ref":ref, "expected_size":len(data)},
            headers={"content-type":"application/octet-stream"},content=data)
        assert rejected.status_code == 422
        detail = rejected.json()["detail"]
        assert detail["code"] == "invalid_import_descriptor" and detail["id"] == ident
        assert client.get("/api/library/" + ident, params={"manual":True}).json() == {
            "id":ident, "status":"not_received"}
