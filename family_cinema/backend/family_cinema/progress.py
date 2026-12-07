"""Exact household movie/episode checkpoints; no elapsed-time inference."""
import json
import math
from datetime import UTC, datetime

from .ha import ACTIVE_STATES, PlayerState, matches_media
from .library import REF
from .models import CastSession, CastSessionRecord, HouseholdProfile, TitleRef, WatchProgress, WatchProgressRecord
from .settings import load_public_settings
from .storage import STORAGE_LOCK

HOUSEHOLD = "household"


class ProgressError(ValueError):
    pass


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


class ProgressService:
    def __init__(self, session):
        self.session = session

    def record(self, profile_id, ref):
        if self.session.get(HouseholdProfile, profile_id) is None:
            raise ProgressError("Household profile not found")
        return self.session.get(WatchProgressRecord, (profile_id, ref_key(ref)), populate_existing=True)

    def _public(self, profile_id, ref, row):
        fields = ({key: getattr(row, key) for key in ("position", "duration", "status", "updated_at")}
                  if row else {})
        return WatchProgress(profile_id=profile_id, ref=ref, **fields)

    def get(self, profile_id, ref):
        return self._public(profile_id, ref, self.record(profile_id, ref))

    def _make(self, profile_id, ref):
        row = WatchProgressRecord(profile_id=profile_id, ref_key=ref_key(ref), status="unknown", updated_at=clock())
        self.session.add(row)
        return row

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
            self.session.commit()
            return self._public(profile_id, ref, row)

    def observe(self, cast: CastSession, event: PlayerState, *, profile_id=HOUSEHOLD, commit=True, update_household=True):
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
                return self.get(profile_id, cast.ref)
            row = self.record(profile_id, cast.ref)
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
                return self._public(profile_id,cast.ref,row)
            if stamp is not None:
                actual.position_observed_at = stamp
            if valid:
                threshold = load_public_settings(self.session).completion_threshold / 100
                actual.watch_status = ("watched" if position / duration >= threshold else "partial" if position > 0 else "unwatched")
            else:
                actual.watch_status = "unknown"
            # Independent item-specific evidence is always persisted above;
            # another receiver's newer position must not hide partial/unknown.
            if row is None and update_household:
                row = self._make(profile_id,cast.ref)
            if update_household and valid and (row.observed_at is None or stamp > row.observed_at):
                row.observed_at = stamp
                row.updated_at = clock()
                row.manual = False
                row.position,row.duration = position,duration
                previous = row.status
                row.status = actual.watch_status
                if row.status == "watched":
                    if previous != "watched" or row.watched_at is None:
                        row.watched_at = row.updated_at
                else:
                    row.watched_at = None
            # Invalid/undated samples preserve the last valid household checkpoint.
            if commit:
                self.session.commit()
            return self._public(profile_id,cast.ref,row)
