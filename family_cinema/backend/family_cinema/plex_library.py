"""Stored copy of the Plex library, matched by external IDs instead of live requests."""
import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
import json
import logging
from pathlib import Path
import threading
from time import monotonic
from typing import Literal

import httpx
from sqlalchemy import Index, String, Text, delete, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, mapped_column

from .availability import utc_now
from .db import Base
from .models import TitleDetail, TitleRef
from .plex_account import PlexAccount, PlexCredentialError, expire_plex_token, read_plex_token
from .providers.budget import ProviderBudget
from .providers.plex import LibraryItem, PlexClient, PlexServer, PlexUnauthorized, PlexUnavailable, ids_match

LibraryStatus = Literal["found", "not_found", "unverified"]
SYNC_SECONDS = 300
REFRESH_SYNC_SECONDS = 60
# A refresh waits this long for a sync, within Discover's 40-second page.
REFRESH_SYNC_BUDGET_SECONDS = 30
WARM_TICK_SECONDS = 15
logger = logging.getLogger(__name__)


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


def token_revision(ciphertext: bytes) -> str:
    """The Plex source revision Discover uses for this token."""
    return sha256(ciphertext).hexdigest()


def _naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


class _TokenChanged(Exception):
    """The Plex connection changed while a sync was running."""


class PlexLibrary:
    def __init__(self, session_factory, client: PlexClient, data_dir: Path, *,
                 clock: Callable[[], datetime] = utc_now):
        self.session_factory = session_factory
        self.client = client
        self.data_dir = data_dir
        self.clock = clock
        self.lock = threading.Lock()
        # Revision and time of the last sync that was not cut short by its deadline.
        self.last_run: tuple[str, datetime] | None = None
        # Set when a refresh could not finish its sync, so the worker runs a full one.
        self.sync_requested = False

    def request_sync(self) -> None:
        """Ask the worker to run a full sync on its next tick."""
        self.sync_requested = True

    def sync(self, budget: ProviderBudget, *, max_age: float = 0) -> bool:
        """Refresh the stored copy. Waits for a running sync, then skips if it is recent enough.

        Returns False when the sync could not run or its deadline cut it short.
        """
        if not self.lock.acquire(timeout=budget.remaining()):
            return False
        try:
            return self._sync(budget, max_age)
        finally:
            self.lock.release()

    def _sync(self, budget: ProviderBudget, max_age: float) -> bool:
        with self.session_factory() as session:
            account = session.get(PlexAccount, 1)
            if account is None or account.status != "connected":
                self._clear()
                return True
            ciphertext, client_id = account.token_ciphertext, account.client_id
            try:
                token = read_plex_token(account, self.data_dir)
            except PlexCredentialError:
                return False
        revision = token_revision(ciphertext)
        if max_age > 0 and self.last_run is not None:
            last_revision, last_time = self.last_run
            if last_revision == revision and (_naive(self.clock()) - last_time).total_seconds() < max_age:
                return True
        try:
            servers = self.client.servers(client_id, token, budget)
        except PlexUnauthorized:
            with self.session_factory.begin() as session:
                expire_plex_token(session, ciphertext)
            self._clear()
            return False
        except (PlexUnavailable, httpx.TimeoutException):
            return False
        listed = [server.id for server in servers]
        # Drop servers that Plex no longer lists and rows saved under another token.
        stale = or_(PlexLibrarySyncRecord.server_id.not_in(listed), PlexLibrarySyncRecord.token_revision != revision)
        with self.session_factory.begin() as session:
            session.execute(delete(PlexLibraryItemRecord).where(or_(
                PlexLibraryItemRecord.server_id.in_(select(PlexLibrarySyncRecord.server_id).where(stale)),
                PlexLibraryItemRecord.server_id.not_in(listed),
            )))
            session.execute(delete(PlexLibrarySyncRecord).where(stale))
        complete = True
        try:
            for server in servers:
                complete &= self._sync_server(server, client_id, ciphertext, revision, budget)
        except _TokenChanged:
            return False
        if complete:
            self.last_run = (revision, _naive(self.clock()))
        return complete

    def _sync_server(self, server: PlexServer, client_id: str, ciphertext: bytes, revision: str,
                     budget: ProviderBudget) -> bool:
        """Sync one server; False when the deadline cut it short. An unreachable server counts as done."""
        with self.session_factory() as session:
            previous = session.get(PlexLibrarySyncRecord, server.id)
            stored = json.loads(previous.sections) if previous else {}
        try:
            origin, sections = self.client.library_sections(server, client_id, budget)
            fresh: dict[str, list[LibraryItem]] = {}
            for section in sections:
                if section.changed_at is None or stored.get(section.key) != section.changed_at:
                    fresh[section.key] = list(self.client.library_items(server, origin, section, client_id, budget))
            budget.check()
        except (PlexUnavailable, httpx.TimeoutException):
            with self.session_factory.begin() as session:
                self._check_token(session, ciphertext)
                row = session.get(PlexLibrarySyncRecord, server.id)
                if row is None:
                    session.add(PlexLibrarySyncRecord(server_id=server.id, name=server.name, token_revision=revision,
                                                      status="failed", synced_at=None, sections="{}"))
                else:
                    row.name, row.status = server.name, "failed"
            # Plex requests report a reached deadline as PlexUnavailable, so check the budget itself.
            return bool(budget.remaining())
        now = _naive(self.clock())
        current = {section.key: section.changed_at for section in sections}
        rows = {item.rating_key: {
            "server_id": server.id, "rating_key": item.rating_key, "section_key": key, "kind": item.kind,
            "tmdb_id": item.tmdb_id, "imdb_id": item.imdb_id, "tvdb_id": item.tvdb_id, "synced_at": now,
        } for key, items in fresh.items() for item in items}
        with self.session_factory.begin() as session:
            self._check_token(session, ciphertext)
            session.execute(delete(PlexLibraryItemRecord).where(
                PlexLibraryItemRecord.server_id == server.id,
                or_(PlexLibraryItemRecord.section_key.in_(list(fresh)),
                    PlexLibraryItemRecord.section_key.not_in(list(current))),
            ))
            if rows:
                statement = insert(PlexLibraryItemRecord)
                session.execute(statement.on_conflict_do_update(
                    index_elements=["server_id", "rating_key"],
                    set_={name: statement.excluded[name] for name in (
                        "section_key", "kind", "tmdb_id", "imdb_id", "tvdb_id", "synced_at",
                    )},
                ), list(rows.values()))
            session.merge(PlexLibrarySyncRecord(
                server_id=server.id, name=server.name, token_revision=revision, status="ok", synced_at=now,
                sections=json.dumps(current, sort_keys=True),
            ))
        return True

    @staticmethod
    def _check_token(session, ciphertext: bytes) -> None:
        account = session.get(PlexAccount, 1)
        if account is None or account.token_ciphertext != ciphertext:
            raise _TokenChanged

    def clear(self) -> None:
        """Delete the whole stored library."""
        self._clear()

    def _clear(self) -> None:
        with self.session_factory.begin() as session:
            session.execute(delete(PlexLibraryItemRecord))
            session.execute(delete(PlexLibrarySyncRecord))
        self.last_run = None

    def lookup(self, ref: TitleRef, detail: TitleDetail | None, revision: str) -> LibraryStatus:
        """Match a title against the stored copy. Makes no Plex requests."""
        expected = {"tmdb": str(ref.tmdb_id)}
        if detail is not None:
            if detail.external_ids.imdb_id:
                expected["imdb"] = detail.external_ids.imdb_id
            if ref.kind == "tv" and detail.external_ids.tvdb_id:
                expected["tvdb"] = str(detail.external_ids.tvdb_id)
        with self.session_factory() as session:
            syncs = session.scalars(select(PlexLibrarySyncRecord)
                                    .where(PlexLibrarySyncRecord.token_revision == revision)).all()
            if not syncs:
                return "unverified"
            conditions = [PlexLibraryItemRecord.tmdb_id == ref.tmdb_id]
            if "imdb" in expected:
                conditions.append(PlexLibraryItemRecord.imdb_id == expected["imdb"])
            if "tvdb" in expected:
                conditions.append(PlexLibraryItemRecord.tvdb_id == int(expected["tvdb"]))
            rows = session.scalars(select(PlexLibraryItemRecord).where(
                PlexLibraryItemRecord.kind == ref.kind,
                PlexLibraryItemRecord.server_id.in_([sync.server_id for sync in syncs]),
                or_(*conditions),
            )).all()
        for row in rows:
            stored = {provider: str(value) for provider, value in (
                ("tmdb", row.tmdb_id), ("imdb", row.imdb_id), ("tvdb", row.tvdb_id),
            ) if value is not None}
            if ids_match(stored, expected):
                return "found"
        return "unverified" if any(sync.synced_at is None for sync in syncs) else "not_found"

    def has_items_without_tmdb(self, kind: str, revision: str) -> bool:
        """Whether the stored copy has items of this kind that only IMDb or TVDB IDs can match."""
        with self.session_factory() as session:
            servers = select(PlexLibrarySyncRecord.server_id).where(PlexLibrarySyncRecord.token_revision == revision)
            return session.scalar(select(PlexLibraryItemRecord.rating_key).where(
                PlexLibraryItemRecord.kind == kind,
                PlexLibraryItemRecord.tmdb_id.is_(None),
                PlexLibraryItemRecord.server_id.in_(servers),
            ).limit(1)) is not None

    def _connected(self) -> str | None:
        """The connected token's revision, or None; clears the stored copy after a disconnect."""
        with self.session_factory() as session:
            account = session.get(PlexAccount, 1)
            if account is not None and account.status == "connected":
                return token_revision(account.token_ciphertext)
            stored = (session.scalar(select(PlexLibrarySyncRecord.server_id).limit(1)) is not None
                      or session.scalar(select(PlexLibraryItemRecord.server_id).limit(1)) is not None)
        if stored:
            self.clear()
        return None

    async def worker(self, schedule: Callable[[], int]) -> None:
        """Sync on startup, after a token change, when a refresh asks, and whenever the warming interval passes.

        Clears the stored copy after a disconnect.
        """
        last_run: float | None = None
        last_revision: str | None = None
        while True:
            try:
                revision = await asyncio.to_thread(self._connected)
                if revision is None:
                    # Connecting Plex again syncs at the next check, like a startup.
                    last_run = None
                else:
                    interval = await asyncio.to_thread(schedule)
                    now = monotonic()
                    if (last_run is None or revision != last_revision or self.sync_requested
                            or (interval and now >= last_run + interval)):
                        last_run, last_revision = now, revision
                        self.sync_requested = False
                        budget = ProviderBudget()
                        budget.deadline = monotonic() + SYNC_SECONDS
                        await asyncio.to_thread(self.sync, budget)
            except Exception:
                logger.warning("Plex library sync could not run")
            await asyncio.sleep(WARM_TICK_SECONDS)
