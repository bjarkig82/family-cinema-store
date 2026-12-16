"""Upgrade a populated 0.1.13 household without opting it into a dataset download."""
from pathlib import Path

import httpx
from ingress_identity import ingress_client

from family_cinema.db import create_database, make_session_factory, migrate
from family_cinema.main import create_app
from family_cinema.settings import SettingsPatch, patch_public_settings


def test_existing_household_opt_in_and_snapshot_are_separate_from_transfer(settings):
    engine = create_database(settings.data_dir)
    try:
        migrate(engine)
        with make_session_factory(engine)() as session:
            patch_public_settings(session, SettingsPatch(region="IS", theme="dark"))
    finally:
        engine.dispose()

    requests = []

    def offline(request):
        requests.append(request)
        return httpx.Response(503)

    app = create_app(settings.model_copy(update={"ingress_only": True}),
                     imdb_transport=httpx.MockTransport(offline))
    with ingress_client(app, client=("172.30.32.2", 4040)) as client:
        assert client.get("/api/settings/imdb-cache").json()["enabled"] is False
        public = client.get("/api/settings").json()
        assert (public["region"], public["theme"]) == ("IS", "dark")
        headers = {"X-Family-Cinema-Transfer": "1"}
        baseline = client.post("/api/state-transfer/export", headers=headers)
        baseline.raise_for_status()

        # Use an opaque sentinel to detect accidental packaging of private files.
        private = settings.data_dir / "imdb-cache"
        private.mkdir(mode=0o700, exist_ok=True)
        (private / "ratings.sqlite3").write_bytes(b"synthetic-private-snapshot-sentinel")
        bundle = client.post("/api/state-transfer/export", headers=headers)
        bundle.raise_for_status()
        assert bundle.json()["state"] == baseline.json()["state"]
        assert b"synthetic-private-snapshot-sentinel" not in bundle.content
        assert client.get("/api/settings/imdb-cache").json()["rows"] == 0
    assert not requests


def test_supervisor_backup_globs_exclude_private_cache_and_keep_household():
    # Supervisor calls Path.match on the app data path for each tar member.
    manifest = (Path(__file__).resolve().parents[2] / "config.yaml").read_text()
    section = manifest.split("backup_exclude:\n", 1)[1]
    patterns = []
    for line in section.splitlines():
        if not line.startswith("  - "):
            break
        patterns.append(line.removeprefix("  - ").strip('"'))
    root = Path("/supervisor/apps/data/example_family_cinema")
    for name in ("imdb-cache", "imdb-cache/ratings.sqlite3", "imdb-cache/staging-demo.sqlite3",
                 "imdb-cache-control/scheduler.sqlite3"):
        assert any((root / name).match(pattern) for pattern in patterns)
    assert not any((root / "family_cinema.sqlite3").match(pattern) for pattern in patterns)
