"""Stored copy of the Jellyfin library, matched by external IDs instead of live requests."""
import asyncio
from collections.abc import Callable
from datetime import datetime
import logging
from pathlib import Path
import threading
from time import monotonic

import httpx
from sqlalchemy import Index, String, delete, or_, select
from sqlalchemy.orm import Mapped, mapped_column

from .availability import utc_now
from .db import Base
from .jellyfin_account import JellyfinAccount, JellyfinCredentialError, expire_jellyfin_token, read_jellyfin_token
from .models import TitleDetail, TitleRef
from .plex_library import SYNC_SECONDS, WARM_TICK_SECONDS, LibraryStatus, _naive, token_revision
from .providers.budget import ProviderBudget
from .providers.jellyfin import (
    JellyfinAddressError, JellyfinClient, JellyfinItem, JellyfinUnauthorized, JellyfinUnavailable,
)
from .providers.plex import MAX_STORED_ID, ids_match

logger = logging.getLogger(__name__)
IMDB_ID_LENGTH = 16
LIBRARY_NAME_LENGTH = 120


class JellyfinLibraryItemRecord(Base):
    __tablename__ = "jellyfin_library_items"
    __table_args__ = (
        Index("ix_jellyfin_library_tmdb", "kind", "tmdb_id"),
        Index("ix_jellyfin_library_imdb", "kind", "imdb_id"),
        Index("ix_jellyfin_library_tvdb", "kind", "tvdb_id"),
    )

    item_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    library: Mapped[str] = mapped_column(String(LIBRARY_NAME_LENGTH))
    kind: Mapped[str] = mapped_column(String(8))
    tmdb_id: Mapped[int | None]
    imdb_id: Mapped[str | None] = mapped_column(String(IMDB_ID_LENGTH))
    tvdb_id: Mapped[int | None]
    synced_at: Mapped[datetime]


class JellyfinLibrarySyncRecord(Base):
    __tablename__ = "jellyfin_library_sync"

    id: Mapped[int] = mapped_column(primary_key=True)  # always 1: one household server
    server_id: Mapped[str] = mapped_column(String(64))
    token_revision: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(8))
    synced_at: Mapped[datetime | None]


class _ConnectionChanged(Exception):
    """The Jellyfin token or server changed while a sync was running."""


def _number(value: str | None) -> int | None:
    """A numeric ID, or None when it is missing or too large to store."""
    return int(value) if value is not None and value.isdigit() and int(value) <= MAX_STORED_ID else None


def _expected(ref: TitleRef, detail: TitleDetail | None) -> dict[str, str]:
    expected = {"tmdb": str(ref.tmdb_id)}
    if detail is not None:
        if detail.external_ids.imdb_id:
            expected["imdb"] = detail.external_ids.imdb_id
        if ref.kind == "tv" and detail.external_ids.tvdb_id:
            expected["tvdb"] = str(detail.external_ids.tvdb_id)
    return expected


def _stored(row: JellyfinLibraryItemRecord) -> dict[str, str]:
    return {provider: str(value) for provider, value in (
        ("tmdb", row.tmdb_id), ("imdb", row.imdb_id), ("tvdb", row.tvdb_id),
    ) if value is not None}


class JellyfinLibrary:
    def __init__(self, session_factory, client: JellyfinClient, data_dir: Path, *,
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
            account = session.get(JellyfinAccount, 1)
            if account is None or account.status != "connected":
                self._clear()
                return True
            ciphertext, server_id = account.token_ciphertext, account.server_id
            url, device_id, user_id = account.server_url, account.device_id, account.user_id
            try:
                token = read_jellyfin_token(account, self.data_dir)
            except JellyfinCredentialError:
                return False
        revision = token_revision(ciphertext)
        if max_age > 0 and self.last_run is not None:
            last_revision, last_time = self.last_run
            if last_revision == revision and (_naive(self.clock()) - last_time).total_seconds() < max_age:
                return True
        try:
            items = list(self.client.library_items(url, device_id, token, user_id, budget))
            budget.check()
        except JellyfinUnauthorized:
            with self.session_factory.begin() as session:
                expire_jellyfin_token(session, ciphertext)
            self._clear()
            return False
        except (JellyfinUnavailable, JellyfinAddressError, httpx.TimeoutException):
            return self._record_failure(ciphertext, server_id, revision, budget)
        now = _naive(self.clock())
        rows = {item.item_id: self._row(item, now) for item in items}
        try:
            with self.session_factory.begin() as session:
                account = session.get(JellyfinAccount, 1)
                if account is None or account.token_ciphertext != ciphertext or account.server_id != server_id:
                    raise _ConnectionChanged
                session.execute(delete(JellyfinLibraryItemRecord))
                session.add_all(JellyfinLibraryItemRecord(**row) for row in rows.values())
                session.merge(JellyfinLibrarySyncRecord(
                    id=1, server_id=server_id, token_revision=revision, status="ok", synced_at=now,
                ))
        except _ConnectionChanged:
            return False
        self.last_run = (revision, now)
        return True

    def _record_failure(self, ciphertext: bytes, server_id: str, revision: str, budget: ProviderBudget) -> bool:
        """Remember an unreachable server; False when the deadline cut the sync short."""
        try:
            with self.session_factory.begin() as session:
                account = session.get(JellyfinAccount, 1)
                if account is None or account.token_ciphertext != ciphertext or account.server_id != server_id:
                    raise _ConnectionChanged
                row = session.get(JellyfinLibrarySyncRecord, 1)
                if row is None or (row.server_id, row.token_revision) != (server_id, revision):
                    # Rows saved for another server or token must not answer for this one.
                    session.execute(delete(JellyfinLibraryItemRecord))
                    session.merge(JellyfinLibrarySyncRecord(
                        id=1, server_id=server_id, token_revision=revision, status="failed", synced_at=None,
                    ))
                else:
                    row.status = "failed"
        except _ConnectionChanged:
            return False
        # Jellyfin requests report a reached deadline as unavailable, so check the budget itself.
        return bool(budget.remaining())

    @staticmethod
    def _row(item: JellyfinItem, now: datetime) -> dict:
        imdb = item.ids.get("imdb")
        return {
            "item_id": item.item_id, "library": item.library[:LIBRARY_NAME_LENGTH], "kind": item.kind,
            "tmdb_id": _number(item.ids.get("tmdb")),
            "imdb_id": imdb if imdb and len(imdb) <= IMDB_ID_LENGTH else None,
            "tvdb_id": _number(item.ids.get("tvdb")), "synced_at": now,
        }

    def clear(self) -> None:
        """Delete the whole stored library."""
        self._clear()

    def _clear(self) -> None:
        with self.session_factory.begin() as session:
            session.execute(delete(JellyfinLibraryItemRecord))
            session.execute(delete(JellyfinLibrarySyncRecord))
        self.last_run = None

    def _rows(self, session, ref: TitleRef, detail: TitleDetail | None) -> list[JellyfinLibraryItemRecord]:
        expected = _expected(ref, detail)
        conditions = [JellyfinLibraryItemRecord.tmdb_id == ref.tmdb_id]
        if "imdb" in expected:
            conditions.append(JellyfinLibraryItemRecord.imdb_id == expected["imdb"])
        if "tvdb" in expected:
            conditions.append(JellyfinLibraryItemRecord.tvdb_id == int(expected["tvdb"]))
        rows = session.scalars(select(JellyfinLibraryItemRecord).where(
            JellyfinLibraryItemRecord.kind == ref.kind, or_(*conditions),
        ).order_by(JellyfinLibraryItemRecord.item_id)).all()
        return [row for row in rows if ids_match(_stored(row), expected)]

    @staticmethod
    def _sync_record(session, revision: str) -> JellyfinLibrarySyncRecord | None:
        sync = session.get(JellyfinLibrarySyncRecord, 1)
        return sync if sync is not None and sync.token_revision == revision else None

    def lookup(self, ref: TitleRef, detail: TitleDetail | None, revision: str) -> LibraryStatus:
        """Match a title against the stored copy. Makes no Jellyfin requests."""
        with self.session_factory() as session:
            sync = self._sync_record(session, revision)
            if sync is None:
                return "unverified"
            if self._rows(session, ref, detail):
                return "found"
        return "unverified" if sync.synced_at is None else "not_found"

    def candidates(self, ref: TitleRef, detail: TitleDetail | None, revision: str) -> list[str]:
        """Stored item IDs whose IDs match the title, so a lookup can confirm items a search misses."""
        with self.session_factory() as session:
            if self._sync_record(session, revision) is None:
                return []
            return [row.item_id for row in self._rows(session, ref, detail)]

    def has_items_without_tmdb(self, kind: str, revision: str) -> bool:
        """Whether the stored copy has items of this kind that only IMDb or TVDB IDs can match."""
        with self.session_factory() as session:
            if self._sync_record(session, revision) is None:
                return False
            return session.scalar(select(JellyfinLibraryItemRecord.item_id).where(
                JellyfinLibraryItemRecord.kind == kind, JellyfinLibraryItemRecord.tmdb_id.is_(None),
            ).limit(1)) is not None

    def _connected(self) -> str | None:
        """The connected token's revision, or None.

        Clears the stored copy after a disconnect, and when it was saved from another server.
        """
        with self.session_factory() as session:
            account = session.get(JellyfinAccount, 1)
            sync = session.get(JellyfinLibrarySyncRecord, 1)
            connected = account is not None and account.status == "connected"
            revision = token_revision(account.token_ciphertext) if connected else None
            foreign = connected and sync is not None and sync.server_id != account.server_id
            stored = (sync is not None
                      or session.scalar(select(JellyfinLibraryItemRecord.item_id).limit(1)) is not None)
        if stored and (not connected or foreign):
            self.clear()
        return revision

    async def worker(self, schedule: Callable[[], int]) -> None:
        """Sync on startup, after a token change, when a refresh asks, and whenever the warming interval passes.

        Clears the stored copy after a disconnect or when another server answers.
        """
        last_run: float | None = None
        last_revision: str | None = None
        while True:
            try:
                revision = await asyncio.to_thread(self._connected)
                if revision is None:
                    # Connecting Jellyfin again syncs at the next check, like a startup.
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
                logger.warning("Jellyfin library sync could not run")
            await asyncio.sleep(WARM_TICK_SECONDS)
