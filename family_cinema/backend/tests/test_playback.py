import asyncio
from io import BytesIO
from types import SimpleNamespace
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from family_cinema.db import create_database, migrate, make_session_factory
from family_cinema.ha import PlayerState
from family_cinema.main import create_app
from family_cinema.models import TitleRef, DownloadJobRecord, CastSessionRecord
from family_cinema.library import LibraryService, storage_from_settings
from family_cinema.playback import PlaybackService, PlaybackError
from test_ha import HAFixture, CAST, state

REF = TitleRef(kind='movie', tmdb_id=7)
MP4 = b'\x00\x00\x00\x18ftypisom\x00\x00\x00\x00isommp42'


@pytest.fixture
def playback(settings, monkeypatch):
    media = settings.media_root.parent
    media.mkdir()
    monkeypatch.setattr('family_cinema.storage.is_media_mount', lambda path,fd=None: path==media)
    monkeypatch.setattr('family_cinema.storage.disk_usage', lambda fd: SimpleNamespace(total=100*1024**3,free=50*1024**3))
    engine = create_database(settings.data_dir)
    migrate(engine)
    factory = make_session_factory(engine)
    def library(session):
        return LibraryService(session, storage_from_settings(session, settings),
                              current_storage=lambda:storage_from_settings(session,settings), is_active=service.is_active)
    fake = HAFixture()
    service = PlaybackService(factory, library, fake.adapter())
    with factory() as session:
        item = library(session).import_file(BytesIO(MP4),REF,name='movie.mp4')
        fake.media = 'media-source://media_source/local/family_cinema/'+item.relative_path
    yield service, fake, item, factory, library
    engine.dispose()


def test_start_pins_exact_item_and_only_correlated_events_update(playback):
    async def run():
        service,fake,item,factory,library = playback
        cast = await service.start(item.id,CAST, registry_id='cast-registry')
        assert cast.item_id == item.id and cast.receiver_id == CAST and cast.status == 'starting'
        with factory() as session:
            assert item.id in library(session).delete([item.id],confirmed=True).blocked
        assert service.is_active(item.id)
        with pytest.raises(PlaybackError):
            await service.start(item.id,CAST, registry_id='cast-registry')
        fake.states[0]=state(status='playing',content=fake.media,media_duration=100,media_position=12)
        await service.observe(PlayerState.from_ha(fake.states[0], 'cast-registry'))
        assert service.get(cast.id).status == 'playing'
        assert service.get(cast.id).position == 12
        fake.states[0]=state(status='playing',content='http://outside.test/movie.mp4',media_duration=100,media_position=99)
        await service.observe(PlayerState.from_ha(fake.states[0], 'cast-registry'))
        assert service.get(cast.id).status == 'unknown'
        assert service.get(cast.id).position is None
        with pytest.raises(PlaybackError):
            await service.control(cast.id,'pause')
        assert service.is_active(item.id)
    asyncio.run(run())


def test_missing_invalid_replaced_job_and_waiting_fallback(playback):
    async def run():
        service,fake,item,factory,library = playback
        with pytest.raises(PlaybackError):
            await service.start('b'*32,CAST, registry_id='cast-registry')
        with pytest.raises(PlaybackError):
            await service.start(item.id,'media_player.other')
        job_id='c'*32
        with factory() as session:
            row=DownloadJobRecord(id=job_id,ref_json=REF.model_dump_json(),source_id='fixture',intent='watch_now',
                status='running',received_bytes=1,expected_bytes=10,root_id=item.root_id,name='movie.mp4',mime='video/mp4',
                created_at=datetime.now(UTC).replace(tzinfo=None))
            session.add(row); session.commit()
        waiting=await service.start_job(job_id,CAST, registry_id='cast-registry')
        assert waiting.status=='waiting' and waiting.item_id is None and waiting.reason
        assert not any(c[0]=='POST' for c in fake.calls)
        with factory() as session:
            row=session.get(DownloadJobRecord,job_id); row.status='cancelled'; session.commit()
        with pytest.raises(PlaybackError):
            await service.start_job(job_id,CAST, registry_id='cast-registry')
        with factory() as session:
            row=session.get(DownloadJobRecord,job_id); row.status='completed'; row.library_item_id=item.id; session.commit()
        cast=await service.start_job(job_id,CAST, registry_id='cast-registry')
        assert cast.item_id==item.id and cast.job_id==job_id
    asyncio.run(run())


def test_restart_marks_unknown_and_keeps_deletion_pin(playback):
    async def run():
        service,fake,item,factory,library = playback
        cast=await service.start(item.id,CAST, registry_id='cast-registry')
        new=PlaybackService(factory,library,fake.adapter())
        new.recover()
        assert new.get(cast.id).status=='unknown' and new.is_active(item.id)
        assert len([c for c in fake.calls if c[0]=='POST'])==1
    asyncio.run(run())


def test_api_receiver_and_playback_validation(settings):
    fake=HAFixture()
    with TestClient(create_app(settings,ha_adapter=fake.adapter())) as client:
        result=client.get('/api/receivers')
        assert result.status_code==200 and [r['entity_id'] for r in result.json()]==[CAST]
        assert 'fixture-token' not in result.text
        assert client.post('/api/playback/start',json={'item_id':'a'*32,'receiver_id':CAST}).status_code==409
        assert client.post('/api/playback/start',json={'item_id':'a'*32,'receiver_id':CAST,'url':'http://x'}).status_code==422
        assert client.post('/api/playback/'+'a'*32+'/control',json={'action':'turn_off'}).status_code==422


def test_interim_idle_and_ordered_terminal_observations(playback):
    from dataclasses import replace
    async def run():
        service,fake,item,factory,library = playback
        cast=await service.start(item.id,CAST, registry_id='cast-registry')
        interim=PlayerState.from_ha(state(status='idle'),'cast-registry')
        await service.observe(interim)
        assert service.get(cast.id).status == 'starting'
        play=PlayerState.from_ha(state(status='playing',content=fake.media,media_duration=100,media_position=25),'cast-registry')
        await service.observe(play)
        await service.observe(interim)  # stale buffered event must not override a newer state
        assert service.get(cast.id).status=='playing'
        end=replace(PlayerState.from_ha(state(status='idle'),'cast-registry'),previous_state='playing',previous_media_id=fake.media)
        observed=await service.observe(end)
        assert observed.status=='ended' and observed.position is None
        assert not service.is_active(item.id)
        with factory() as session:
            assert library(session).delete([item.id],confirmed=True).deleted==[item.id]
    asyncio.run(run())


def test_invalid_container_and_file_replacement_not_sent(playback):
    async def run():
        service,fake,item,factory,library=playback
        with factory() as session:
            bad=library(session).import_file(BytesIO(b'not a video'),REF,name='bad.mp4')
            fake.media='media-source://media_source/local/family_cinema/'+bad.relative_path
        with pytest.raises(PlaybackError,match='format|container'):
            await service.start(bad.id,CAST, registry_id='cast-registry')
        with factory() as session:
            bad=library(session).import_file(BytesIO(b'owned fixture'),REF,name='unsupported.mkv')
            fake.media='media-source://media_source/local/family_cinema/'+bad.relative_path
        with pytest.raises(PlaybackError):
            await service.start(bad.id,CAST, registry_id='cast-registry')
        with factory() as session:
            path=library(session).storage.resolve(item.relative_path)
            path.rename(path.with_name('old.mp4'));path.write_bytes(b'owned fixture')
        with pytest.raises(PlaybackError):
            await service.start(item.id,CAST, registry_id='cast-registry')
        assert not [c for c in fake.calls if c[0]=='POST']
    asyncio.run(run())


def test_deletion_wins_before_pin_and_uncertain_send_retains_pin(playback):
    from family_cinema.ha import HACommandUncertain
    async def run():
        service,fake,item,factory,library=playback
        original=service.ha.verify_media
        async def verify(*args,**kwargs):
            origins=await original(*args,**kwargs)
            with factory() as session:
                assert library(session).delete([item.id],confirmed=True).deleted==[item.id]
            return origins
        service.ha.verify_media=verify
        with pytest.raises(PlaybackError):
            await service.start(item.id,CAST, registry_id='cast-registry')
        assert not [c for c in fake.calls if c[0]=='POST']
        with factory() as session:
            fresh=library(session).import_file(BytesIO(MP4),REF,name='new.mp4')
        fake.media='media-source://media_source/local/family_cinema/'+fresh.relative_path
        service.ha.verify_media=original
        async def command(*args,**kwargs):
            with factory() as session:
                assert fresh.id in library(session).delete([fresh.id],confirmed=True).blocked
            raise HACommandUncertain('uncertain')
        service.ha.play_media=command
        session=await service.start(fresh.id,CAST, registry_id='cast-registry')
        assert session.status=='unknown' and service.is_active(fresh.id)
    asyncio.run(run())


def test_unknown_can_release_pin_only_after_observed_departure_without_claiming_completion(playback):
    from dataclasses import replace
    async def run():
        service,fake,item,factory,library=playback
        cast=await service.start(item.id,CAST, registry_id='cast-registry')
        fake.states[0]=state(status='playing',content=fake.media,media_duration=90,media_position=4)
        await service.observe(PlayerState.from_ha(fake.states[0],'cast-registry'))
        await service.observe(PlayerState(None))
        assert service.get(cast.id).status=='unknown' and service.is_active(item.id)
        # Explicit stop only executes if the current receiver still reports
        # this exact media; missing/stale identity remains untrusted.
        await service.control(cast.id,'stop')
        assert service.is_active(item.id)
        idle=replace(PlayerState.from_ha(state(status='idle'),'cast-registry'),previous_state='playing',previous_media_id=fake.media)
        await service.observe(idle)
        assert service.get(cast.id).status=='unknown' and not service.is_active(item.id)
        assert not service.get(cast.id).active
    asyncio.run(run())


def test_waiting_session_identity_reused_and_active_list(playback):
    async def run():
        service,fake,item,factory,library=playback
        job_id='d'*32
        with factory() as session:
            session.add(DownloadJobRecord(id=job_id,ref_json=REF.model_dump_json(),source_id='fixture',intent='watch_now',
                status='running',received_bytes=1,expected_bytes=10,root_id=item.root_id,name='movie.mp4',mime='video/mp4',
                created_at=datetime.now(UTC).replace(tzinfo=None)))
            session.commit()
        waiting=await service.start_job(job_id,CAST, registry_id='cast-registry')
        with factory() as session:
            row=session.get(DownloadJobRecord,job_id);row.status='completed';row.library_item_id=item.id;session.commit()
        active=await service.start_job(job_id,CAST, registry_id='cast-registry')
        assert active.id==waiting.id and active.active
        assert [s.id for s in service.list_sessions()]==[active.id]
    asyncio.run(run())


def test_waiting_job_registry_replacement_refuses_dispatch(playback):
    async def run():
        service,fake,item,factory,library=playback
        job_id='e'*32
        with factory() as session:
            session.add(DownloadJobRecord(id=job_id,ref_json=REF.model_dump_json(),source_id='fixture',intent='watch_now',
                status='running',received_bytes=1,expected_bytes=item.size,root_id=item.root_id,name='movie.mp4',mime='video/mp4',
                created_at=datetime.now(UTC).replace(tzinfo=None)))
            session.commit()
        waiting=await service.start_job(job_id,CAST, registry_id='cast-registry')
        with factory() as session:
            row=session.get(DownloadJobRecord,job_id);row.status='completed';row.library_item_id=item.id;session.commit()
        fake.rows[0]['id']='replacement-registry'
        with pytest.raises(PlaybackError,match='identity changed'):
            await service.start_job(job_id,CAST, registry_id='cast-registry')
        assert service.get(waiting.id).status=='failed'
        assert not [c for c in fake.calls if c[0]=='POST']
        assert not service.is_active(item.id)
    asyncio.run(run())


def test_unknown_watermark_never_regresses_or_releases_on_stale_events(playback):
    from dataclasses import replace
    from datetime import timedelta
    async def run():
        service,fake,item,factory,library=playback
        cast=await service.start(item.id,CAST, registry_id='cast-registry')
        start=datetime.now(UTC)
        play=replace(PlayerState.from_ha(state(status='playing',content=fake.media,media_duration=100,media_position=20),'cast-registry'),updated_at=start)
        await service.observe(play)
        await service.observe(PlayerState(CAST,'cast-registry')) # missing timestamp loses continuity but not watermark
        assert service.get(cast.id).observed_at==start.replace(tzinfo=None)
        after=replace(play,updated_at=start+timedelta(seconds=10))
        await service.observe(after)
        assert service.get(cast.id).observed_at==after.updated_at.replace(tzinfo=None)
        departure=replace(PlayerState.from_ha(state(status='idle'),'cast-registry'),previous_state='playing',previous_media_id=fake.media,
                          updated_at=start+timedelta(seconds=5))
        await service.observe(departure)
        await service.observe(replace(departure,updated_at=None))
        assert service.is_active(item.id) and service.get(cast.id).status=='unknown'
        await service.observe(replace(departure,updated_at=start+timedelta(seconds=11)))
        assert not service.is_active(item.id) and service.get(cast.id).status=='unknown'
    asyncio.run(run())


def test_other_receiver_observations_and_controls_during_suspended_proof(playback):
    from test_ha import OTHER
    async def run():
        service,fake,item,factory,library=playback
        first=await service.start(item.id,CAST, registry_id='cast-registry')
        fake.states[0]=state(status='playing',content=fake.media,media_duration=100,media_position=10)
        await service.observe(PlayerState.from_ha(fake.states[0],'cast-registry'))
        fake.rows[1].update(platform='cast',id='second-registry')
        entered=asyncio.Event();release=asyncio.Event()
        original=service.ha.verify_media
        async def verify(receiver,*args,**kwargs):
            if receiver==OTHER:
                entered.set()
                await release.wait()
            return await original(receiver,*args,**kwargs)
        service.ha.verify_media=verify
        pending=asyncio.create_task(service.start(item.id,OTHER, registry_id='second-registry'))
        try:
            await asyncio.wait_for(entered.wait(),2)
            await asyncio.wait_for(service.control(first.id,'pause'),1)
            fake.states[0]=state(status='paused',content=fake.media,media_duration=100,media_position=11)
            observed=await asyncio.wait_for(service.observe(PlayerState.from_ha(fake.states[0],'cast-registry')),1)
            assert observed.status=='paused' and not pending.done()
            with pytest.raises(PlaybackError):
                await asyncio.wait_for(service.start(item.id,OTHER, registry_id='second-registry'),1)
        finally:
            release.set()
            second=await pending
        assert second.receiver_id==OTHER and second.active
        assert len([c for c in fake.calls if c[0]=='POST' and c[1].endswith('/play_media')])==2
    asyncio.run(run())

def test_explicit_recovery_after_missed_departure_keeps_watch_unknown(playback):
    from family_cinema.progress import ProgressService, HOUSEHOLD
    from family_cinema.settings import SettingsPatch, patch_public_settings
    from family_cinema.retention import RetentionService
    from datetime import timedelta
    async def run():
        service, fake, item, factory, library = playback
        cast = await service.start(item.id, CAST, registry_id='cast-registry')
        fake.states[0] = state(status='idle')
        new = PlaybackService(factory, library, fake.adapter())
        new.recover()
        for raw, registry in [(state(status='paused',content=fake.media),'cast-registry'),
                              (state(status='idle',content=fake.media),'cast-registry'),
                              (state(status='idle'),'replacement'),
                              (state(status='unavailable'),'cast-registry')]:
            fake.states[0], fake.rows[0]['id'] = raw, registry
            with pytest.raises(PlaybackError):
                await new.release_idle(cast.id)
            assert new.is_active(item.id)
        fake.states[0], fake.rows[0]['id'] = state(status='idle'), 'cast-registry'
        await new.observe(PlayerState.from_ha(fake.states[0], 'cast-registry'))
        released = await new.release_idle(cast.id)
        assert released.status == 'unknown' and not released.active
        with factory() as db:
            assert ProgressService(db).get(HOUSEHOLD, REF).status == 'unknown'
            patch_public_settings(db, SettingsPatch(retention_kind='age', retention_days=1))
        assert RetentionService(factory, library).candidates(datetime.now(UTC) + timedelta(days=2)) == []
        assert len([c for c in fake.calls if c[0]=='POST']) == 1
        assert (await new.start(item.id, CAST, registry_id='cast-registry')).active
    asyncio.run(run())


def test_selected_registry_reassigned_before_start_sends_no_command(settings, playback):
    _, fake, item, factory, _ = playback
    job_id = 'a'*32
    with factory() as db:
        db.add(DownloadJobRecord(id=job_id, ref_json=REF.model_dump_json(), source_id='fixture',
            intent='save_for_later', status='completed', received_bytes=item.size, expected_bytes=item.size,
            library_item_id=item.id, root_id=item.root_id, name=item.name, mime='video/mp4',
            created_at=datetime.now(UTC).replace(tzinfo=None)))
        db.commit()
    with TestClient(create_app(settings,ha_adapter=fake.adapter())) as client:
        selected, = client.get('/api/receivers').json()
        pair = {key:selected[key] for key in ('entity_id','registry_id')}
        assert client.patch('/api/settings',json={'preferred_receiver':pair}).status_code == 200
        fake.rows[0]['id'] = 'reassigned'
        assert client.patch('/api/settings',json={'preferred_receiver':pair}).status_code == 409
        for body in ({'receiver_id':CAST,'registry_id':pair['registry_id']}, {}):
            response = client.post('/api/playback/start',json={'item_id':item.id,**body})
            assert response.status_code == 409 and 'identity' in response.json()['detail']
            response = client.post(f'/api/playback/jobs/{job_id}/start',json=body)
            assert response.status_code == 409 and 'identity' in response.json()['detail']
        assert not [c for c in fake.calls if c[0]=='POST']
