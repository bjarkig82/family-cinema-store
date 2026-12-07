"""Partner API synchronization and local Common Sense Media review matching."""
import asyncio
from datetime import UTC, datetime, timedelta
import json
import logging
import re
from time import monotonic
from threading import Lock
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
from pydantic import SecretStr
from sqlalchemy import Index, Integer, String, Text, delete, func, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Mapped, Session, mapped_column

from ..catalogue import CatalogueService, ProviderError
from ..db import Base
from ..models import EpisodeRef, ExternalIds, Rating, TitleDetail
from ..ratings import LocalLookupAdapter, RatingRef, normalized_title, unavailable
from ..settings import SettingRecord, get_provider_key, store_provider_key
from .private_http import private_http

PROVIDER = "common_sense_media"
SYNC_SETTING = "common_sense_media_sync"
WRITE_BATCH = 250
REVIEWS = "https://api.commonsense.org/api/v3/reviews"
MESSAGES = {
    "not_configured": "Save a Common Sense Media partner API key first.",
    "connected": "Common Sense Media connection successful.",
    "invalid_key": "Common Sense Media rejected the key. Verify that it has partner access.",
    "rate_limited": "Common Sense Media request limit reached. The app will retry later.",
    "timeout": "Common Sense Media did not respond in time. Try again later.",
    "unavailable": "Common Sense Media did not return usable data. The app will retry later.",
}


class ReviewRecord(Base):
    __tablename__ = "common_sense_reviews"
    __table_args__ = (
        Index("ix_common_sense_reviews_imdb_id", "kind", "imdb_id"),
        Index("ix_common_sense_reviews_tmdb_id", "kind", "tmdb_id"),
        Index("ix_common_sense_reviews_title", "kind", "title_key", "release_year"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(5))
    title_key: Mapped[str] = mapped_column(Text)
    release_year: Mapped[int | None] = mapped_column(Integer)
    updated: Mapped[int] = mapped_column(Integer)
    imdb_id: Mapped[str | None] = mapped_column(String(32))
    tmdb_id: Mapped[int | None] = mapped_column(Integer)
    payload: Mapped[str] = mapped_column(Text)


class CommonSenseAdapter(LocalLookupAdapter):
    source = PROVIDER
    kinds = ("age_guidance",)
    setup = "Save a Common Sense Media partner API key in Settings."

    def __init__(self, lookup=None, *, catalogue: CatalogueService | None = None):
        super().__init__(lookup)
        self.catalogue = catalogue
        self.local_only = catalogue is not None

    @property
    def configured(self) -> bool:
        if self.catalogue is None:
            return super().configured
        return get_provider_key(self.catalogue.session, PROVIDER) is not None

    def get(self, ref: RatingRef, external_ids: ExternalIds) -> list[Rating]:
        if self.catalogue is None:
            return super().get(ref, external_ids)
        if isinstance(ref, EpisodeRef) or not self.configured:
            return unavailable(self, "unknown")
        try:
            title = self.catalogue.get_cached_detail(ref) or self.catalogue.detail(ref)
        except ProviderError:
            return unavailable(self, "unknown")
        row = match_review(self.catalogue.session, title)
        return [Rating.model_validate_json(row.payload)] if row else unavailable(self, "unknown")


def match_review(session: Session, title: TitleDetail) -> ReviewRecord | None:
    reviews = select(ReviewRecord).where(ReviewRecord.kind == title.ref.kind)
    ids = [ReviewRecord.tmdb_id == title.ref.tmdb_id]
    if title.external_ids.imdb_id:
        ids.append(ReviewRecord.imdb_id == title.external_ids.imdb_id)
    def compatible(row: ReviewRecord) -> bool:
        return ((row.tmdb_id is None or row.tmdb_id == title.ref.tmdb_id)
                and (not row.imdb_id or not title.external_ids.imdb_id or row.imdb_id == title.external_ids.imdb_id))

    matched = session.scalars(reviews.where(or_(*ids)).limit(2)).all()
    if matched:
        return matched[0] if len(matched) == 1 and compatible(matched[0]) else None
    if title.year is None:
        return None
    names = {normalized_title(name) for name in (title.title, title.original_title) if name}
    matched = session.scalars(reviews.where(
        ReviewRecord.title_key.in_(names), ReviewRecord.release_year == title.year,
    ).limit(2)).all()
    return matched[0] if len(matched) == 1 and compatible(matched[0]) else None


class SyncError(ValueError):
    def __init__(self, status: str, retry_in: int = 900):
        super().__init__(MESSAGES[status])
        self.status = status
        self.retry_in = retry_in


def object_value(data: dict, key: str) -> dict:
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def audience_age(averages: dict, counts: dict, audience: str):
    age, count = averages.get(audience), counts.get(audience)
    if type(count) is int and count > 0 and type(age) in (int, float) and 0 <= age <= 18:
        return age, count
    return None, None


def release_year(product: dict) -> int | None:
    dates = product.get("releaseDates")
    if not isinstance(dates, list):
        return None
    years = []
    for entry in dates:
        if isinstance(entry, dict) and entry.get("type") in ("theaters", "release") and type(entry.get("date")) is int:
            try:
                years.append(datetime.fromtimestamp(entry["date"], UTC).year)
            except (ValueError, OverflowError, OSError):
                continue
    return min(years, default=None)


def normalize_review(data: dict, kind: str, now: datetime) -> dict | None:
    if not isinstance(data, dict) or data.get("mediaType") != kind:
        return None
    language = data.get("langcode", "en")
    if not isinstance(language, str) or language.split("-", 1)[0].lower() != "en":
        return None
    title = data.get("title")
    url = data.get("url")
    updated = data.get("updated")
    if not isinstance(title, str) or not isinstance(url, str) or type(updated) is not int or not 0 <= updated <= 2**63 - 1:
        return None
    title_key = normalized_title(title)
    path = "movie-reviews" if kind == "movie" else "tv-reviews"
    if not title_key or not re.fullmatch(rf"https://www\.commonsensemedia\.org/{path}/[a-zA-Z0-9_-]+/?", url):
        return None
    try:
        ident = str(UUID(str(data.get("id", ""))))
    except ValueError:
        return None
    product = object_value(data, "product")
    stats = object_value(data, "stats")
    averages = object_value(object_value(stats, "ageRating"), "avg")
    counts = object_value(object_value(stats, "reviewCount"), "count")
    parents_age, parents_count = audience_age(averages, counts, "adult")
    kids_age, kids_count = audience_age(averages, counts, "child")
    age = data.get("ageRating")
    if type(age) is not int or not 2 <= age <= 18:
        age = None
    imdb_id = tmdb_id = None
    references = product.get("references")
    if isinstance(references, list):
        for reference in references:
            if not isinstance(reference, dict):
                continue
            name, value = reference.get("type"), reference.get("value")
            if not isinstance(name, str) or not isinstance(value, str):
                continue
            name = normalized_title(name).replace(" ", "")
            if name in {"imdb", "imdbid"} and re.fullmatch(r"tt[0-9]{7,30}", value):
                imdb_id = value
            if name in {"tmdb", "tmdbid", "themoviedb"} and re.fullmatch(r"[1-9][0-9]{0,9}", value):
                tmdb_id = int(value)
    rating = Rating(
        source=PROVIDER, kind="age_guidance", source_url=url, attribution="Common Sense Media",
        status="known" if any(value is not None for value in (age, parents_age, kids_age)) else "unknown",
        recommended_age=age, parents_age=parents_age, parents_count=parents_count,
        kids_age=kids_age, kids_count=kids_count, fetched_at=now,
    )
    return dict(id=ident, kind=kind, title_key=title_key, release_year=release_year(product),
                updated=updated, imdb_id=imdb_id, tmdb_id=tmdb_id, payload=rating.model_dump_json())


def sync_state(session: Session) -> dict:
    record = session.get(SettingRecord, SYNC_SETTING)
    return json.loads(record.value) if record else {}


def public_sync_state(session: Session, *, configured: bool) -> dict:
    state = sync_state(session)
    status = state.get("status", "pending") if configured else "not_configured"
    return {"status": status, "last_synced_at": state.get("last_synced_at"),
            "has_editorial_ages": state.get("has_editorial_ages", False),
            "message": MESSAGES.get(status) if status not in {"not_configured", "connected"} else None}


class CommonSenseSync:
    def __init__(self, sessions, transport: httpx.AsyncBaseTransport | None):
        self.sessions = sessions
        self.transport = transport
        self.changed = asyncio.Event()
        self.request_lock = asyncio.Lock()
        self.state_lock = Lock()
        self.generation = 0
        self.next_request = 0.0
        self.blocked_until = 0.0

    def _replace_key(self, key: SecretStr):
        with self.state_lock, self.sessions() as session:
            previous = get_provider_key(session, PROVIDER)
            changed = (previous.get_secret_value() if previous else "") != key.get_secret_value().strip()
            if changed:
                session.execute(delete(ReviewRecord))
                session.execute(delete(SettingRecord).where(SettingRecord.name == SYNC_SETTING))
            configured = store_provider_key(session, PROVIDER, key)
            if changed:
                self.generation += 1
            return configured, changed

    async def set_key(self, key: SecretStr) -> bool:
        task = asyncio.create_task(asyncio.to_thread(self._replace_key, key))
        try:
            await asyncio.shield(task)
        finally:
            # The database write may finish after the requester disconnects.
            configured, changed = await task
            if changed:
                self.changed.set()
        return configured

    def _configuration(self):
        with self.state_lock, self.sessions() as session:
            return get_provider_key(session, PROVIDER), sync_state(session), self.generation

    async def _request(self, client: httpx.AsyncClient, params: dict) -> dict:
        async with self.request_lock:
            remaining = self.blocked_until - monotonic()
            if remaining > 0:
                raise SyncError("rate_limited", retry_in=int(remaining) + 1)
            delay = self.next_request - monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self.next_request = monotonic() + .65
            try:
                with private_http():
                    response = await client.get(REVIEWS, params=params)
                if response.status_code in (401, 403):
                    raise SyncError("invalid_key", retry_in=86400)
                if response.status_code == 429:
                    header = response.headers.get("retry-after", "")
                    retry = max(60, int(header)) if re.fullmatch(r"[0-9]{1,9}", header) else 900
                    self.blocked_until = monotonic() + retry
                    raise SyncError("rate_limited", retry_in=retry)
                response.raise_for_status()
                data = response.json()
            except SyncError:
                raise
            except (httpx.TimeoutException, TimeoutError):
                raise SyncError("timeout") from None
            except (httpx.HTTPError, ValueError, OSError):
                raise SyncError("unavailable") from None
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise SyncError("unavailable")
        return data

    def _client(self, key: SecretStr) -> httpx.AsyncClient:
        try:
            return httpx.AsyncClient(transport=self.transport, timeout=15, follow_redirects=False, trust_env=False,
                                     headers={"x-api-key": key.get_secret_value()})
        except ValueError:
            raise SyncError("invalid_key") from None

    async def test_connection(self) -> dict:
        key, _, _ = await asyncio.to_thread(self._configuration)
        status = "not_configured"
        if key:
            try:
                async with self._client(key) as client:
                    await self._request(client, {"mediaType": "movie", "langcode": "en", "size": 1})
                status = "connected"
            except SyncError as error:
                status = error.status
        return {"status": status, "message": MESSAGES[status]}

    async def _pull(self, key: SecretStr, generation: int, since: int | None) -> list[dict]:
        records = []
        now = datetime.now(UTC)
        async with self._client(key) as client:
            for kind in ("movie", "tv"):
                page = 0
                while generation == self.generation:
                    params = {"mediaType": kind, "langcode": "en", "size": 100, "page": page}
                    if since is not None:
                        params["since"] = max(0, since - 1)
                    data = await self._request(client, params)
                    records.extend(record for item in data["data"] if (record := normalize_review(item, kind, now)))
                    pagination = data.get("pagination")
                    if not isinstance(pagination, dict) or "nextPage" not in pagination:
                        raise SyncError("unavailable")
                    next_page = pagination["nextPage"]
                    if next_page is None:
                        break
                    try:
                        cursor = parse_qs(urlsplit(next_page).query).get("page") if isinstance(next_page, str) else None
                    except ValueError:
                        raise SyncError("unavailable") from None
                    page += 1
                    if cursor != [str(page)]:
                        raise SyncError("unavailable")
        return records

    async def run_once(self) -> int | None:
        key, state, generation = await asyncio.to_thread(self._configuration)
        if not key:
            return None
        now = datetime.now(UTC)
        if next_sync := state.get("next_sync"):
            remaining = (datetime.fromisoformat(next_sync) - now).total_seconds()
            if remaining > 0:
                return int(remaining) + 1
        try:
            records = await self._pull(key, generation, state.get("cursor"))
        except SyncError as error:
            records, delay = None, error.retry_in
            state["status"] = error.status
        else:
            delay = 86400
        write = asyncio.create_task(asyncio.to_thread(self._finish, records, generation, state, delay))
        try:
            return await asyncio.shield(write)
        except asyncio.CancelledError:
            await write
            raise

    def _finish(self, records, generation, state, delay):
        # Publish rows and cursor together. Changing credentials clears any old
        # generation, even if its network request was already in flight.
        with self.state_lock, self.sessions() as session:
            if generation != self.generation:
                return 0
            if records is not None:
                if records:
                    table = ReviewRecord.__table__
                    statement = insert(table)
                    upsert = statement.on_conflict_do_update(
                        index_elements=[table.c.id],
                        set_={c.name: statement.excluded[c.name] for c in table.columns if c.name != "id"},
                        where=statement.excluded.updated >= table.c.updated,
                    )
                    connection = session.connection()
                    for offset in range(0, len(records), WRITE_BATCH):
                        connection.execute(upsert, records[offset:offset + WRITE_BATCH])
                editor_age = func.json_extract(ReviewRecord.payload, "$.recommended_age").is_not(None)
                cursor = max((row["updated"] for row in records), default=0)
                state.update(status="ready", last_synced_at=datetime.now(UTC).isoformat(),
                             cursor=max(cursor, state.get("cursor") or 0) or None,
                             has_editorial_ages=session.scalar(select(ReviewRecord.id).where(editor_age).limit(1)) is not None)
            self._save_state(session, state, delay)
            return delay

    @staticmethod
    def _save_state(session: Session, state: dict, delay: int) -> None:
        state["next_sync"] = (datetime.now(UTC) + timedelta(seconds=delay)).isoformat()
        session.merge(SettingRecord(name=SYNC_SETTING, value=json.dumps(state)))
        session.commit()

    async def worker(self) -> None:
        while True:
            self.changed.clear()
            try:
                delay = await self.run_once()
            except SQLAlchemyError:
                logging.getLogger(__name__).warning("Could not update the Common Sense Media review store")
                delay = 900
            try:
                await asyncio.wait_for(self.changed.wait(), timeout=delay)
            except TimeoutError:
                continue
