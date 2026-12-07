"""Version-one portable state. Extend deliberately when a transferable field changes."""
from datetime import date, datetime
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .media_transfer import MediaManifest
from .models import EpisodeRef, TitleRef
from .settings import ReceiverSelection, RetentionKind, StreamingPreferences, Theme
from .storage import SELECTION_PATTERN


class TransferModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Preferences(TransferModel):
    streaming: StreamingPreferences = Field(default_factory=StreamingPreferences)
    preferred_receiver: ReceiverSelection | None
    theme: Theme
    region: str = Field(pattern=r"^[A-Z]{2}$")
    availability_cache_hours: int = Field(ge=1, le=720)
    completion_threshold: int = Field(ge=50, le=100)
    retention_kind: RetentionKind
    retention_grace_seconds: int = Field(ge=0, le=365 * 86400)
    retention_days: int = Field(ge=1, le=3650)
    storage_selection: str = Field(pattern=SELECTION_PATTERN, max_length=100)
    storage_warning_pct: int = Field(ge=0, le=100)
    storage_reserve_pct: int = Field(ge=0, le=100)
    storage_reserve_bytes: int = Field(ge=0, le=2**63-1)
    library_cap_bytes: int | None = Field(ge=0, le=2**63-1)


ImageURL = Annotated[str, Field(max_length=350, pattern=(
    r"^https://image\.tmdb\.org/t/p/(w500|w780)/[a-zA-Z0-9_-]+\.[a-zA-Z0-9]+$"
))]
PositiveID = Annotated[int, Field(gt=0, le=2**31-1)]


class Snapshot(TransferModel):
    ref: TitleRef
    title: str = Field(min_length=1, max_length=1024)
    year: int | None = Field(ge=1, le=9999)
    release_date: str | None = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    overview: str = Field(max_length=16000)
    poster_url: ImageURL | None
    backdrop_url: ImageURL | None
    genre_ids: list[PositiveID] = Field(max_length=128)
    popularity: float | None
    vote_average: float | None = Field(ge=0, le=10)
    vote_count: int | None = Field(ge=0, le=2**31-1)

    @field_validator("release_date")
    @classmethod
    def valid_date(cls, value):
        if value is not None:
            date.fromisoformat(value)
        return value


Timestamp = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?$", max_length=26)]


class SavedTitle(TransferModel):
    summary: Snapshot
    saved_at: Timestamp

    @field_validator("saved_at")
    @classmethod
    def valid_time(cls, value):
        datetime.fromisoformat(value)
        return value


class Checkpoint(TransferModel):
    ref: TitleRef | EpisodeRef
    position: float | None = Field(ge=0)
    duration: float | None = Field(gt=0)
    status: Literal["unknown", "unwatched", "partial", "watched"]
    updated_at: Timestamp
    watched_at: Timestamp | None
    manual: bool
    observed_at: Timestamp | None

    @model_validator(mode="after")
    def valid_checkpoint(self):
        if isinstance(self.ref, TitleRef) and self.ref.kind != "movie":
            raise ValueError("Progress requires a movie or episode")
        if ((self.position is None) != (self.duration is None)
                or self.position is not None and self.position > self.duration):
            raise ValueError("Invalid playback sample")
        for timestamp in (self.updated_at, self.watched_at, self.observed_at):
            if timestamp is not None:
                datetime.fromisoformat(timestamp)
        return self


ProviderName = Literal["tmdb", "omdb", "common_sense_media", "mock_demo"]


class TransferState(TransferModel):
    settings: Preferences
    watchlist: list[SavedTitle] = Field(max_length=10000)
    progress: list[Checkpoint] = Field(max_length=10000)
    media: MediaManifest
    reauthorization: list[ProviderName] = Field(max_length=4)

    @model_validator(mode="after")
    def unique_entries(self):
        for entries in ([row.summary.ref for row in self.watchlist],
                        [row.ref for row in self.progress], self.reauthorization):
            if len(set(entries)) != len(entries):
                raise ValueError("Duplicate transfer identity")
        return self


class Envelope(TransferModel):
    format: Literal["family-cinema-state"]
    version: int = Field(ge=1, le=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    state: TransferState


def parse_progress_ref(key: str) -> TitleRef | EpisodeRef:
    if re.fullmatch(r"movie:[1-9][0-9]{0,9}", key):
        return TitleRef(kind="movie", tmdb_id=int(key.split(":")[1]))
    if re.fullmatch(r"episode:[1-9][0-9]{0,9}:(?:0|[1-9][0-9]{0,9}):[1-9][0-9]{0,9}", key):
        _, series, season, episode = key.split(":")
        return EpisodeRef(series=TitleRef(kind="tv", tmdb_id=int(series)),
                          season=int(season), episode=int(episode))
    raise ValueError("Unrecognized progress identity")
