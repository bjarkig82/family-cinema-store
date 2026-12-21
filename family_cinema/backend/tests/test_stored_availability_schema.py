from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from family_cinema import state_transfer as transfer
from family_cinema.db import create_database, make_session_factory, migrate


def test_fresh_upgrade_creates_stored_availability_tables(tmp_path):
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    engine = create_database(tmp_path)
    try:
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            tables = set(inspect(connection).get_table_names())
            version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            indexes = {item["name"] for item in inspect(connection).get_indexes("plex_library_items")}
            jellyfin_indexes = {item["name"] for item in inspect(connection).get_indexes("jellyfin_library_items")}
        assert {"plex_library_items", "plex_library_sync", "discover_availability"} <= tables
        assert {"jellyfin_library_items", "jellyfin_library_sync"} <= tables
        assert {"ix_jellyfin_library_tmdb", "ix_jellyfin_library_imdb", "ix_jellyfin_library_tvdb"} <= jellyfin_indexes
        assert version == "0022_jellyfin_library"
        assert {"ix_plex_library_tmdb", "ix_plex_library_imdb", "ix_plex_library_tvdb"} <= indexes
    finally:
        engine.dispose()


def test_state_transfer_accepts_the_new_schema(tmp_path, settings):
    engine = create_database(tmp_path / "source")
    migrate(engine)
    try:
        with make_session_factory(engine)() as session:
            assert transfer.export_state(session, settings)
    finally:
        engine.dispose()
