"""Opt-in cleanup of verified indexed media; preview never reconciles intents."""
import asyncio
from datetime import timedelta
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError

from .library import DeleteResult, REF
from .models import CastSessionRecord, DownloadJobRecord, LibraryItem, WatchProgressRecord
from .progress import HOUSEHOLD, clock, ref_key, utc_naive
from .settings import load_public_settings
from .storage import STORAGE_LOCK, StorageStatus


class RetentionPolicy(BaseModel):
    kind: Literal["keep", "watched", "age", "low_space"] = "keep"
    grace_seconds: int = Field(default=86400, ge=0, le=365*86400)
    days: int = Field(default=30, ge=1, le=3650)
    completion_threshold: float = Field(default=.95, ge=.5, le=1)


class CleanupResult(DeleteResult):
    pass


class RetentionService:
    def __init__(self, session_factory, library_factory):
        self.session_factory = session_factory
        self.library_factory = library_factory

    def _candidates(self, db, library, now, storage=None):
        settings = load_public_settings(db)
        policy = RetentionPolicy(kind=settings.retention_kind, grace_seconds=settings.retention_grace_seconds,
                                 days=settings.retention_days, completion_threshold=settings.completion_threshold / 100)
        actual = library.storage.status(discover=False)
        if actual.unavailable or (storage is not None and (storage.unavailable or storage.root_id != actual.root_id)):
            return []
        status = storage or actual
        grace = timedelta(seconds=policy.grace_seconds)
        eligible = []
        temporary = []
        for item in library.list_items(reconcile=False):
            if item.state != "ready" or item.root_id != actual.root_id or item.protected or library.is_active(item.id):
                continue
            casts = db.scalars(select(CastSessionRecord).where(CastSessionRecord.item_id == item.id)).all()
            # Failed dispatch never established playback. Every other session
            # must have ended reliably, including an earlier overlapping
            # receiver; an unknown departure is not automatic expiry authority.
            if any(c.active for c in casts):
                continue
            history = [cast for cast in casts if cast.status != "failed"]
            if any(c.status != "ended" or c.started_at is None or c.observed_at is None or
                   c.observed_at <= c.started_at for c in history):
                continue
            # Use terminal chronology, not start order. Local receipt time and
            # HA's ordered departure timestamp both bound the grace interval.
            terminal = lambda cast: max(cast.updated_at,cast.observed_at)
            last_end = max((terminal(c) for c in history),default=None)
            latest_observed = max((c.observed_at for c in history),default=None)
            latest_receipt = max((c.updated_at for c in history),default=None)
            # Across receivers, a delayed event can disagree with receipt
            # order. Never mask a possibly latest partial session in a tie
            # or disagreement: all terminal contenders must be safe.
            latest = [c for c in history if c.observed_at == latest_observed or c.updated_at == latest_receipt]

            def evidence(cast):
                stamp = cast.position_observed_at
                if stamp is None or not cast.started_at <= stamp <= cast.observed_at:
                    return "unknown"
                return cast.watch_status or "unknown"

            key = ref_key(item.ref)
            record = db.get(WatchProgressRecord, (HOUSEHOLD, key))
            unfinished = db.scalar(select(WatchProgressRecord.profile_id).where(
                WatchProgressRecord.ref_key == key, WatchProgressRecord.status == "partial",
                or_(WatchProgressRecord.profile_id != HOUSEHOLD,
                    WatchProgressRecord.legacy_protection_cleared.is_(False))).limit(1))
            if unfinished is not None:
                continue
            jobs = db.scalars(select(DownloadJobRecord).where(or_(
                DownloadJobRecord.library_item_id == item.id,
                DownloadJobRecord.stage_id == item.id))).all()
            if any(j.status != "completed" or j.library_item_id != item.id or j.root_id != item.root_id or
                   REF.validate_json(j.ref_json) != item.ref for j in jobs):
                continue
            is_temp = any(j.intent == "watch_now" for j in jobs)
            # Only item-specific receiver evidence can establish personal playback completion.
            # A private manual mark is not a shared deletion decision.
            personal_completion = (bool(latest) and all(evidence(c) == "watched" for c in latest)
                                   and any(c.profile_id not in (None, HOUSEHOLD) for c in latest))
            if is_temp:
                # Mixed/ambiguous intent, an unknown historical session, or
                # a later partial departure cannot expire a temporary item.
                if (all(j.intent == "watch_now" for j in jobs) and latest and
                    all(evidence(c) != "unknown" for c in history) and
                    all(evidence(c) == "watched" for c in latest) and
                    last_end + grace <= now and (personal_completion or
                        (record is not None and record.status == "watched"))):
                    temporary.append(item)
                continue
            corrected = (record is not None and record.manual and last_end is not None and
                         record.updated_at > last_end and record.status in ("unwatched","watched"))
            # A different copy's global watched checkpoint must not mask an
            # item's latest partial, unknown or unwatched observation.
            if latest and any(evidence(c) in ("partial","unknown") for c in latest) and not corrected:
                continue
            watched = (record is not None and record.status == "watched" and record.watched_at is not None and
                       (not latest or corrected or all(evidence(c) == "watched" for c in latest)))
            completed_at = last_end if personal_completion else record.watched_at if watched else None
            if policy.kind == "age" and utc_naive(item.created_at) + timedelta(days=policy.days) <= now:
                # Opt-in age is independent of watched state for ordinary
                # unplayed files, but never bypasses the exclusions above.
                eligible.append((utc_naive(item.created_at),item))
            elif policy.kind in ("watched","low_space") and completed_at is not None and completed_at + grace <= now:
                eligible.append((completed_at,item))
        ordered = [item for _, item in sorted(eligible, key=lambda pair: (pair[0], pair[1].created_at, pair[1].id))]
        if policy.kind == "low_space":
            target = max((status.total * settings.storage_warning_pct + 99)//100,
                         (status.total * settings.storage_reserve_pct + 99)//100,
                         settings.storage_reserve_bytes)
            deficit = max(0, target - status.free,
                          status.managed - settings.library_cap_bytes if settings.library_cap_bytes is not None else 0)
            deficit -= sum(i.size for i in temporary)
            selected = []
            for item in ordered:
                if deficit <= 0:
                    break
                selected.append(item)
                deficit -= item.size
            ordered = selected
        return sorted(temporary, key=lambda item: (item.created_at, item.id)) + ordered

    def candidates(self, now, storage: StorageStatus | None = None) -> list[LibraryItem]:
        with STORAGE_LOCK, self.session_factory() as db:
            return self._candidates(db, self.library_factory(db), utc_naive(now), storage)

    def run(self, now) -> CleanupResult:
        result = CleanupResult()
        # Bound this pass by its initial preview; refresh selection, policy,
        # progress, capacity, file identity and active pins before every unlink.
        for candidate in self.candidates(now):
            with STORAGE_LOCK, self.session_factory() as db:
                library = self.library_factory(db)
                if candidate not in self._candidates(db, library, utc_naive(now)):
                    continue
                deleted = library.delete([candidate.id], confirmed=True, automatic=True)
                result.deleted.extend(deleted.deleted)
                result.blocked.update(deleted.blocked)
        return result

    async def worker(self):
        while True:
            await asyncio.sleep(60)
            run = asyncio.create_task(asyncio.to_thread(self.run, clock()))
            try:
                await asyncio.shield(run)
            except asyncio.CancelledError:
                try:
                    await run
                except SQLAlchemyError:
                    pass
                raise
            except SQLAlchemyError:
                # A temporarily inaccessible database is not deletion authority.
                pass
