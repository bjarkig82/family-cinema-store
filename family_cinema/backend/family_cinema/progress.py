"""Exact movie and episode checkpoints scoped to a playback profile."""
import json
import math
import re
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import and_, or_, select

from .catalogue import CatalogueService
from .ha import ACTIVE_STATES, PlayerState, matches_media
from .library import REF
from .models import (
    CastSession, CastSessionRecord, EpisodeRef, HouseholdProfile, MediaRef, PlaybackSource, TitleRef,
    WatchProgress, WatchProgressRecord,
)
from .settings import load_public_settings
from .storage import STORAGE_LOCK

HOUSEHOLD = "household"


class ProgressError(ValueError):
    pass


class WatchHistoryEntry(BaseModel):
    ref: MediaRef
    status: Literal["partial", "watched"]
    position: float | None
    duration: float | None
    updated_at: datetime
    manual: bool
    title: str | None
    source: PlaybackSource | None = Field(default=None, exclude_if=lambda source: source is None)


class WatchHistoryPage(BaseModel):
    items: list[WatchHistoryEntry]
    next_cursor: str | None


def utc_naive(value):
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def clock():
    return utc_naive(datetime.now(UTC))


def position_stamp(cast, event, observed):
    """A position sample has its own HA timestamp; last_updated is not it."""
    stamp = utc_naive(event.position_updated_at) if (
        event.position_updated_at and event.position_updated_at.tzinfo) else None
    if stamp is None or observed is None or cast.started_at is None or not cast.started_at <= stamp <= observed:
        return None
    return stamp


DURATION_TOLERANCE = 0.5


def same_duration(a, b):
    """Stream durations from re-encoded playlists differ by microseconds."""
    return a is not None and b is not None and abs(a - b) <= DURATION_TOLERANCE


def valid_sample(position, duration):
    return (position is not None and duration is not None and math.isfinite(position) and
            math.isfinite(duration) and 0 <= position <= duration and duration > 0)


def ref_key(ref):
    ref = REF.validate_python(ref)
    if isinstance(ref, TitleRef):
        if ref.kind != "movie":
            raise ProgressError("Choose the exact TV episode")
        return f"movie:{ref.tmdb_id}"
    return f"episode:{ref.series.tmdb_id}:{ref.season}:{ref.episode}"


def parse_progress_ref(key: str) -> TitleRef | EpisodeRef:
    if re.fullmatch(r"movie:[1-9][0-9]{0,9}", key):
        return TitleRef(kind="movie", tmdb_id=int(key.split(":")[1]))
    if re.fullmatch(r"episode:[1-9][0-9]{0,9}:(?:0|[1-9][0-9]{0,9}):[1-9][0-9]{0,9}", key):
        _, series, season, episode = key.split(":")
        return EpisodeRef(series=TitleRef(kind="tv", tmdb_id=int(series)),
                          season=int(season), episode=int(episode))
    raise ValueError("Unrecognized progress identity")


class ProgressService:
    def __init__(self, session):
        self.session = session

    def record(self, profile_id, ref):
        if self.session.get(HouseholdProfile, profile_id) is None:
            raise ProgressError("Profile not found")
        return self.session.get(WatchProgressRecord, (profile_id, ref_key(ref)), populate_existing=True)

    def _public(self, profile_id, ref, row):
        fields = ({key: getattr(row, key) for key in ("position", "duration", "status", "updated_at", "source")}
                  if row else {})
        return WatchProgress(profile_id=profile_id, ref=ref, **fields)

    def get(self, profile_id, ref):
        return self._public(profile_id, ref, self.record(profile_id, ref))

    def resume_checkpoint(self, profile_id: str, ref: MediaRef, source: PlaybackSource) -> WatchProgress | None:
        saved = self.get(profile_id, ref)
        if (saved.status == "partial" and saved.source in (None, source) and
                valid_sample(saved.position, saved.duration) and 0 < saved.position < saved.duration):
            return saved
        return None

    def history(self, profile_id: str, *, partial_only: bool, limit: int, cursor: str | None) -> WatchHistoryPage:
        progress = WatchProgressRecord
        statuses = ("partial",) if partial_only else ("partial", "watched")
        query = select(progress).where(progress.profile_id == profile_id, progress.status.in_(statuses))
        if cursor is not None:
            try:
                stamp, key = cursor.split("|", 1)
                updated_at = datetime.fromisoformat(stamp)
                if updated_at.tzinfo is not None:
                    raise ValueError
                parse_progress_ref(key)
            except ValueError:
                raise ProgressError("Invalid watch history cursor") from None
            query = query.where(or_(progress.updated_at < updated_at,
                                   and_(progress.updated_at == updated_at, progress.ref_key > key)))
        rows = self.session.scalars(query.order_by(progress.updated_at.desc(), progress.ref_key).limit(limit + 1)).all()
        refs = [parse_progress_ref(row.ref_key) for row in rows[:limit]]
        titles = [ref.series if isinstance(ref, EpisodeRef) else ref for ref in refs]
        catalogue = CatalogueService(self.session, None)
        details = {title: catalogue.get_cached_detail(title) for title in set(titles)}
        entries = []
        for row, ref, title in zip(rows, refs, titles):
            detail = details[title]
            entries.append(WatchHistoryEntry(
                ref=ref, status=row.status, position=row.position, duration=row.duration,
                updated_at=row.updated_at.replace(tzinfo=UTC), manual=row.manual,
                title=detail.title if detail is not None else None,
                source=row.source,
            ))
        next_cursor = None
        if len(rows) > limit:
            last = rows[limit - 1]
            next_cursor = f"{last.updated_at.isoformat()}|{last.ref_key}"
        return WatchHistoryPage(items=entries, next_cursor=next_cursor)

    def _make(self, profile_id, ref):
        row = WatchProgressRecord(profile_id=profile_id, ref_key=ref_key(ref), status="unknown", updated_at=clock())
        self.session.add(row)
        return row

    def _checkpoint(self, profile_id, ref, stamp, position, duration, status, source):
        row = self.record(profile_id, ref) or self._make(profile_id, ref)
        if row.observed_at is not None and stamp <= row.observed_at:
            return
        row.observed_at = stamp
        row.updated_at = clock()
        row.manual = False
        row.position, row.duration = position, duration
        row.source = source
        if status != "watched":
            row.watched_at = None
        elif row.status != "watched" or row.watched_at is None:
            row.watched_at = row.updated_at
        row.status = status

    def _watch_status(self, position, duration):
        threshold = load_public_settings(self.session).completion_threshold / 100
        return "watched" if position / duration >= threshold else "partial" if position > 0 else "unwatched"

    def observe_remote(self, profile_id: str, ref: MediaRef, event: PlayerState, source: PlaybackSource):
        """Save a position sample already matched to a tracked provider cast."""
        with STORAGE_LOCK:
            self._checkpoint(profile_id, ref, utc_naive(event.position_updated_at), event.position, event.duration,
                             self._watch_status(event.position, event.duration), source)
            self.session.commit()

    def manual_mark(self, profile_id, ref, watched):
        if type(watched) is not bool:
            raise ProgressError("Explicit watched flag required")
        with STORAGE_LOCK:
            row = self.record(profile_id, ref) or self._make(profile_id, ref)
            row.updated_at = clock()
            row.observed_at = max(row.updated_at, row.observed_at or row.updated_at)
            row.status = "watched" if watched else "unwatched"
            row.manual = True
            row.watched_at = row.updated_at if watched else None
            if not watched:
                row.position = row.duration = None
                row.source = None
            self.session.commit()
            return self._public(profile_id, ref, row)

    def observe(self, cast: CastSession, event: PlayerState, *, commit=True, update_checkpoint=True):
        """Consume only a persisted exact verified playback observation.

        Playback invokes this inside its observation transaction, after updating
        its cast record. Do not accept arbitrary receiver state as watch proof.
        """
        with STORAGE_LOCK:
            actual = self.session.get(CastSessionRecord, cast.id)
            observed = utc_naive(event.updated_at) if event.updated_at and event.updated_at.tzinfo else None
            if (actual is None or not actual.active or actual.status not in ACTIVE_STATES or
                actual.status != cast.status or actual.status != event.state or observed is None or
                actual.observed_at != observed or actual.started_at is None or observed <= actual.started_at or
                actual.item_id != cast.item_id or REF.validate_json(actual.ref_json) != cast.ref or
                event.entity_id != actual.receiver_id or event.registry_id != actual.registry_id or
                not matches_media(event.media_id, actual.media_id, json.loads(actual.origins_json))):
                return
            stamp = position_stamp(actual,event,observed)
            prior = actual.position_observed_at
            position,duration = actual.position,actual.duration
            valid = (stamp is not None and valid_sample(position,duration) and
                     event.position == position and event.duration == duration)
            if stamp is not None and prior is not None and stamp <= prior:
                if stamp != prior or not valid:
                    actual.watch_status = "unknown"
                # Repeated identical position timestamp isn't fresh evidence;
                # stale/conflicting samples cannot establish watched.
                if commit:
                    self.session.commit()
                return
            if stamp is not None:
                actual.position_observed_at = stamp
            if valid:
                actual.watch_status = self._watch_status(position, duration)
            else:
                actual.watch_status = "unknown"
            # Independent item-specific evidence is always persisted above;
            # another receiver's newer position must not hide partial/unknown.
            profile_id = actual.profile_id
            if update_checkpoint and valid and profile_id is not None:
                self._checkpoint(profile_id, cast.ref, stamp, position, duration, actual.watch_status, "local")
            # Invalid or undated samples preserve the last valid profile checkpoint.
            if commit:
                self.session.commit()
