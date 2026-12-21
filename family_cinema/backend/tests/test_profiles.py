import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from family_cinema.db import create_database, make_session_factory, migrate
from family_cinema.ha import PlayerState
from family_cinema.identity import SupervisorVersion
from family_cinema.main import create_app
from family_cinema.models import EpisodeRef, HouseholdProfile, TitleRef, WatchProgressRecord
from family_cinema.playback import PlaybackError
from family_cinema.progress import HOUSEHOLD, ProgressService, clock, ref_key
from family_cinema.retention import RetentionService
from family_cinema.settings import SettingsPatch, patch_public_settings
from ingress_identity import ADMIN_ID, SUPERVISOR_PEER, VIEWER_ID, identity_headers, ingress_client
from e2e_fixture import CatalogueFixture
from test_ha import CAST, state
from test_playback import REF, playback
from test_progress import observed
from test_provider_connections import transport


VIEWER = identity_headers(VIEWER_ID, admin=False)


def test_profiles_isolate_watchlist_and_progress_and_keep_household_archive(settings):
    app = create_app(settings.model_copy(update={"ingress_only": True}),
                     tmdb_transport=httpx.MockTransport(transport))
    with ingress_client(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture"}).raise_for_status()
        movie = "/api/watchlist/movie/41"
        ref = {"ref": REF.model_dump_json()}
        mark = {"ref": REF.model_dump(), "watched": True}
        with app.state.session_factory() as db:
            ProgressService(db).manual_mark(HOUSEHOLD, REF, True)
        assert client.get("/api/profile", headers=VIEWER).json() == {"id": VIEWER_ID, "is_admin": False}
        assert client.get("/api/progress", params=ref).json()["status"] == "unknown"
        client.put(movie, headers=VIEWER).raise_for_status()
        client.put("/api/progress", json=mark, headers=VIEWER).raise_for_status()
        assert client.get("/api/watchlist").json() == []
        assert client.get("/api/progress", params=ref).json()["status"] == "unknown"
        assert len(client.get("/api/watchlist", headers=VIEWER).json()) == 1
        assert client.get("/api/progress", params=ref, headers=VIEWER).json()["status"] == "watched"

        # A portable export includes the Household checkpoint and excludes personal activity.
        archive = client.post("/api/state-transfer/export", headers={"X-Family-Cinema-Transfer": "1"})
        archive.raise_for_status()
        exported = archive.json()["state"]
        assert len(exported["progress"]) == 1 and exported["watchlist"] == []
        assert VIEWER_ID not in archive.text
        with app.state.session_factory() as db:
            assert ProgressService(db).get(HOUSEHOLD, REF).status == "watched"


def test_watch_history_pages_existing_personal_checkpoints_and_uses_only_cached_titles(settings):
    catalogue = CatalogueFixture()
    catalogue_online = True

    def respond(request):
        assert catalogue_online, "History should not call the catalogue provider"
        return catalogue.respond(request)

    app = create_app(settings.model_copy(update={"ingress_only": True}),
                     tmdb_transport=httpx.MockTransport(respond))
    url = "/api/progress/history"
    movie = TitleRef(kind="movie", tmdb_id=41)
    episode = EpisodeRef(series=TitleRef(kind="tv", tmdb_id=41), season=0, episode=2)
    watched = TitleRef(kind="movie", tmdb_id=42)
    stamp = clock()
    with ingress_client(app) as client:
        client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).raise_for_status()
        client.get("/api/titles/movie/41").raise_for_status()
        catalogue_online = False
        assert client.get(url, headers=VIEWER).json() == {"items": [], "next_cursor": None}
        with app.state.session_factory.begin() as db:
            db.add_all([
                WatchProgressRecord(profile_id=VIEWER_ID, ref_key=ref_key(movie), status="partial",
                                    position=25, duration=100, updated_at=stamp),
                WatchProgressRecord(profile_id=VIEWER_ID, ref_key=ref_key(episode), status="partial",
                                    position=15, duration=100, updated_at=stamp),
                WatchProgressRecord(profile_id=VIEWER_ID, ref_key=ref_key(watched), status="watched",
                                    manual=True, updated_at=stamp - timedelta(days=1)),
                WatchProgressRecord(profile_id=VIEWER_ID, ref_key="movie:7", status="unwatched", updated_at=stamp),
                WatchProgressRecord(profile_id=HOUSEHOLD, ref_key="movie:99", status="watched", updated_at=stamp),
            ])

        first = client.get(url, params={"limit": 1}, headers=VIEWER)
        assert first.headers["cache-control"] == "no-store"
        assert first.json()["items"][0]["ref"] == episode.model_dump()
        assert first.json()["items"][0]["title"] is None
        cursor = first.json()["next_cursor"]
        second = client.get(url, params={"cursor": cursor}, headers=VIEWER).json()
        assert second["next_cursor"] is None
        assert second["items"][0] == {
            "ref": movie.model_dump(), "status": "partial", "position": 25, "duration": 100,
            "updated_at": stamp.isoformat() + "Z", "manual": False, "title": "Shared Name",
        }
        assert second["items"][1]["status"] == "watched" and second["items"][1]["manual"] is True
        partial = client.get(url, params={"status": "partial"}, headers=VIEWER).json()
        assert [item["ref"] for item in partial["items"]] == [episode.model_dump(), movie.model_dump()]
        assert client.get(url, params={"cursor": cursor, "profile_id": VIEWER_ID}).json()["items"] == []
        assert client.get(url, params={"cursor": "bad"}, headers=VIEWER).status_code == 422


def test_regular_viewers_cannot_manage_shared_settings_or_clear_household_protection(settings):
    app = create_app(settings.model_copy(update={"ingress_only": True}))
    with ingress_client(app) as client:
        with app.state.session_factory.begin() as db:
            db.add(WatchProgressRecord(profile_id=HOUSEHOLD, ref_key=ref_key(REF),
                                       position=20, duration=100, status="partial", updated_at=clock()))
        url = "/api/retention/household-protection"
        params = {"ref": REF.model_dump_json()}
        assert "storage_selection" not in client.get("/api/settings", headers=VIEWER).json()
        assert client.patch("/api/settings", headers=VIEWER, json={"theme": "dark"}).status_code == 403
        assert client.post("/api/library/delete", headers=VIEWER, json={}).status_code == 403
        assert client.get(url, headers=VIEWER, params=params).status_code == 403
        assert client.delete(url, headers=VIEWER, params=params).status_code == 403
        assert client.get(url, params=params).json() == {"protected": True}
        assert client.delete(url, params=params).status_code == 204
        assert client.get(url, params=params).json() == {"protected": False}
        with app.state.session_factory() as db:
            assert ProgressService(db).get(HOUSEHOLD, REF).position == 20


@pytest.mark.parametrize(("version", "status"), [("2026.10.2", 503), ("2026.11.0", 200)])
def test_supervisor_version_and_sign_in_gate(settings, monkeypatch, version, status):
    client_type = httpx.AsyncClient

    def supervisor_client(**kwargs):
        if "transport" in kwargs:
            # The patch is module-global; leave clients that bring their own transport (the Cast relay) alone.
            return client_type(**kwargs)

        def reply(request):
            assert str(request.url) == "http://supervisor/info"
            return httpx.Response(200, json={"result": "ok", "data": {"supervisor": version}})
        return client_type(transport=httpx.MockTransport(reply), **kwargs)

    monkeypatch.setattr("family_cinema.identity.httpx.AsyncClient", supervisor_client)
    app = create_app(settings.model_copy(update={"ingress_only": True}))
    assert isinstance(app.state.supervisor_version, SupervisorVersion)
    with TestClient(app, client=SUPERVISOR_PEER) as client:
        assert client.get("/api/profile", headers=VIEWER).status_code == status
        assert client.get("/api/profile").status_code == (401 if status == 200 else 503)


def test_upgrade_keeps_household_progress_and_protection(settings):
    engine = create_database(settings.data_dir)
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "0013_flixtor_account")
            connection.execute(text(
                "INSERT INTO watch_progress "
                "(profile_id, ref_key, position, duration, status, updated_at, manual) "
                "VALUES ('household', :ref, 42, 100, 'partial', :updated_at, 0)"
            ), {"ref": ref_key(REF), "updated_at": clock()})
        migrate(engine)
        with make_session_factory(engine)() as db:
            row = ProgressService(db).record(HOUSEHOLD, REF)
            assert row.position == 42 and row.status == "partial" and not row.legacy_protection_cleared
            assert db.get(HouseholdProfile, VIEWER_ID) is None
    finally:
        engine.dispose()


def test_shared_cast_keeps_initiators_progress_and_protects_the_file(playback):
    async def run():
        service, fake, item, factory, library = playback
        with factory.begin() as db:
            db.add_all([HouseholdProfile(id=user, name="Personal") for user in (ADMIN_ID, VIEWER_ID)])
        cast = await service.start(item.id, CAST, registry_id="cast-registry", profile_id=VIEWER_ID)
        await service.observe(observed(fake, 35))
        assert service.get(cast.id, viewer=ADMIN_ID).active
        await service.control(cast.id, "pause")
        await service.observe(observed(fake, 35, status="paused"))
        await service.observe(replace(PlayerState.from_ha(state(status="idle"), "cast-registry"),
                                      previous_state="paused", previous_media_id=fake.media))
        assert service.get(cast.id).status == "ended"
        service.recover()
        with factory() as db:
            progress = ProgressService(db)
            assert progress.get(VIEWER_ID, REF).position == 35
            assert progress.get(ADMIN_ID, REF).status == "unknown"
            assert progress.get(HOUSEHOLD, REF).status == "unknown"
            patch_public_settings(db, SettingsPatch(retention_kind="watched", retention_grace_seconds=0))
        with pytest.raises(PlaybackError):
            service.get(cast.id, viewer=ADMIN_ID)
        fake.states[0] = state()
        await service.start(item.id, CAST, registry_id="cast-registry", profile_id=ADMIN_ID)
        await service.observe(observed(fake, 100))
        await service.observe(replace(PlayerState.from_ha(state(status="idle"), "cast-registry"),
                                      previous_state="playing", previous_media_id=fake.media))
        cleanup = RetentionService(factory, library)
        tomorrow = datetime.now(UTC) + timedelta(days=1)
        assert cleanup.candidates(tomorrow) == []
        with factory() as db:
            ProgressService(db).manual_mark(VIEWER_ID, REF, True)
        assert [file.id for file in cleanup.candidates(tomorrow)] == [item.id]

    asyncio.run(run())
