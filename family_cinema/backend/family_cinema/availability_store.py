"""Saved Flixtor results for Discover, kept across restarts."""
from datetime import datetime

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class DiscoverAvailabilityRecord(Base):
    __tablename__ = "discover_availability"

    provider: Mapped[str] = mapped_column(String(16), primary_key=True)
    source_revision: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    tmdb_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    included: Mapped[bool]
    paid: Mapped[bool]
    expires_at: Mapped[datetime]
    last_seen: Mapped[datetime | None]
