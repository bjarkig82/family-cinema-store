"""On-demand availability observations, independent of acquisition or entitlement."""
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from threading import Condition, Lock
from typing import Literal, Protocol

from pydantic import BaseModel, Field
from sqlalchemy import DateTime, String, Text
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .models import Attribution, EpisodeRef, TitleRef
from .providers.budget import ProviderBudget, QUEUE_SECONDS

Ref = TitleRef | EpisodeRef
ObservedStatus = Literal["available", "unavailable", "unknown", "ambiguous"]
Status = Literal["available", "unavailable", "unknown", "ambiguous", "auth_required", "not_checked", "not_configured", "unsupported", "stale", "error"]
Scope = Literal["title", "series", "season", "episode"]
ErrorCode = Literal["provider_error", "provider_not_found", "provider_unauthorized", "provider_rate_limited", "provider_timeout"]
OfferType = Literal["flatrate", "free", "ads", "rent", "buy"]


class WatchOffer(BaseModel):
    id: int = Field(gt=0)
    name: str = Field(min_length=1)
    type: OfferType


class ProviderResult(BaseModel):
    """Status applies only to the stated scope; never implies user entitlement."""
    status: ObservedStatus
    scope: Scope
    offers: list[WatchOffer] = Field(default_factory=list)
    qualities: list[str] | None = None
    link: str | None = None
    attribution: Attribution
    # An application-registered source still independently checks copy permission.
    source_id: str | None = None


class AvailabilityRecord(BaseModel):
    provider: str
    ref: Ref
    region: str
    status: Status
    observed_status: ObservedStatus | None = None
    scope: Scope | None = None
    scope_status: ObservedStatus | None = None
    offers: list[WatchOffer] = Field(default_factory=list)
    qualities: list[str] | None = None
    link: str | None = None
    attribution: Attribution | None = None
    checked_at: datetime | None = None
    expires_at: datetime | None = None
    last_error: ErrorCode | None = None
    retry_after: datetime | None = None
    source_id: str | None = None


class AvailabilityError(Exception):
    def __init__(self, code: ErrorCode = "provider_error", retry_at: datetime | None = None):
        self.code = code
        self.retry_at = retry_at
        super().__init__(code)


class AvailabilityAdapter(Protocol):
    provider: str
    configured: bool

    def check(self, ref: Ref, region: str) -> ProviderResult: ...


class AvailabilityCacheRecord(Base):
    __tablename__ = "availability_cache"
    provider: Mapped[str] = mapped_column(String(64), primary_key=True)
    ref_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    region: Mapped[str] = mapped_column(String(2), primary_key=True)
    payload: Mapped[str] = mapped_column(Text, nullable=False)


class AvailabilityThrottleRecord(Base):
    __tablename__ = "availability_throttle"
    provider: Mapped[str] = mapped_column(String(64), primary_key=True)
    retry_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


def utc_now() -> datetime:
    return datetime.now(UTC)


def ref_key(ref: Ref) -> str:
    if isinstance(ref, EpisodeRef):
        return f"tv:{ref.series.tmdb_id}:{ref.season}:{ref.episode}"
    return f"{ref.kind}:{ref.tmdb_id}"


class AvailabilityCoordinator:
    """An app-wide single-flight registry and per-provider rate-limit gate."""

    def __init__(self):
        self.condition = Condition()
        self._inflight: dict[tuple[str, str, str], Future] = {}
        self._provider_locks = {}
        self.waiters = 0

    @contextmanager
    def provider_lock(self, provider: str, budget: ProviderBudget):
        with self.condition:
            lock = self._provider_locks.setdefault(provider, Lock())
        wait = min(QUEUE_SECONDS, budget.remaining())
        if wait <= 0 or not lock.acquire(timeout=wait):
            raise AvailabilityError("provider_timeout")
        try:
            yield
        finally:
            lock.release()

    def run(self, key: tuple[str, str, str], task: Callable[[], AvailabilityRecord],
            budget: ProviderBudget) -> AvailabilityRecord:
        with self.condition:
            future = self._inflight.get(key)
            if future is None:
                future = self._inflight[key] = Future()
                owner = True
            else:
                owner = False
                self.waiters += 1
                self.condition.notify_all()
        if not owner:
            try:
                return future.result(timeout=min(QUEUE_SECONDS, budget.remaining()))
            except TimeoutError:
                raise AvailabilityError("provider_timeout") from None
            finally:
                with self.condition:
                    self.waiters -= 1
        try:
            # Different references may share the same provider-wide rate limit.
            with self.provider_lock(key[0], budget):
                result = task()
            future.set_result(result)
            return result
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self.condition:
                del self._inflight[key]


class AvailabilityService:
    """Read the durable observation without network I/O, or explicitly refresh it."""

    def __init__(self, session_factory, adapters: list[AvailabilityAdapter], *,
                 cache_hours: int = 24, coordinator: AvailabilityCoordinator | None = None,
                 clock: Callable[[], datetime] = utc_now):
        self.session_factory = session_factory
        self.adapters = {adapter.provider: adapter for adapter in adapters}
        self.cache_hours = cache_hours
        self.coordinator = coordinator or AvailabilityCoordinator()
        self.clock = clock

    def cached_record(self, provider: str, ref: Ref, region: str) -> AvailabilityRecord | None:
        """Read this provider's local observation and recompute expiry under current settings."""
        with self.session_factory() as session:
            cached = session.get(AvailabilityCacheRecord, (provider, ref_key(ref), region))
            if cached is None:
                return None
            record = AvailabilityRecord.model_validate_json(cached.payload)
        if record.checked_at is not None:
            expires = record.checked_at + timedelta(hours=self.cache_hours)
            status = "stale" if record.last_error or self.clock() >= expires else record.observed_status
            return record.model_copy(update={"expires_at": expires, "status": status,
                                            "source_id": record.source_id if status == "available" else None})
        return record

    def _save(self, record: AvailabilityRecord) -> AvailabilityRecord:
        statement = insert(AvailabilityCacheRecord).values(
            provider=record.provider, ref_key=ref_key(record.ref), region=record.region,
            payload=record.model_dump_json(),
        )
        with self.session_factory() as session:
            session.execute(statement.on_conflict_do_update(
                index_elements=["provider", "ref_key", "region"],
                set_={"payload": statement.excluded.payload},
            ))
            session.commit()
        return record

    def _retry_at(self, provider: str) -> datetime | None:
        with self.session_factory() as session:
            throttle = session.get(AvailabilityThrottleRecord, provider)
            return throttle.retry_at.replace(tzinfo=UTC) if throttle else None

    def _set_throttle(self, provider: str, retry_at: datetime) -> None:
        with self.session_factory() as session:
            session.merge(AvailabilityThrottleRecord(provider=provider, retry_at=retry_at.replace(tzinfo=None)))
            session.commit()

    def _refresh(self, adapter: AvailabilityAdapter, ref: Ref, region: str) -> AvailabilityRecord:
        # Recheck after acquiring the provider lock in case authorization changed
        # while this request waited for another refresh or disconnect.
        if not adapter.configured:
            return self._unconfigured(adapter, ref, region)
        cached = self.cached_record(adapter.provider, ref, region)
        now = self.clock()
        try:
            retry_at = self._retry_at(adapter.provider)
            if retry_at is not None and now < retry_at:
                raise AvailabilityError("provider_rate_limited", retry_at)
            result = adapter.check(ref, region)
        except AvailabilityError as error:
            retry_at = error.retry_at
            if error.code == "provider_rate_limited":
                if retry_at is None:
                    retry_at = self.clock() + timedelta(seconds=60)
                self._set_throttle(adapter.provider, retry_at)
            if cached and cached.checked_at is not None:
                return self._save(cached.model_copy(update={
                    "status": "stale", "last_error": error.code, "retry_after": retry_at, "source_id": None,
                }))
            return self._save(AvailabilityRecord(
                provider=adapter.provider, ref=ref, region=region, status="error",
                last_error=error.code, retry_after=retry_at,
            ))
        checked = self.clock()
        exact = result.scope == "episode" if isinstance(ref, EpisodeRef) else (
            result.scope == ("title" if ref.kind == "movie" else "series")
        )
        status = result.status if exact else "unknown"
        return self._save(AvailabilityRecord(
            provider=adapter.provider, ref=ref, region=region, status=status,
            observed_status=status, scope=result.scope, scope_status=result.status,
            source_id=result.source_id if status == "available" else None,
            offers=result.offers, qualities=result.qualities if exact else None,
            link=result.link, attribution=result.attribution, checked_at=checked,
            expires_at=checked + timedelta(hours=self.cache_hours),
        ))

    @staticmethod
    def _unconfigured(adapter: AvailabilityAdapter, ref: Ref, region: str) -> AvailabilityRecord:
        return AvailabilityRecord(provider=adapter.provider, ref=ref, region=region,
                                  status=getattr(adapter, "unconfigured_status", "not_configured"))

    def get(self, ref: Ref, region: str, force_refresh: bool = False, *,
            budget: ProviderBudget | None = None) -> list[AvailabilityRecord]:
        budget = budget or ProviderBudget()
        records = []
        for provider in dict.fromkeys(["tmdb", "flixtor", *self.adapters]):
            adapter = self.adapters.get(provider)
            if adapter is None:
                record = AvailabilityRecord(provider=provider, ref=ref, region=region, status="unsupported")
            elif not adapter.configured:
                record = self._unconfigured(adapter, ref, region)
            elif force_refresh:
                key = (provider, ref_key(ref), region)
                try:
                    record = self.coordinator.run(key, lambda: self._refresh(adapter, ref, region), budget)
                except AvailabilityError as error:
                    # A refresh is still running. A waiting reader must never
                    # overwrite the owner's observation or serve copy permission.
                    cached = self.cached_record(provider, ref, region) if adapter.configured else None
                    if cached and cached.checked_at:
                        record = cached.model_copy(update={"status": "stale", "last_error": error.code,
                                                           "source_id": None})
                    else:
                        record = AvailabilityRecord(provider=provider, ref=ref, region=region, status="error",
                                                    last_error=error.code)
            else:
                record = self.cached_record(provider, ref, region) or AvailabilityRecord(
                    provider=provider, ref=ref, region=region, status="not_checked",
                )
            records.append(record)
        return records
