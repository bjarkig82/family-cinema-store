"""Normalized catalogue types and persisted household identity."""
from datetime import UTC, date, datetime
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base

TitleKind = Literal["movie", "tv"]
CatalogueSort = Literal[
    "popularity.asc", "popularity.desc",
    "release_date.asc", "release_date.desc",
    "vote_average.asc", "vote_average.desc",
]


class TitleRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: TitleKind
    tmdb_id: int = Field(gt=0, le=2**31 - 1, strict=True)


class EpisodeRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    series: TitleRef
    season: int = Field(ge=0, le=2**31 - 1, strict=True)
    episode: int = Field(gt=0, le=2**31 - 1, strict=True)

    @model_validator(mode="after")
    def tv_series_only(self):
        if self.series.kind != "tv":
            raise ValueError("Episodes belong to TV series")
        return self


class Attribution(BaseModel):
    provider: str
    source_url: str
    notice: str


class TitleSummary(BaseModel):
    ref: TitleRef
    title: str = Field(min_length=1)
    year: int | None = None
    release_date: date | None = None
    overview: str = ""
    poster_url: str | None = None
    backdrop_url: str | None = None
    genre_ids: list[int] = Field(default_factory=list)
    popularity: float | None = None
    vote_average: float | None = Field(default=None, ge=0, le=10)
    vote_count: int | None = Field(default=None, ge=0)


class ExternalIds(BaseModel):
    imdb_id: str | None = Field(default=None, pattern=r"^tt[0-9]{7,}$")
    tvdb_id: int | None = Field(default=None, gt=0, strict=True)


class Genre(BaseModel):
    id: int = Field(gt=0)
    name: str


class Credit(BaseModel):
    name: str
    person_id: int = Field(gt=0)
    role: str
    kind: Literal["cast", "crew"]


class SeasonSummary(BaseModel):
    season: int = Field(ge=0)
    name: str
    episode_count: int = Field(ge=0)
    air_date: date | None = None
    poster_url: str | None = None


class TitleDetail(TitleSummary):
    certifications: dict[str, str] | None = None
    original_title: str | None = None
    tagline: str | None = None
    runtime_minutes: int | None = Field(default=None, gt=0)
    episode_runtime_minutes: list[int] = Field(default_factory=list)
    genres: list[Genre] = Field(default_factory=list)
    external_ids: ExternalIds = Field(default_factory=ExternalIds)
    credits: list[Credit] = Field(default_factory=list)
    seasons: list[SeasonSummary] = Field(default_factory=list)
    source_url: str
    attribution: Attribution


class EpisodeSummary(BaseModel):
    ref: EpisodeRef
    tmdb_id: int = Field(gt=0, strict=True)
    title: str
    external_ids: ExternalIds = Field(default_factory=ExternalIds)
    air_date: date | None = None
    overview: str = ""
    runtime_minutes: int | None = Field(default=None, gt=0)
    still_url: str | None = None
    vote_average: float | None = Field(default=None, ge=0, le=10)
    vote_count: int | None = Field(default=None, ge=0)
    source_url: str
    attribution: Attribution


RatingSource = Literal["imdb", "rotten_tomatoes", "metacritic", "common_sense_media", "tmdb", "omdb"]
RatingKind = Literal["user", "critic", "audience", "age_guidance", "classification"]
RatingSelection = Literal["imdb", "rotten_tomatoes_critic", "rotten_tomatoes_audience"]
RatingStatus = Literal["known", "unknown", "not_configured"]


class Rating(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    source: RatingSource
    kind: RatingKind
    value: float | None = Field(default=None, ge=0)
    scale: Literal[10, 100] | None = None
    count: int | None = Field(default=None, ge=0)
    recommended_age: int | None = Field(default=None, ge=0, le=18)
    parents_age: float | None = Field(default=None, ge=0, le=18)
    parents_count: int | None = Field(default=None, gt=0)
    kids_age: float | None = Field(default=None, ge=0, le=18)
    kids_count: int | None = Field(default=None, gt=0)
    certification: str | None = Field(default=None, min_length=1, max_length=32)
    region: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    descriptors: list[str] = Field(default_factory=list)
    source_url: str | None = None
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    status: RatingStatus
    attribution: str | None = None
    provenance: Literal["imdb_dataset"] | None = None
    stale: bool = False
    setup: str | None = None

    @model_validator(mode="after")
    def consistent_source(self):
        expected = {
            "imdb": {"user": 10},
            "rotten_tomatoes": {"critic": 100, "audience": 100},
            "metacritic": {"critic": 100},
            "common_sense_media": {"age_guidance": None},
            "tmdb": {"classification": None, "user": 10},
            "omdb": {"classification": None},
        }[self.source]
        if self.kind not in expected:
            raise ValueError("Unexpected rating kind for source")
        if self.provenance and (self.source != "imdb" or self.status != "known"):
            raise ValueError("Dataset provenance requires a known IMDb score")
        community = (self.parents_age, self.parents_count, self.kids_age, self.kids_count)
        if (self.kind != "age_guidance" or self.status != "known") and any(v is not None for v in community):
            raise ValueError("Community ages require known Common Sense Media guidance")
        if (self.parents_age is None) != (self.parents_count is None) or (self.kids_age is None) != (self.kids_count is None):
            raise ValueError("Community ages require their review counts")
        if self.region is not None and (self.source != "tmdb" or self.certification is None):
            raise ValueError("Only TMDB classifications have a region")
        if self.certification is not None and (self.kind != "classification" or self.status != "known"):
            raise ValueError("A certification requires a known classification")
        if self.status != "known":
            if self.value is not None or self.recommended_age is not None or self.count is not None or self.descriptors:
                raise ValueError("Unavailable ratings must not contain rating data")
            return self
        if self.scale != expected[self.kind]:
            raise ValueError("Incorrect rating scale")
        if not self.source_url or not self.source_url.startswith("https://") or not self.attribution:
            raise ValueError("Known ratings require a source link and attribution")
        if self.kind == "age_guidance":
            if (all(age is None for age in (self.recommended_age, self.parents_age, self.kids_age))
                    or self.value is not None or self.count is not None):
                raise ValueError("Editorial age is not a score")
        elif self.kind == "classification":
            if self.certification is None or any(v is not None for v in (self.value, self.count, self.recommended_age)) or self.descriptors:
                raise ValueError("A classification requires a certification label")
        elif (self.value is None or self.value > self.scale or self.recommended_age is not None
              or self.descriptors):
            raise ValueError("A score must use its own scale, not editorial age")
        return self


class CatalogueQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: TitleKind = "movie"
    q: str | None = Field(default=None, max_length=200)
    genre: int | None = Field(default=None, gt=0, le=2**31 - 1)
    genres: list[Annotated[int, Field(gt=0, le=2**31 - 1)]] = Field(default_factory=list, max_length=32)
    from_year: int | None = Field(default=None, ge=1000, le=9999)
    to_year: int | None = Field(default=None, ge=1000, le=9999)
    original_language: str | None = Field(default=None, pattern=r"^[a-z]{2}$")
    max_runtime_minutes: int | None = Field(default=None, gt=0, le=2**31 - 1)
    sort: CatalogueSort | None = None
    page: int = Field(default=1, ge=1, le=500)
    min_rating: float | None = Field(default=None, ge=0, le=100)
    rating_source: RatingSelection = "imdb"
    max_age: int | None = Field(default=None, ge=0, le=18)
    max_certification: str | None = Field(default=None, min_length=1, max_length=32)

    @property
    def selected_genres(self) -> list[int]:
        return list(dict.fromkeys([*self.genres, *([self.genre] if self.genre is not None else [])]))

    @model_validator(mode="after")
    def validate_filters(self):
        if self.from_year is not None and self.to_year is not None and self.from_year > self.to_year:
            raise ValueError("from_year must not exceed to_year")
        if self.min_rating is not None and self.rating_source == "imdb" and self.min_rating > 10:
            raise ValueError("IMDb ratings use a 0–10 scale")
        if self.kind == "tv" and self.max_runtime_minutes is not None:
            raise ValueError("The runtime filter applies to movies")
        return self


class CertificationOption(BaseModel):
    label: str
    order: int


class CertificationOptions(BaseModel):
    region: str
    options: list[CertificationOption]


class LanguageOption(BaseModel):
    code: str
    name: str


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    page: int = Field(ge=1, le=500)
    total_pages: int = Field(ge=0)
    total_results: int = Field(ge=0)
    attribution: Attribution
    limitations: list[str] = Field(default_factory=list)


class HouseholdProfile(Base):
    __tablename__ = "household_profiles"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    age_limit: Mapped[int | None] = mapped_column(Integer)
    # Start the next episode by itself when a Flixtor or Plex episode cast finishes.
    autoplay_next_episode: Mapped[bool] = mapped_column(server_default=false())


class CatalogueDetailRecord(Base):
    __tablename__ = "catalogue_details"
    __table_args__ = (
        CheckConstraint("kind IN ('movie', 'tv')", name="catalogue_title_kind"),
        CheckConstraint("tmdb_id > 0", name="catalogue_positive_tmdb_id"),
    )
    provider: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(5), primary_key=True)
    tmdb_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class RatingCacheRecord(Base):
    __tablename__ = "rating_cache"
    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    ref_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    version: Mapped[str] = mapped_column(String(128), nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class WatchlistRecord(Base):
    __tablename__ = "watchlist"
    __table_args__ = (
        CheckConstraint("kind IN ('movie', 'tv')", name="watchlist_title_kind"),
        CheckConstraint("tmdb_id > 0", name="watchlist_positive_tmdb_id"),
    )
    profile_id: Mapped[str] = mapped_column(ForeignKey("household_profiles.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(5), primary_key=True)
    tmdb_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    saved_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


MediaRef = TitleRef | EpisodeRef


class LibraryItem(BaseModel):
    id: str
    root_id: str
    relative_path: str
    name: str
    ref: MediaRef
    size: int = Field(ge=0)
    protected: bool = False
    read_only: bool = False
    cast_candidate: bool
    cast_reason: str
    state: Literal["ready", "unavailable", "staging"]
    created_at: datetime


class LibraryRecord(Base):
    __tablename__ = "library_items"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    root_id: Mapped[str] = mapped_column(String(64), index=True)
    relative_path: Mapped[str] = mapped_column(String(120))
    name: Mapped[str] = mapped_column(String(255))
    ref_json: Mapped[str] = mapped_column(Text)
    size: Mapped[int] = mapped_column(Integer)
    protected: Mapped[bool] = mapped_column(Integer, default=False)
    state: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    file_device: Mapped[int] = mapped_column(Integer)
    file_inode: Mapped[int] = mapped_column(Integer)
    # A non-null value binds this ID to the client's original manual transfer.
    manual_expected_size: Mapped[int | None] = mapped_column(Integer)
    # Imported references can only be opened for playback. They never give
    # this installation authority to write, remove or adopt the source root.
    reference_json: Mapped[str | None] = mapped_column(Text)


JobIntent = Literal["watch_now", "watch_and_save", "save_for_later"]
JobStatus = Literal["queued", "running", "cancelling", "finalizing", "uncertain", "completed", "cancelled", "failed"]


class DownloadJob(BaseModel):
    cast_candidate: bool = False
    cast_reason: str = 'Completed managed file unavailable'
    id: str
    ref: MediaRef
    source_id: str
    intent: JobIntent
    status: JobStatus
    received_bytes: int = Field(ge=0)
    expected_bytes: int | None = Field(default=None, gt=0)
    error: str | None = None
    library_item_id: str | None = None
    created_at: datetime


class DownloadJobRecord(Base):
    __tablename__ = "download_jobs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    ref_json: Mapped[str] = mapped_column(Text)
    source_id: Mapped[str] = mapped_column(String(64))
    intent: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(12), index=True)
    received_bytes: Mapped[int] = mapped_column(Integer)
    expected_bytes: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(String(160))
    library_item_id: Mapped[str | None] = mapped_column(String(32))
    stage_id: Mapped[str | None] = mapped_column(String(32))
    root_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(255))
    mime: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime)


class Receiver(BaseModel):
    registry_id: str
    entity_id: str
    name: str
    state: str
    supported_features: int = Field(ge=0)


CastStatus = Literal['waiting', 'starting', 'playing', 'paused', 'buffering', 'unknown', 'ended', 'failed']


class CastSession(BaseModel):
    id: str
    item_id: str | None = None
    job_id: str | None = None
    receiver_id: str
    registry_id: str | None = None
    ref: MediaRef
    status: CastStatus
    active: bool = False  # conservative deletion pin, not proof of playing
    observed_at: datetime | None = None
    position: float | None = None
    duration: float | None = None
    reason: str | None = None
    created_at: datetime
    updated_at: datetime


class CastSessionRecord(Base):
    __tablename__ = 'cast_sessions'
    id: Mapped[str] = mapped_column(String(32),primary_key=True)
    profile_id: Mapped[str | None] = mapped_column(ForeignKey("household_profiles.id", name="fk_cast_profile"))
    item_id: Mapped[str | None] = mapped_column(String(32),index=True)
    job_id: Mapped[str | None] = mapped_column(String(32))
    receiver_id: Mapped[str] = mapped_column(String(255),index=True)
    registry_id: Mapped[str] = mapped_column(String(255))
    ref_json: Mapped[str] = mapped_column(Text)
    media_id: Mapped[str | None] = mapped_column(String(255))
    origins_json: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12))
    active: Mapped[bool] = mapped_column(default=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    position: Mapped[float | None] = mapped_column()
    duration: Mapped[float | None] = mapped_column()
    reason: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    observed_at: Mapped[datetime | None] = mapped_column(DateTime)
    watch_status: Mapped[str | None] = mapped_column(String(12))
    position_observed_at: Mapped[datetime | None] = mapped_column(DateTime)
    loss_at: Mapped[datetime | None] = mapped_column(DateTime)


PlaybackSource = Literal["local", "flixtor", "plex", "jellyfin"]


class WatchProgress(BaseModel):
    profile_id: str
    ref: MediaRef
    position: float | None = None
    duration: float | None = None
    status: Literal["unknown", "unwatched", "partial", "watched"] = "unknown"
    updated_at: datetime | None = None
    source: PlaybackSource | None = Field(default=None, exclude_if=lambda source: source is None)


class WatchProgressRecord(Base):
    __tablename__ = "watch_progress"
    __table_args__ = (Index("ix_watch_progress_ref_status", "ref_key", "status"),)
    profile_id: Mapped[str] = mapped_column(ForeignKey("household_profiles.id", ondelete="CASCADE"), primary_key=True)
    ref_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    position: Mapped[float | None] = mapped_column()
    duration: Mapped[float | None] = mapped_column()
    status: Mapped[str] = mapped_column(String(12))
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    watched_at: Mapped[datetime | None] = mapped_column(DateTime)
    manual: Mapped[bool] = mapped_column(default=False)
    legacy_protection_cleared: Mapped[bool] = mapped_column(server_default=false())
    # The HA event timestamp, distinct from local durable checkpoint time.
    observed_at: Mapped[datetime | None] = mapped_column(DateTime)
    source: Mapped[str | None] = mapped_column(String(12))
