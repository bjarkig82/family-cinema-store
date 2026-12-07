import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from io import BytesIO

from family_cinema.progress import ProgressService
from family_cinema.retention import RetentionService
from family_cinema.settings import SettingsPatch, patch_public_settings
from family_cinema.models import TitleRef, DownloadJobRecord
from test_playback import playback, REF, MP4
from test_progress import observed
from test_ha import CAST, state
from family_cinema.ha import PlayerState


def test_default_keeps_and_opt_in_watched_grace(playback):
    service, fake, item, factory, library = playback
    cleanup = RetentionService(factory, library)
    with factory() as db:
        ProgressService(db).manual_mark('household', REF, True)
    later = datetime.now(UTC) + timedelta(days=2)
    assert cleanup.run(later).deleted == []
    with factory() as db:
        patch_public_settings(db, SettingsPatch(retention_kind='watched', retention_grace_seconds=86400))
    assert cleanup.candidates(datetime.now(UTC)) == []
    assert [row.id for row in cleanup.candidates(later)] == [item.id]
    assert cleanup.run(later).deleted == [item.id]


def test_active_protected_and_unknown_excluded(playback):
    async def run():
        service, fake, item, factory, library = playback
        cleanup = RetentionService(factory, library)
        with factory() as db:
            patch_public_settings(db, SettingsPatch(retention_kind='age', retention_days=1))
            ProgressService(db).manual_mark('household', REF, True)
            other = library(db).import_file(BytesIO(MP4), TitleRef(kind='movie',tmdb_id=11), name='other.mp4')
            library(db).set_protected(other.id, True)
            library(db).set_protected(item.id, True)
        later = datetime.now(UTC) + timedelta(days=2)
        assert cleanup.candidates(later) == []
        with factory() as db:
            library(db).set_protected(item.id, False)
        await service.start(item.id, CAST, registry_id='cast-registry')
        assert cleanup.candidates(later) == []
        assert cleanup.run(later).deleted == []
    asyncio.run(run())


def test_temporary_only_after_reliable_departure_and_grace(playback):
    async def run():
        service, fake, item, factory, library = playback
        cleanup = RetentionService(factory, library)
        with factory() as db:
            patch_public_settings(db, SettingsPatch(retention_grace_seconds=60))
            db.add(DownloadJobRecord(id='a'*32,ref_json=REF.model_dump_json(),source_id='fixture',intent='watch_now',
                status='completed',received_bytes=item.size,expected_bytes=item.size,library_item_id=item.id,root_id=item.root_id,
                name=item.name,mime='video/mp4',created_at=datetime.now(UTC).replace(tzinfo=None)))
            db.commit()
        cast = await service.start(item.id, CAST, registry_id='cast-registry')
        await service.observe(observed(fake, 95, status='paused'))
        later = datetime.now(UTC) + timedelta(minutes=2)
        assert cleanup.candidates(later) == []
        await service.observe(replace(PlayerState.from_ha(state(status='idle'),'cast-registry'),
                                      previous_state='paused',previous_media_id=fake.media))
        assert service.get(cast.id).status == 'ended'
        assert cleanup.candidates(datetime.now(UTC)) == []
        assert cleanup.run(later).deleted == [item.id]
    asyncio.run(run())


def test_age_low_space_and_missing_root(playback, monkeypatch):
    from types import SimpleNamespace
    service, fake, item, factory, library = playback
    second_ref = TitleRef(kind='movie', tmdb_id=17)
    with factory() as db:
        second = library(db).import_file(BytesIO(MP4), second_ref, name='second.mp4')
        ProgressService(db).manual_mark('household', REF, True)
        ProgressService(db).manual_mark('household', second_ref, True)
        patch_public_settings(db, SettingsPatch(retention_kind='low_space', retention_grace_seconds=0,
            storage_warning_pct=20, storage_reserve_pct=0, storage_reserve_bytes=0))
    cleanup = RetentionService(factory, library)
    monkeypatch.setattr('family_cinema.storage.disk_usage', lambda fd: SimpleNamespace(total=1000,free=199))
    # Enough to recover one byte, oldest watched first, never the entire library.
    now = datetime.now(UTC)
    assert [x.id for x in cleanup.candidates(now)] == [item.id]
    assert cleanup.run(now).deleted == [item.id]
    with factory() as db:
        patch_public_settings(db, SettingsPatch(retention_kind='age', retention_days=1))
        ProgressService(db).manual_mark('household', second_ref, False)
    later = now + timedelta(days=2)
    assert [x.id for x in cleanup.candidates(later)] == [second.id]
    monkeypatch.setattr('family_cinema.storage.is_media_mount', lambda *args: False)
    assert cleanup.run(later).deleted == []


def test_unknown_departure_and_partial_must_not_expire_temporary(playback):
    async def run():
        service, fake, item, factory, library = playback
        cleanup = RetentionService(factory, library)
        with factory() as db:
            patch_public_settings(db, SettingsPatch(retention_kind='watched', retention_grace_seconds=0))
            db.add(DownloadJobRecord(id='d'*32,ref_json=REF.model_dump_json(),source_id='fixture',intent='watch_now',
                status='completed',received_bytes=item.size,expected_bytes=item.size,library_item_id=item.id,root_id=item.root_id,
                name=item.name,mime='video/mp4',created_at=datetime.now(UTC).replace(tzinfo=None)))
            db.commit()
        cast = await service.start(item.id, CAST, registry_id='cast-registry')
        await service.observe(observed(fake, 97))
        await service.observe(PlayerState(None))
        await service.observe(replace(PlayerState.from_ha(state(status='idle'),'cast-registry'),
                                      previous_state='playing',previous_media_id=fake.media))
        assert service.get(cast.id).status == 'unknown'
        assert cleanup.run(datetime.now(UTC)).deleted == []
    asyncio.run(run())


def test_preview_read_only_pending_intent_and_recheck_after_policy_change(playback, monkeypatch):
    from family_cinema.library import LibraryService
    from family_cinema.models import LibraryRecord
    from sqlalchemy.exc import SQLAlchemyError
    _, _, item, factory, library = playback
    cleanup = RetentionService(factory, library)
    with factory() as db:
        ProgressService(db).manual_mark('household', REF, True)
        patch_public_settings(db, SettingsPatch(retention_kind='watched', retention_grace_seconds=0))
    original = LibraryService._remove_record
    monkeypatch.setattr(LibraryService, '_remove_record', lambda *args: (_ for _ in ()).throw(SQLAlchemyError('fixture outage')))
    assert item.id in cleanup.run(datetime.now(UTC)).blocked
    monkeypatch.setattr(LibraryService, '_remove_record', original)
    with factory() as db:
        path = library(db).storage.resolve(item.relative_path)
        assert path.exists()
        patch_public_settings(db, SettingsPatch(retention_kind='keep'))
    assert cleanup.candidates(datetime.now(UTC)) == []
    assert path.exists()
    with factory() as db:
        assert library(db).get_item(item.id) is not None
        assert path.exists()


def test_age_includes_old_never_played_permanent_but_not_unknown_watch_now(playback):
    _,_,item,factory,library = playback
    cleanup = RetentionService(factory,library)
    with factory() as db:
        temp = library(db).import_file(BytesIO(MP4),TitleRef(kind='movie',tmdb_id=23),name='temp.mp4')
        db.add(DownloadJobRecord(id='e'*32,ref_json=temp.ref.model_dump_json(),source_id='fixture',intent='watch_now',
            status='completed',received_bytes=temp.size,expected_bytes=temp.size,library_item_id=temp.id,root_id=temp.root_id,
            name=temp.name,mime='video/mp4',created_at=datetime.now(UTC).replace(tzinfo=None)))
        patch_public_settings(db, SettingsPatch(retention_kind='age',retention_days=1))
    later = datetime.now(UTC)+timedelta(days=2)
    assert [x.id for x in cleanup.candidates(later)] == [item.id]
    with factory() as db:
        patch_public_settings(db,SettingsPatch(retention_kind='watched',retention_grace_seconds=0))
    assert cleanup.candidates(later) == []


def test_overlapping_temporary_sessions_use_last_terminal_departure_and_block_ambiguity(playback):
    from family_cinema.models import CastSessionRecord
    _,_,item,factory,library = playback
    cleanup = RetentionService(factory,library)
    t = datetime.now(UTC).replace(tzinfo=None)
    with factory() as db:
        patch_public_settings(db,SettingsPatch(retention_grace_seconds=60))
        db.add(DownloadJobRecord(id='f'*32,ref_json=item.ref.model_dump_json(),source_id='fixture',intent='watch_now',
            status='completed',received_bytes=item.size,expected_bytes=item.size,library_item_id=item.id,root_id=item.root_id,
            name=item.name,mime='video/mp4',created_at=t))
        def terminal(id, receiver, started, ended):
            return CastSessionRecord(id=id,item_id=item.id,receiver_id=receiver,registry_id=receiver,
                ref_json=item.ref.model_dump_json(),media_id='fixture',origins_json='[]',active=False,
                status='ended',watch_status='watched',created_at=started,started_at=started,updated_at=ended,observed_at=ended,
                position_observed_at=ended-timedelta(seconds=1))
        db.add(terminal('1'*32,CAST,t,t+timedelta(seconds=120)))
        db.add(terminal('2'*32,'media_player.other',t+timedelta(seconds=10),t+timedelta(seconds=30)))
        db.commit()
        ProgressService(db).manual_mark('household',item.ref,True)
    assert cleanup.candidates(t+timedelta(seconds=100)) == []
    assert [x.id for x in cleanup.candidates(t+timedelta(seconds=181))] == [item.id]
    with factory() as db:
        latest = db.get(CastSessionRecord,'1'*32)
        latest.watch_status = 'partial'
        db.commit()
    assert cleanup.candidates(t+timedelta(seconds=181)) == []
    with factory() as db:
        latest = db.get(CastSessionRecord,'1'*32)
        latest.status='unknown'
        latest.watch_status='watched'
        db.commit()
    assert cleanup.candidates(t+timedelta(seconds=181)) == []
