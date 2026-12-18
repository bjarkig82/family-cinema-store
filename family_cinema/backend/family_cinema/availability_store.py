"""Saved Flixtor results for Discover, kept across restarts."""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import Integer, String, and_, delete, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, mapped_column

from .availability import utc_now
from .db import Base
from .discover_availability import PERSISTED, RECENT_SECONDS, Observation, Source
from .models import TitleRef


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


@dataclass(frozen=True)
class StoredObservation:
    source: Source
    ref: TitleRef
    observation: Observation | None
    expires_in: float
    seen_ago: float | None


class AvailabilityStore:
    """Saves confirmed results and the titles Discover recently showed."""

    def __init__(self, session_factory, *, clock: Callable[[], datetime] = utc_now):
        self.session_factory = session_factory
        self.clock = clock

    def _now(self) -> datetime:
        return self.clock().astimezone(UTC).replace(tzinfo=None)

    @staticmethod
    def _key(source: Source, ref: TitleRef) -> dict:
        return {"provider": source.provider, "source_revision": source.revision,
                "kind": ref.kind, "tmdb_id": ref.tmdb_id}

    def save(self, source: Source, ref: TitleRef, observation: Observation) -> None:
        if observation.unverified:
            return
        expires_at = self._now() + timedelta(seconds=observation.seconds)
        values = {"included": observation.included, "paid": observation.paid, "expires_at": expires_at}
        statement = insert(DiscoverAvailabilityRecord).values(**self._key(source, ref), **values, last_seen=None)
        with self.session_factory() as session:
            session.execute(statement.on_conflict_do_update(
                index_elements=["provider", "source_revision", "kind", "tmdb_id"], set_=values))
            session.commit()

    def touch(self, source: Source, refs: list[TitleRef]) -> None:
        now = self._now()
        with self.session_factory() as session:
            for ref in refs:
                statement = insert(DiscoverAvailabilityRecord).values(
                    **self._key(source, ref), included=False, paid=False, expires_at=now, last_seen=now)
                session.execute(statement.on_conflict_do_update(
                    index_elements=["provider", "source_revision", "kind", "tmdb_id"],
                    set_={"last_seen": now}))
            session.commit()

    def load(self) -> list[StoredObservation]:
        now = self._now()
        recent_after = now - timedelta(seconds=RECENT_SECONDS)
        record = DiscoverAvailabilityRecord
        with self.session_factory() as session:
            rows = session.scalars(
                select(record)
                .where(or_(record.expires_at > now, record.last_seen > recent_after))
                .order_by(record.last_seen.asc())
            ).all()
        stored = []
        for row in rows:
            expires_in = (row.expires_at - now).total_seconds()
            fresh = expires_in > 0
            recent = row.last_seen is not None and row.last_seen > recent_after
            stored.append(StoredObservation(
                source=Source(row.provider, row.source_revision),
                ref=TitleRef(kind=row.kind, tmdb_id=row.tmdb_id),
                observation=Observation(included=row.included, paid=row.paid, seconds=expires_in) if fresh else None,
                expires_in=max(expires_in, 0),
                seen_ago=(now - row.last_seen).total_seconds() if recent else None,
            ))
        return stored

    def prune(self, current: tuple[Source, ...]) -> int:
        now = self._now()
        recent_after = now - timedelta(seconds=RECENT_SECONDS)
        record = DiscoverAvailabilityRecord
        stale = []
        for provider in PERSISTED:
            revisions = [source.revision for source in current if source.provider == provider]
            stale.append(and_(record.provider == provider, record.source_revision.not_in(revisions)))
        expired = and_(record.expires_at <= now, or_(record.last_seen.is_(None), record.last_seen <= recent_after))
        with self.session_factory() as session:
            result = session.execute(delete(record).where(or_(*stale, expired)))
            session.commit()
            return result.rowcount
