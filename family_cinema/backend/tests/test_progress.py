import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from family_cinema.ha import HACommandUncertain, PlayerState
from family_cinema.models import EpisodeRef, TitleRef
from family_cinema.progress import ProgressService, same_duration
from family_cinema.settings import SettingsPatch, patch_public_settings
from test_playback import playback, REF
from test_ha import CAST, state


def observed(fake, pos, duration=100, status='playing'):
    fake.states[0] = state(status=status, content=fake.media, media_duration=duration, media_position=pos)
    return PlayerState.from_ha(fake.states[0], 'cast-registry')


def get(factory, ref=REF):
    with factory() as db:
        return ProgressService(db).get('household', ref)


def test_half_idle_and_restart_checkpoint(playback):
    async def run():
        service, fake, item, factory, _ = playback
        cast = await service.start(item.id, CAST, registry_id='cast-registry')
        await service.observe(observed(fake, 50, status='paused'))
        assert get(factory).status == 'partial'
        assert get(factory).position == 50
        await service.observe(replace(PlayerState.from_ha(state(status='idle'), 'cast-registry'),
                                      previous_state='paused', previous_media_id=fake.media))
        assert service.get(cast.id).status == 'ended'
        service.recover()
        assert get(factory).status == 'partial' and get(factory).position == 50
    asyncio.run(run())


def test_exact_threshold_and_sticky_unknown(playback):
    async def run():
        service, fake, item, factory, _ = playback
        await service.start(item.id, CAST, registry_id='cast-registry')
        await service.observe(observed(fake, 50, None))
        assert get(factory).status == 'unknown'
        await service.observe(observed(fake, 94))
        assert get(factory).status == 'partial'
        with factory() as db:
            patch_public_settings(db, SettingsPatch(completion_threshold=90))
        await service.observe(replace(observed(fake, 99), entity_id='media_player.other'))
        assert get(factory).position == 94
        await service.observe(observed(fake, 92))
        assert get(factory).status == 'watched'
        await service.observe(PlayerState(None))
        await service.observe(observed(fake, 99))
        assert get(factory).position == 92
    asyncio.run(run())


def test_manual_exact_episode_and_movie_api(client):
    ep = EpisodeRef(series=TitleRef(kind='tv', tmdb_id=7), season=1, episode=2)
    ref = ep.model_dump()
    assert client.put('/api/progress', json={'ref': ref, 'watched': True}).json()['status'] == 'watched'
    assert client.get('/api/progress', params={'ref': ep.model_dump_json()}).json()['status'] == 'watched'
    assert client.get('/api/progress', params={'ref': REF.model_dump_json()}).json()['status'] == 'unknown'
    assert client.put('/api/progress', json={'ref': ref, 'watched': False}).json()['status'] == 'unwatched'
    assert client.put('/api/progress', json={'ref': ref, 'watched': 'true'}).status_code == 422


def test_explicit_resume_waits_for_matching_fresh_playing_and_supported_seek(playback):
    async def run():
        service, fake, item, factory, _ = playback
        initial = await service.start(item.id, CAST, registry_id='cast-registry')
        await service.observe(observed(fake, 45))
        fake.states[0] = state(status='idle')
        await service.observe(replace(PlayerState.from_ha(fake.states[0], 'cast-registry'),
                                      previous_state='playing', previous_media_id=fake.media))
        assert service.get(initial.id).status == 'ended'
        cast = await service.start(item.id, CAST, registry_id='cast-registry', resume=True)
        assert not any(path.endswith('/media_seek') for _, path, *_ in fake.calls)
        await service.observe(observed(fake, 0, status='playing'))
        assert any(path.endswith('/media_seek') for _, path, *_ in fake.calls)
        assert get(factory).position == 45
        assert service.get(cast.id).reason == 'Waiting for verified resume position'
        await service.observe(observed(fake, 60))
        assert get(factory).position == 45
        assert service.get(cast.id).reason == 'Resume not yet confirmed; saved checkpoint retained'
        await service.observe(observed(fake, 46))
        assert get(factory).position == 46
        assert service.get(cast.id).reason == 'Resumed from saved position'
        await service.observe(observed(fake, 47))
        assert service.get(cast.id).reason == 'Resumed from saved position'
    asyncio.run(run())


def test_periodic_snapshot_cannot_overtake_ordered_event_stream(playback):
    async def run():
        service, fake, item, factory, _ = playback
        cast = await service.start(item.id, CAST, registry_id='cast-registry')
        await service.observe(observed(fake, 50))
        observed(fake, 96)  # REST has a newer position; older WS events may still be queued.
        await service.sync_once()
        assert get(factory).position == 50 and get(factory).status == 'partial'
        await service.observe(PlayerState.from_ha(fake.states[0], 'cast-registry'))
        assert get(factory).status == 'watched'
        fake.states[0] = state(status='off')
        await service.sync_once()
        assert service.is_active(item.id) and service.get(cast.id).status == 'unknown'
    asyncio.run(run())


def test_resume_no_checkpoint_does_not_dispatch_and_pause_restart_retains_valid_position(playback):
    import pytest
    from family_cinema.playback import PlaybackError, PlaybackService
    async def run():
        service, fake, item, factory, library = playback
        with pytest.raises(PlaybackError, match='checkpoint'):
            await service.start(item.id, CAST, registry_id='cast-registry', resume=True)
        assert not any(path.endswith('/play_media') for _, path, *_ in fake.calls)
        cast = await service.start(item.id, CAST, registry_id='cast-registry')
        await service.observe(observed(fake, 32, status='paused'))
        fresh_service = PlaybackService(factory, library, fake.adapter())
        fresh_service.recover()
        assert fresh_service.get(cast.id).status == 'unknown'
        assert fresh_service.is_active(item.id)
        assert get(factory).status == 'partial' and get(factory).position == 32
    asyncio.run(run())


def test_position_timestamp_must_be_post_start_dated_and_monotonic(playback):
    from datetime import timedelta
    async def run():
        service, fake, item, factory, _ = playback
        cast = await service.start(item.id, CAST, registry_id='cast-registry')
        raw = state(status='playing', content=fake.media, media_duration=100, media_position=99,
                    media_position_updated_at=(datetime.now(UTC)-timedelta(minutes=5)).isoformat())
        await service.observe(PlayerState.from_ha(raw,'cast-registry'))
        assert get(factory).status == 'unknown'
        assert service.get(cast.id).position is None
        raw = state(status='playing',content=fake.media,media_duration=100,media_position=98,
                    media_position_updated_at=None)
        await service.observe(PlayerState.from_ha(raw,'cast-registry'))
        assert get(factory).status == 'unknown'
        fresh = datetime.now(UTC)
        raw = state(status='playing',content=fake.media,media_duration=100,media_position=50,
                    media_position_updated_at=fresh.isoformat())
        await service.observe(PlayerState.from_ha(raw,'cast-registry'))
        assert get(factory).status == 'partial' and get(factory).position == 50
        raw = state(status='playing',content=fake.media,media_duration=100,media_position=96,
                    media_position_updated_at=fresh.isoformat())
        await service.observe(PlayerState.from_ha(raw,'cast-registry'))
        assert get(factory).status == 'partial' and get(factory).position == 50
        raw = state(status='playing',content=fake.media,media_duration=100,media_position=96,
                    media_position_updated_at=(datetime.now(UTC)+timedelta(hours=1)).isoformat())
        await service.observe(PlayerState.from_ha(raw,'cast-registry'))
        assert get(factory).status == 'partial'
        raw = state(status='playing',content=fake.media,media_duration=100,media_position=96,
                    media_position_updated_at=datetime.now(UTC).isoformat())
        await service.observe(PlayerState.from_ha(raw,'cast-registry'))
        assert get(factory).status == 'watched'
    asyncio.run(run())


def test_periodic_loss_watermark_rejects_older_queued_idle(playback):
    from datetime import timedelta
    async def run():
        service, fake, item, factory, _ = playback
        cast = await service.start(item.id, CAST, registry_id='cast-registry')
        await service.observe(observed(fake, 50))
        queued = replace(PlayerState.from_ha(state(status='idle'),'cast-registry'),
                         previous_state='playing',previous_media_id=fake.media)
        fake.states[0] = state(status='off')
        await service.sync_once()
        lost = service.get(cast.id)
        assert lost.status == 'unknown'
        await service.observe(queued)
        assert service.is_active(item.id)
        assert service.get(cast.id).observed_at == lost.observed_at
        # A later exact departure can release the pin but cannot establish watched.
        fresh = replace(queued,updated_at=datetime.now(UTC)+timedelta(seconds=1))
        await service.observe(fresh)
        assert not service.is_active(item.id) and service.get(cast.id).status == 'unknown'
        assert get(factory).status == 'partial'
    asyncio.run(run())


def test_buffering_resume_preserves_pending_checkpoint(playback):
    async def run():
        service, fake, item, factory, _ = playback
        await service.start(item.id, CAST, registry_id='cast-registry')
        await service.observe(observed(fake, 45))
        fake.states[0] = state(status='idle')
        await service.observe(replace(PlayerState.from_ha(fake.states[0], 'cast-registry'),
                                      previous_state='playing',previous_media_id=fake.media))
        await service.start(item.id,CAST, registry_id='cast-registry',resume=True)
        await service.observe(observed(fake, 0,status='buffering'))
        assert get(factory).position == 45
        assert not any(path.endswith('/media_seek') for _,path,*_ in fake.calls)
        await service.observe(observed(fake, 0,status='playing'))
        assert any(path.endswith('/media_seek') for _,path,*_ in fake.calls)
        assert get(factory).position == 45
        await service.observe(observed(fake, 0,status='playing'))  # seek ack isn't proof of movement
        assert get(factory).position == 45
        await service.observe(observed(fake, 46,status='playing'))
        assert get(factory).position == 46
    asyncio.run(run())


@pytest.mark.parametrize("during", ["pending resume", "seek confirmation"])
@pytest.mark.parametrize("uncertain", [False, True])
def test_volume_during_resume(playback, monkeypatch, during, uncertain):
    async def run():
        service, fake, item, factory, _ = playback
        clock = datetime.now(UTC)
        monkeypatch.setattr("family_cinema.playback.now", lambda: clock.replace(tzinfo=None))

        def sample(position, status="playing"):
            nonlocal clock
            clock += timedelta(seconds=1)
            event = observed(fake, position, status=status)
            fake.states[0]["attributes"]["supported_features"] |= 4
            return replace(event, updated_at=clock, position_updated_at=clock)

        await service.start(item.id, CAST, registry_id="cast-registry")
        await service.observe(sample(45))
        clock += timedelta(seconds=1)
        fake.states[0] = state(status="idle")
        await service.observe(replace(PlayerState.from_ha(fake.states[0], "cast-registry"),
                                      updated_at=clock, previous_state="playing", previous_media_id=fake.media))
        cast = await service.start(item.id, CAST, registry_id="cast-registry", resume=True)
        first_state = "buffering" if during == "pending resume" else "playing"
        await service.observe(sample(0, status=first_state))
        assert service.get(cast.id).status == first_state
        if uncertain:
            async def uncertain_control(*args, **kwargs):
                raise HACommandUncertain("Fixture volume outcome uncertain")
            monkeypatch.setattr(service.ha, "control", uncertain_control)

        result = await service.control(cast.id, "volume", 0.3)
        if uncertain:
            assert result.status == "unknown"
            assert cast.id not in service._resume and cast.id not in service._resume_confirmation
            return

        assert any(path.endswith("/volume_set") for _, path, *_ in fake.calls)
        await service.observe(sample(0))
        assert sum(path.endswith("/media_seek") for _, path, *_ in fake.calls) == 1
        assert get(factory).position == 45
        await service.observe(sample(46))
        assert get(factory).position == 46
    asyncio.run(run())


def test_older_global_position_still_updates_independent_cast_evidence(playback):
    from datetime import timedelta
    from io import BytesIO
    from family_cinema.models import CastSessionRecord
    from test_playback import MP4
    from test_ha import OTHER
    async def run():
        service,fake,item,factory,library = playback
        first = await service.start(item.id,CAST, registry_id='cast-registry')
        with factory() as db:
            copy = library(db).import_file(BytesIO(MP4),REF,name='copy.mp4')
        media1 = fake.media
        fake.media = 'media-source://media_source/local/family_cinema/'+copy.relative_path
        fake.rows[1].update(platform='cast',id='other-registry')
        second = await service.start(copy.id,OTHER, registry_id='other-registry')
        # A newer profile checkpoint from the second copy must not discard
        # the first copy's independently ordered, earlier partial observation.
        earlier = state(status='playing',content=media1,media_position=50,media_duration=100,
                        media_position_updated_at=datetime.now(UTC).isoformat())
        later = state(entity=OTHER,status='playing',content=fake.media,media_position=97,media_duration=100,
                      media_position_updated_at=datetime.now(UTC).isoformat())
        await service.observe(PlayerState.from_ha(later,'other-registry'))
        assert get(factory).status == 'watched'
        await service.observe(PlayerState.from_ha(earlier,'cast-registry'))
        with factory() as db:
            assert db.get(CastSessionRecord,first.id).watch_status == 'partial'
            assert db.get(CastSessionRecord,second.id).watch_status == 'watched'
        assert get(factory).status == 'watched' and get(factory).position == 97
        await service.observe(replace(PlayerState.from_ha(state(status='idle'),'cast-registry'),
            previous_state='playing', previous_media_id=media1))
        await service.observe(replace(PlayerState.from_ha(state(entity=OTHER,status='idle'),'other-registry'),
            previous_state='playing',previous_media_id=fake.media))
        from family_cinema.retention import RetentionService
        with factory() as db:
            patch_public_settings(db,SettingsPatch(retention_kind='watched',retention_grace_seconds=0))
        assert [x.id for x in RetentionService(factory,library).candidates(datetime.now(UTC))] == [copy.id]
    asyncio.run(run())


def test_undated_periodic_loss_blocks_queued_departure(playback):
    async def run():
        service,fake,item,factory,_ = playback
        cast = await service.start(item.id,CAST, registry_id='cast-registry')
        await service.observe(observed(fake,35))
        queued = replace(PlayerState.from_ha(state(status='idle'),'cast-registry'),
                         previous_state='playing',previous_media_id=fake.media)
        fake.states[0] = state(status='off')
        fake.states[0].pop('last_updated')
        await service.sync_once()
        await service.observe(queued)
        assert service.get(cast.id).status == 'unknown' and service.is_active(item.id)
        assert get(factory).position == 35
    asyncio.run(run())


def test_evidence_migration_clears_previously_unverified_automatic_checkpoint(tmp_path):
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text
    from family_cinema.db import create_database,migrate
    engine = create_database(tmp_path / 'data')
    config = Config(str(Path(__file__).resolve().parent.parent/'alembic.ini'))
    config.set_main_option('script_location',str(Path(__file__).resolve().parent.parent/'alembic'))
    stamp = datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ")
    try:
        with engine.begin() as conn:
            config.attributes['connection'] = conn
            command.upgrade(config,'0008_progress_retention')
            for key,manual in [('movie:1',0),('movie:2',1)]:
                conn.execute(text("""INSERT INTO watch_progress
                    (profile_id,ref_key,position,duration,status,updated_at,watched_at,manual,observed_at)
                    VALUES('household',:key,99,100,'watched',:stamp,:stamp,:manual,:stamp)"""),
                    dict(key=key,stamp=stamp,manual=manual))
            conn.execute(text("""INSERT INTO cast_sessions
                (id,receiver_id,registry_id,ref_json,origins_json,status,active,started_at,position,duration,
                 created_at,updated_at,observed_at,watch_status)
                VALUES('fixture-cast','media_player.fixture','fixture-registry','{}','[]','ended',0,
                    :stamp,99,100,:stamp,:stamp,:stamp,'watched')"""),dict(stamp=stamp))
        migrate(engine)
        with engine.begin() as conn:
            progress = conn.execute(text("SELECT status,position,duration,watched_at FROM watch_progress ORDER BY ref_key")).all()
            assert progress[0] == ('unknown',None,None,None)
            assert progress[1][:3] == ('watched',None,None) and progress[1][3] is not None
            assert conn.execute(text("SELECT position,duration,watch_status,position_observed_at,loss_at FROM cast_sessions")).one() == (None,None,None,None,None)
            config.attributes['connection'] = conn
            command.check(config)
    finally:
        engine.dispose()


def test_resume_duration_mismatch_preserves_initial_checkpoint_but_not_future_progress(playback):
    async def run():
        service,fake,item,factory,_ = playback
        await service.start(item.id,CAST, registry_id='cast-registry')
        await service.observe(observed(fake,45))
        fake.states[0] = state(status='idle')
        await service.observe(replace(PlayerState.from_ha(fake.states[0],'cast-registry'),
                         previous_state='playing',previous_media_id=fake.media))
        cast = await service.start(item.id,CAST, registry_id='cast-registry',resume=True)
        await service.observe(observed(fake,0,duration=120))
        assert get(factory).position == 45
        assert not any(path.endswith('/media_seek') for _,path,*_ in fake.calls)
        assert 'Resume unavailable' in service.get(cast.id).reason
        await service.observe(observed(fake,116,duration=120))
        assert get(factory).position == 116 and get(factory).duration == 120
        assert get(factory).status == 'watched'
    asyncio.run(run())


def test_resume_definite_seek_failure_preserves_initial_checkpoint_but_not_future_progress(playback):
    from family_cinema.ha import HAError
    async def run():
        service,fake,item,factory,_ = playback
        await service.start(item.id,CAST, registry_id='cast-registry')
        await service.observe(observed(fake,45))
        fake.states[0] = state(status='idle')
        await service.observe(replace(PlayerState.from_ha(fake.states[0],'cast-registry'),
                         previous_state='playing',previous_media_id=fake.media))
        cast = await service.start(item.id,CAST, registry_id='cast-registry',resume=True)
        attempted = []
        async def refused(receiver,action,position=None,**kwargs):
            attempted.append((receiver,action,position))
            raise HAError('Fixture definitive refusal before seek dispatch')
        service.ha.control = refused
        await service.observe(observed(fake,0))
        assert attempted == [(CAST,'seek',45)]
        assert get(factory).position == 45
        assert 'Resume seek unavailable' in service.get(cast.id).reason
        # New accepted media observations are not evidence of resume success,
        # but must represent genuine playback even when duration changes.
        await service.observe(observed(fake,116,duration=120))
        assert get(factory).position == 116 and get(factory).status == 'watched'
    asyncio.run(run())


def test_resume_lost_seek_support_preserves_initial_checkpoint_but_not_future_progress(playback):
    from family_cinema.ha import FEATURES
    async def run():
        service,fake,item,factory,_ = playback
        await service.start(item.id,CAST, registry_id='cast-registry')
        await service.observe(observed(fake,45))
        fake.states[0] = state(status='idle')
        await service.observe(replace(PlayerState.from_ha(fake.states[0],'cast-registry'),
                         previous_state='playing',previous_media_id=fake.media))
        cast = await service.start(item.id,CAST, registry_id='cast-registry',resume=True)
        first = observed(fake,0)
        first = replace(first,supported_features=first.supported_features & ~FEATURES['seek'])
        await service.observe(first)
        assert get(factory).position == 45
        assert not any(path.endswith('/media_seek') for _,path,*_ in fake.calls)
        assert 'Resume unavailable' in service.get(cast.id).reason
        await service.observe(observed(fake,20,duration=120))
        assert get(factory).position == 20 and get(factory).status == 'partial'
        await service.observe(observed(fake,116,duration=120))
        assert get(factory).position == 116 and get(factory).status == 'watched'
    asyncio.run(run())


def test_same_duration_allows_half_a_second():
    assert same_duration(8177.927993, 8177.928)
    assert same_duration(120, 120.5)
    assert not same_duration(120, 120.6)
    assert not same_duration(None, 120)
