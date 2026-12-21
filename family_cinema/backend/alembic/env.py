from alembic import context
from sqlalchemy import engine_from_config, pool

from family_cinema.db import Base
from family_cinema import (  # register ORM tables
    availability, availability_store, flixtor_account, jellyfin_account, jellyfin_library, models, plex_account,
    plex_library, settings,
)
from family_cinema.providers import commonsense  # register the partner review table

config = context.config
target_metadata = Base.metadata


def run_migrations(connection):
    context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(url=config.get_main_option("sqlalchemy.url"), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
elif (connection := config.attributes.get("connection")) is not None:
    run_migrations(connection)
else:
    engine = engine_from_config(config.get_section(config.config_ini_section), prefix="sqlalchemy.", poolclass=pool.NullPool)
    with engine.connect() as connection:
        run_migrations(connection)
