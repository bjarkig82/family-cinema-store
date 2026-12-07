"""One offline household journey through the app factory, real SQLite and local files."""
import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
from fastapi.testclient import TestClient

from e2e_fixture import CatalogueFixture, EventReceiver
from family_cinema.db import create_database, make_session_factory
from family_cinema.main import create_app
from family_cinema.models import DownloadJobRecord
from test_ha import CAST, MP4, state
from test_ratings import omdb_fixture


def wait_for_status(client, path, status, **kwargs):
    deadline = time.monotonic() + 4
    while True:
        result = client.get(path, **kwargs)
        assert result.status_code == 200, result.text
        data = result.json()
        if data["status"] == status:
            return data
        assert time.monotonic() < deadline, data
        time.sleep(.01)


def test_household_movie_journey_with_restart_and_outages(settings, tmp_path, monkeypatch):
    media = settings.media_root.parent
    media.mkdir()
    mounted = True
    capacity = SimpleNamespace(total=100 * 1024**3, free=50 * 1024**3)
    monkeypatch.setattr("family_cinema.storage.is_media_mount", lambda path, fd=None: mounted and path == media)
    monkeypatch.setattr("family_cinema.storage.disk_usage", lambda fd: capacity)
    catalogue = CatalogueFixture()

    def app(receiver):
        return create_app(settings, tmdb_transport=catalogue.transport(), ha_adapter=receiver.adapter(),
                          monitor_playback=True, omdb_transport=httpx.MockTransport(omdb_fixture))

    receiver = EventReceiver()
    with TestClient(app(receiver)) as client:
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        assert client.put("/api/settings/provider-keys/omdb", json={"key": "fixture-omdb"}).is_success
        page = client.get("/api/catalogue", params={"q": "Shared Name", "kind": "movie"}).json()
        ref = page["items"][0]["ref"]
        assert ref == {"kind": "movie", "tmdb_id": 41}
        title = client.get("/api/titles/movie/41").json()
        assert title["ref"] == ref and title["year"] == 2001
        ratings = client.get("/api/titles/movie/41/ratings").json()
        imdb = next(r for r in ratings if r["source"] == "imdb")
        assert (imdb["value"], imdb["count"]) == (8.3, 125)
        assert next(r for r in ratings if r["kind"] == "critic")["value"] == 92
        assert next(r for r in ratings if r["kind"] == "audience")["status"] == "unknown"
        assert next(r for r in ratings if r["kind"] == "age_guidance")["status"] == "not_configured"
        assert client.put("/api/watchlist/movie/41").status_code == 204
        query = {"kind": "movie", "id": 41}
        observations = {r["provider"]: r for r in client.post("/api/availability/refresh", json=query).json()}
        first, flixtor = observations["tmdb"], observations["flixtor"]
        assert observations["mock"]["status"] == "auth_required"
        assert first["status"] == "available" and first["offers"][0]["name"] == "Fixture Cinema"
        assert flixtor["status"] == "unsupported"
        catalogue.availability_status = 503
        stale = client.post("/api/availability/refresh", json=query).json()[0]
        assert stale["status"] == "stale" and stale["last_error"] == "provider_error"
        assert stale["checked_at"] == first["checked_at"] and stale["offers"] == first["offers"]

        ref_params = {"ref": json.dumps(ref)}
        upload = dict(params={**ref_params, "operation_id": "a"*32, "name": "owned-sample.mp4"}, content=MP4,
                      headers={"Content-Type": "application/octet-stream"})
        assert client.patch("/api/settings", json={"storage_selection": "family_cinema"}).is_success
        capacity.free = 0
        assert client.get("/api/storage").json()["warning"]
        assert client.post("/api/library/import", **upload).status_code == 409
        assert client.get("/api/library").json() == []
        capacity.free = capacity.total // 2
        response = client.post("/api/library/import", **upload)
        assert response.status_code == 201, response.text
        item = response.json()
        path = settings.media_root / item["relative_path"]
        assert path.read_bytes() == MP4
        unrelated = media / "unrelated.mp4"
        unrelated.write_bytes(b"outside the library")
        receiver.media = "media-source://media_source/local/family_cinema/" + item["relative_path"]
        available = client.get("/api/receivers").json()
        assert [r["entity_id"] for r in available] == [CAST]
        start = {"item_id": item["id"], "receiver_id": available[0]["entity_id"], "registry_id": available[0]["registry_id"]}
        receiver.states[0] = state(status="unavailable")
        assert client.post("/api/playback/start", json=start).status_code == 409
        assert not receiver.media_reads
        receiver.states[0] = state()
        response = client.post("/api/playback/start", json=start)
        assert response.status_code == 201, response.text
        session = response.json()
        assert session["status"] == "starting" and receiver.media_reads
        assert receiver.calls[-1] == ("POST", "/core/api/services/media_player/play_media",
                                      {"entity_id": CAST, "media_content_id": receiver.media,
                                       "media_content_type": "video/mp4"})
        cast_path = "/api/playback/" + session["id"]
        old_sample = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
        receiver.emit(client, state(status="playing", content=receiver.media, media_duration=100,
                                    media_position=99, media_position_updated_at=old_sample))
        assert wait_for_status(client, cast_path, "playing")["position"] is None
        assert client.get("/api/progress", params=ref_params).json()["status"] == "unknown"
        receiver.emit(client, state(status="playing", content=receiver.media, media_duration=100, media_position=50))
        partial = wait_for_status(client, "/api/progress", "partial", params=ref_params)
        assert (partial["position"], partial["duration"]) == (50, 100)
        assert client.post(cast_path + "/control", json={"action": "stop"}).is_success
        assert receiver.calls[-1][1].endswith("/media_stop")
        receiver.emit(client, state(status="idle"))
        assert wait_for_status(client, cast_path, "ended")["active"] is False
        assert client.get("/api/progress", params=ref_params).json()["status"] == "partial"

    # Recreate the pre-publication job state left by an abrupt process exit.
    engine = create_database(settings.data_dir)
    try:
        with make_session_factory(engine)() as db:
            db.add(DownloadJobRecord(id="d"*32, ref_json=json.dumps(ref), source_id="fixture", intent="watch_now",
                                     status="running", received_bytes=0, root_id=item["root_id"], name="job.mp4",
                                     mime="video/mp4", created_at=datetime.now(UTC).replace(tzinfo=None)))
            db.commit()
    finally:
        engine.dispose()

    restarted = EventReceiver()
    restarted.media = receiver.media
    with TestClient(app(restarted)) as client:
        assert [t["ref"] for t in client.get("/api/watchlist").json()] == [ref]
        job, = client.get("/api/jobs").json()
        assert job["status"] == "failed" and "retry" in job["error"].lower()
        assert client.get("/api/library").json() == [item]
        assert client.get("/api/availability", params=query).json()[0] == stale
        assert client.get("/api/progress", params=ref_params).json()["position"] == 50
        response = client.post("/api/playback/start", json={**start, "resume": True})
        assert response.status_code == 201, response.text
        cast_path = "/api/playback/" + response.json()["id"]
        restarted.emit(client, state(status="playing", content=restarted.media, media_duration=100, media_position=0))
        wait_for_status(client, cast_path, "playing")
        assert restarted.seek_received.wait(4)
        assert restarted.calls[-1] == ("POST", "/core/api/services/media_player/media_seek",
                                      {"entity_id": CAST, "seek_position": 50})
        restarted.emit(client, state(status="playing", content=restarted.media, media_duration=100, media_position=51))
        restarted.emit(client, state(status="idle"))
        wait_for_status(client, cast_path, "ended")
        assert client.get("/api/progress", params=ref_params).json()["position"] == 51
        mark = client.put("/api/progress", json={"ref": ref, "watched": True}).json()
        assert mark["status"] == "watched"
        assert client.get("/api/retention/preview").json() == []
        assert client.patch("/api/settings", json={"retention_kind": "watched", "retention_grace_seconds": 0}).is_success
        preview = client.get("/api/retention/preview").json()
        assert [candidate["id"] for candidate in preview] == [item["id"]]
        assert path.read_bytes() == MP4
        confirmation = {key: item[key] for key in ("id", "name", "size")}
        delete = {"ids": [item["id"]], "items": [confirmation], "confirmed": False}
        assert client.post("/api/library/delete", json=delete).status_code == 409
        delete["confirmed"] = True
        mounted = False
        assert client.get("/api/storage").json()["unavailable"]
        assert client.get("/api/retention/preview").json() == []
        assert item["id"] in client.post("/api/library/delete", json=delete).json()["blocked"]
        assert path.read_bytes() == MP4
        mounted = True
        assert client.post("/api/library/delete", json=delete).json()["deleted"] == [item["id"]]
        assert client.get("/api/library").json() == []
        assert not path.exists() and unrelated.read_bytes() == b"outside the library"
        assert [t["ref"] for t in client.get("/api/watchlist").json()] == [ref]
