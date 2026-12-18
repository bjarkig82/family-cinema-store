"""Stored copy of the Plex library, matched by external IDs instead of live requests."""
from datetime import datetime

from sqlalchemy import Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class PlexLibraryItemRecord(Base):
    __tablename__ = "plex_library_items"
    __table_args__ = (
        Index("ix_plex_library_tmdb", "kind", "tmdb_id"),
        Index("ix_plex_library_imdb", "kind", "imdb_id"),
        Index("ix_plex_library_tvdb", "kind", "tvdb_id"),
    )

    server_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    rating_key: Mapped[str] = mapped_column(String(20), primary_key=True)
    section_key: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(8))
    tmdb_id: Mapped[int | None]
    imdb_id: Mapped[str | None] = mapped_column(String(16))
    tvdb_id: Mapped[int | None]
    synced_at: Mapped[datetime]


class PlexLibrarySyncRecord(Base):
    __tablename__ = "plex_library_sync"

    server_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    token_revision: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(8))
    synced_at: Mapped[datetime | None]
    sections: Mapped[str] = mapped_column(Text)
