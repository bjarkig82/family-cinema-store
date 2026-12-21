"""Transfer explicitly supported household state without copying credentials or runtime authority."""
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
import json
import re

from sqlalchemy import LargeBinary, cast, func, inspect, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from .media_transfer import MediaTransferError, export_media, import_media, validate_media
from .models import CastSessionRecord, DownloadJobRecord, HouseholdProfile, WatchlistRecord, WatchProgressRecord
from .progress import HOUSEHOLD, parse_progress_ref, ref_key
from .providers.commonsense import SYNC_SETTING
from .providers.mock import GRANT
from .settings import PROVIDERS, ProviderKey, PublicSettings, SettingRecord, Settings
from .state_transfer_models import Checkpoint, Envelope, Preferences, SavedTitle, Snapshot, TransferState
from .storage import STORAGE_LOCK

MAX_TRANSFER_BYTES = 8 * 1024 * 1024
MAX_ROWS = 10000
IMPORT_MARKER = "state_transfer_v1_imported"
FORMAT = "family-cinema-state"
VERSION = 1
SUPPORTED_TABLES = {
    "alembic_version", "app_settings", "provider_keys", "household_profiles",
    "catalogue_details", "rating_cache", "availability_cache", "availability_throttle",
    "common_sense_reviews", "watchlist", "watch_progress", "library_items",
    "download_jobs", "cast_sessions", "flixtor_account", "plex_account",
    "plex_library_items", "plex_library_sync", "discover_availability", "jellyfin_account",
    "jellyfin_library_items", "jellyfin_library_sync",
}


class TransferError(ValueError):
    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field")
        result[key] = value
    return result


def _invalid_number(_):
    raise ValueError("Nonfinite value")


def _load(raw):
    return json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_number)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _parse_archive(raw: bytes) -> TransferState:
    if len(raw) > MAX_TRANSFER_BYTES:
        raise TransferError("The transfer file exceeds the size limit.", 413)
    try:
        archive = _load(raw.decode("utf-8"))
        envelope = Envelope.model_validate(archive)
        digest = sha256(_canonical(archive["state"])).hexdigest()
        if compare_digest(envelope.sha256, digest):
            return envelope.state
    except (ValueError, TypeError, RecursionError, OverflowError):
        pass
    raise TransferError("The transfer format, version or checksum is invalid.")


@contextmanager
def _locked(session: Session):
    # Acquire the writer reservation before eligibility checks. The DB serializes
    # independent processes as well as requests that do not use STORAGE_LOCK.
    with STORAGE_LOCK:
        if session.in_transaction():
            raise TransferError("State transfer requires a fresh database session.", 409)
        try:
            with session.begin():
                session.execute(text("BEGIN IMMEDIATE"))
                if set(inspect(session.connection()).get_table_names()) != SUPPORTED_TABLES or list(
                    session.scalars(text("SELECT version_num FROM alembic_version LIMIT 2"))
                ) != ["0022_jellyfin_library"]:
                    raise TransferError("The database schema is unsupported by this transfer version.", 409)
                yield
        except OperationalError:
            raise TransferError("The database is busy or unavailable. Retry the transfer.", 409) from None
        except MediaTransferError as error:
            raise TransferError(str(error), 409) from None


def _credential_names(session: Session, setting_names: set[str]) -> set[str]:
    # Never instantiate provider key records or read grant values.
    names = set(session.scalars(select(ProviderKey.provider).limit(len(PROVIDERS) + 1)))
    if not names.issubset(PROVIDERS):
        raise TransferError("An unrecognized provider is configured.", 409)
    if GRANT in setting_names:
        names.add("mock_demo")
    return names


def _setting_names(session: Session) -> set[str]:
    names = set(session.scalars(select(SettingRecord.name).limit(MAX_ROWS + 1)))
    known = {"public", "storage_owner", GRANT, SYNC_SETTING, IMPORT_MARKER}
    if len(names) > MAX_ROWS or any(
        name not in known and not re.fullmatch(r"root:[0-9a-f]{56}", name) for name in names
    ):
        raise TransferError("The installation contains settings this transfer version cannot preserve.", 409)
    return names


def _preferences(session: Session) -> Preferences:
    length, = session.execute(select(func.coalesce(func.max(func.length(cast(
        SettingRecord.value, LargeBinary))), 0)).where(SettingRecord.name == "public")).one()
    if length > 8192:
        raise TransferError("The saved preferences exceed the transfer limit.", 409)
    value = session.scalar(select(SettingRecord.value).where(SettingRecord.name == "public"))
    stored = {} if value is None else _load(value)
    defaults = PublicSettings().model_dump(include=set(Preferences.model_fields))
    return Preferences.model_validate({**defaults, **stored})


def _check_profile(session):
    profile = session.get(HouseholdProfile, HOUSEHOLD)
    unknown = session.scalar(select(HouseholdProfile.id).where(
        HouseholdProfile.id != HOUSEHOLD, ~HouseholdProfile.id.regexp_match(r"^[0-9a-f]{32}$")).limit(1))
    if profile is None or profile.name != "Household" or unknown is not None:
        raise TransferError("The installation contains an unsupported household profile.", 409)


def _snapshot(session):
    household = WatchlistRecord.profile_id == HOUSEHOLD
    count, size = session.execute(select(func.count(), func.sum(func.length(cast(
        WatchlistRecord.payload, LargeBinary)))).where(household)).one()
    if count > MAX_ROWS or (size or 0) > MAX_TRANSFER_BYTES:
        raise TransferError("The watchlist exceeds the transfer limit.", 413)
    watchlist = []
    fields = (WatchlistRecord.kind, WatchlistRecord.tmdb_id,
              WatchlistRecord.saved_at, WatchlistRecord.payload)
    for kind, tmdb_id, stamp, raw in session.execute(select(*fields).where(household).order_by(*fields[:2])):
        summary = Snapshot.model_validate(_load(raw))
        if (kind, tmdb_id) != (summary.ref.kind, summary.ref.tmdb_id):
            raise TransferError("The saved watchlist has an inconsistent title identity.", 409)
        watchlist.append(SavedTitle(summary=summary, saved_at=stamp.isoformat()))
    return watchlist


def _checkpoints(session):
    household = WatchProgressRecord.profile_id == HOUSEHOLD
    count = session.scalar(select(func.count()).where(household))
    if count > MAX_ROWS:
        raise TransferError("The playback history exceeds the transfer limit.", 413)
    progress = []
    for row in session.scalars(select(WatchProgressRecord).where(household).order_by(WatchProgressRecord.ref_key)):
        progress.append(Checkpoint(
            ref=parse_progress_ref(row.ref_key), position=row.position, duration=row.duration,
            status=row.status, updated_at=row.updated_at.isoformat(), manual=row.manual, source=row.source,
            watched_at=row.watched_at.isoformat() if row.watched_at else None,
            observed_at=row.observed_at.isoformat() if row.observed_at else None,
        ))
    return progress


def export_state(session: Session, settings: Settings) -> bytes:
    with _locked(session):
        _check_profile(session)
        try:
            state = TransferState(settings=_preferences(session), watchlist=_snapshot(session),
                                  progress=_checkpoints(session), media=export_media(session, settings),
                                  reauthorization=sorted(_credential_names(session, _setting_names(session))))
            body = state.model_dump(mode="json")
            if not state.settings.streaming.enabled_services and not state.settings.streaming.netflix_titles:
                # Preserve compatibility with readers that predate streaming preferences.
                del body["settings"]["streaming"]
                defaults = PublicSettings()
                for name in ("availability_warming_enabled", "availability_warming_interval_minutes"):
                    if body["settings"][name] == getattr(defaults, name):
                        del body["settings"][name]
            result = _canonical({"format": FORMAT, "version": VERSION, "state": body,
                                 "sha256": sha256(_canonical(body)).hexdigest()})
        except (TransferError, MediaTransferError):
            raise
        except (ValueError, TypeError, OverflowError, RecursionError):
            raise TransferError("Some saved data cannot be represented by this transfer version.", 409) from None
        if len(result) > MAX_TRANSFER_BYTES:
            raise TransferError("The household state exceeds the transfer limit.", 413)
        return result


def _destination(session, state):
    _check_profile(session)
    names = _setting_names(session)
    for model in (WatchlistRecord, WatchProgressRecord, CastSessionRecord, DownloadJobRecord):
        if session.scalar(select(1).select_from(model).limit(1)):
            raise TransferError("The destination already contains household activity.", 409)
    if IMPORT_MARKER in names:
        raise TransferError("A transfer has already been applied to this destination.", 409)
    try:
        prefs = _preferences(session)
    except (ValueError, TypeError, RecursionError):
        raise TransferError("Destination settings cannot be verified.", 409) from None
    if prefs.model_dump() != PublicSettings().model_dump(include=set(Preferences.model_fields)):
        raise TransferError("The destination already contains customized settings.", 409)
    existing = _credential_names(session, names)
    required = set(state.reauthorization)
    if existing - required:
        raise TransferError("The destination has a provider absent from the source.", 409)
    return {"counts": {"watchlist": len(state.watchlist), "progress": len(state.progress),
                       "library": len(state.media.items)}, "reauthorization": sorted(required - existing)}


def import_state(session: Session, settings: Settings, raw: bytes, *, preview: bool) -> dict:
    state = _parse_archive(raw)
    with _locked(session):
        report = _destination(session, state)
        if preview:
            validate_media(session, settings, state.media)
            return report
        if report["reauthorization"]:
            raise TransferError("Set up the required providers on the destination before importing.", 409)
        session.merge(SettingRecord(name="public", value=state.settings.model_dump_json()))
        for row in state.watchlist:
            ref = row.summary.ref
            session.add(WatchlistRecord(profile_id=HOUSEHOLD, kind=ref.kind, tmdb_id=ref.tmdb_id,
                                        payload=row.summary.model_dump_json(),
                                        saved_at=datetime.fromisoformat(row.saved_at)))
        for row in state.progress:
            session.add(WatchProgressRecord(
                profile_id=HOUSEHOLD, ref_key=ref_key(row.ref), position=row.position,
                duration=row.duration, status=row.status, manual=row.manual, source=row.source,
                updated_at=datetime.fromisoformat(row.updated_at),
                watched_at=datetime.fromisoformat(row.watched_at) if row.watched_at else None,
                observed_at=datetime.fromisoformat(row.observed_at) if row.observed_at else None,
            ))
        import_media(session, settings, state.media)
        session.add(SettingRecord(name=IMPORT_MARKER, value="1"))
        return report
