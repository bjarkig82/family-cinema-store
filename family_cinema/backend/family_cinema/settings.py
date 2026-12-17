"""Public settings are deliberately separate from write-only credentials."""
from pathlib import Path
from threading import RLock
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import String, Text, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base
from .storage import SELECTION_PATTERN, GIB

SETTINGS_LOCK = RLock()

RetentionKind = Literal["keep", "watched", "age", "low_space"]

Theme = Literal["auto", "system", "light", "dark"]
PROVIDERS = ("tmdb", "omdb", "common_sense_media")


class Settings(BaseModel):
    data_dir: Path = Path("/data")
    media_root: Path = Path("/media/family_cinema")
    supervisor_token: SecretStr | None = Field(default=None, exclude=True, repr=False)
    core_tls_hostname: str | None = None
    plex_cast_url: str | None = None
    # Local development fallback only. Home Assistant uses the encrypted account
    # managed through Settings -> Flixtor account.
    flixtor_url: str = Field(default="https://flixtor.vip", max_length=255)
    flixtor_email: SecretStr | None = Field(default=None, exclude=True, repr=False)
    flixtor_password: SecretStr | None = Field(default=None, exclude=True, repr=False)
    ingress_only: bool = True
    static_dir: Path | None = None

    @field_validator("flixtor_url")
    @classmethod
    def flixtor_origin(cls, value: str) -> str:
        parsed = urlsplit(value.strip())
        if (parsed.scheme != "https" or not parsed.netloc or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment or parsed.username or parsed.password):
            raise ValueError("Flixtor URL must be an HTTPS origin")
        return f"{parsed.scheme}://{parsed.netloc}"


class ReceiverSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entity_id: str = Field(pattern=r"^media_player\.[a-z0-9_]+$", max_length=255)
    registry_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")


class ServiceSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled_services: list[Annotated[str, Field(max_length=40)]] = Field(max_length=64)

    @field_validator("enabled_services")
    @classmethod
    def known_services(cls, value):
        from .streaming import supported_services
        if len(value) != len(set(value)) or not set(value) <= {item.id for item in supported_services()}:
            raise ValueError("Choose supported streaming services")
        return value


class StreamingPreferences(ServiceSelection):
    enabled_services: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=64)
    netflix_titles: dict[
        Annotated[str, Field(pattern=r"^[A-Z]{2}:(movie|tv):[1-9][0-9]{0,9}$")],
        Annotated[str, Field(pattern=r"^[1-9][0-9]{0,15}$")],
    ] = Field(default_factory=dict, max_length=100)

    @field_validator("netflix_titles")
    @classmethod
    def supported_title_ids(cls, value):
        if any(int(key.rsplit(":", 1)[1]) > 2**31 - 1 for key in value):
            raise ValueError("Invalid saved title identity")
        return value


class PublicSettings(BaseModel):
    @field_validator("preferred_receiver", mode="before")
    @classmethod
    def require_reselection_for_legacy_id(cls, value):
        return None if isinstance(value, str) else value

    preferred_receiver: ReceiverSelection | None = None
    streaming: StreamingPreferences = Field(default_factory=StreamingPreferences)
    theme: Theme = "auto"
    region: str = Field(default="IS", pattern=r"^[A-Z]{2}$")
    availability_cache_hours: int = Field(default=24, ge=1, le=720, strict=True)
    availability_warming_enabled: bool = True
    availability_warming_interval_minutes: int = Field(default=30, ge=5, le=1440, strict=True)
    completion_threshold: int = Field(default=95, ge=50, le=100, strict=True)
    retention_kind: RetentionKind = "keep"
    retention_grace_seconds: int = Field(default=86400, ge=0, le=365*86400, strict=True)
    retention_days: int = Field(default=30, ge=1, le=3650, strict=True)
    storage_selection: str = Field(default="family_cinema", pattern=SELECTION_PATTERN)
    storage_warning_pct: int = Field(default=20, ge=0, le=100, strict=True)
    storage_reserve_pct: int = Field(default=10, ge=0, le=100, strict=True)
    storage_reserve_bytes: int = Field(default=2 * GIB, ge=0, le=2**63 - 1, strict=True)
    library_cap_bytes: int | None = Field(default=None, ge=0, le=2**63 - 1, strict=True)


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preferred_receiver: ReceiverSelection | None = None
    theme: Theme | None = None
    region: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    availability_cache_hours: int | None = Field(default=None, ge=1, le=720, strict=True)
    availability_warming_enabled: bool | None = Field(default=None, strict=True)
    availability_warming_interval_minutes: int | None = Field(default=None, ge=5, le=1440, strict=True)
    completion_threshold: int | None = Field(default=None, ge=50, le=100, strict=True)
    retention_kind: RetentionKind | None = None
    retention_grace_seconds: int | None = Field(default=None, ge=0, le=365*86400, strict=True)
    retention_days: int | None = Field(default=None, ge=1, le=3650, strict=True)
    storage_selection: str | None = Field(default=None, pattern=SELECTION_PATTERN)
    storage_warning_pct: int | None = Field(default=None, ge=0, le=100, strict=True)
    storage_reserve_pct: int | None = Field(default=None, ge=0, le=100, strict=True)
    storage_reserve_bytes: int | None = Field(default=None, ge=0, le=2**63 - 1, strict=True)
    library_cap_bytes: int | None = Field(default=None, ge=0, le=2**63 - 1, strict=True)


class ProviderKeyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: SecretStr = Field(max_length=4096)


class SettingRecord(Base):
    __tablename__ = "app_settings"
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class ProviderKey(Base):
    __tablename__ = "provider_keys"
    provider: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(Text)


def load_public_settings(session: Session) -> PublicSettings:
    record = session.get(SettingRecord, "public", populate_existing=True)
    return PublicSettings.model_validate_json(record.value) if record else PublicSettings()


def get_public_settings(session: Session, settings: Settings) -> dict:
    public = load_public_settings(session)
    configured = set(session.scalars(select(ProviderKey.provider).where(ProviderKey.provider.in_(PROVIDERS))))
    return {
        **public.model_dump(exclude={"streaming"}),
        "media_root": str(settings.media_root.parent / public.storage_selection),
        "provider_keys": {provider: provider in configured for provider in PROVIDERS},
        "acquisition": {"flixtor": "unsupported", "third_party": "disabled"},
    }


def patch_public_settings(session: Session, patch: SettingsPatch) -> None:
    with SETTINGS_LOCK:
        public = load_public_settings(session)
        changes = patch.model_dump(exclude_none=True)
        if "preferred_receiver" in patch.model_fields_set:
            changes["preferred_receiver"] = patch.preferred_receiver
        if "library_cap_bytes" in patch.model_fields_set:
            changes["library_cap_bytes"] = patch.library_cap_bytes
        updated = PublicSettings.model_validate({**public.model_dump(), **changes})
        session.merge(SettingRecord(name="public", value=updated.model_dump_json()))
        session.commit()


def save_streaming_preferences(session: Session, public: PublicSettings, preferences: StreamingPreferences):
    # Caller holds SETTINGS_LOCK and has just read the current household preferences.
    public.streaming = preferences
    session.merge(SettingRecord(name="public", value=public.model_dump_json()))
    session.commit()


def store_provider_key(session: Session, provider: str, key: SecretStr) -> bool:
    value = key.get_secret_value().strip()
    if value:
        session.merge(ProviderKey(provider=provider, key=value))
    elif record := session.get(ProviderKey, provider):
        session.delete(record)
    session.commit()
    return bool(value)


def get_provider_key(session: Session, provider: str) -> SecretStr | None:
    """For backend provider adapters only."""
    record = session.get(ProviderKey, provider)
    return SecretStr(record.key) if record else None
