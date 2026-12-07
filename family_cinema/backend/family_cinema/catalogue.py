"""Catalogue provider contract and durable normalized metadata cache."""
from datetime import datetime, UTC
from typing import Protocol

from pydantic import ValidationError
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from .models import (
    CatalogueDetailRecord, CatalogueQuery, EpisodeRef, EpisodeSummary, Page, TitleDetail,
    TitleRef, TitleSummary,
)


class ProviderError(Exception):
    code = "provider_error"
    message = "The metadata provider could not return valid data."
    http_status = 502


class ProviderNotConfigured(ProviderError):
    code = "provider_not_configured"
    message = "Configure a TMDB API Read Access Token in Settings."
    http_status = 503


class ProviderNotFound(ProviderError):
    code = "not_found"
    message = "The requested title or season was not found."
    http_status = 404


class ProviderUnauthorized(ProviderError):
    code = "provider_unauthorized"
    message = "TMDB rejected the configured API Read Access Token."
    http_status = 502


class ProviderRateLimited(ProviderError):
    code = "provider_rate_limited"
    message = "TMDB is rate limiting requests. Try again later."
    http_status = 503


class CatalogueProvider(Protocol):
    provider: str

    def search(self, query: CatalogueQuery) -> Page[TitleSummary]: ...
    def detail(self, ref: TitleRef) -> TitleDetail: ...
    def episodes(self, ref: TitleRef, season: int) -> list[EpisodeSummary]: ...
    def episode_detail(self, ref: EpisodeRef) -> EpisodeSummary: ...


class CatalogueService:
    def __init__(self, session: Session, provider: CatalogueProvider | None):
        self.session = session
        self.provider = provider

    def _configured(self) -> CatalogueProvider:
        if self.provider is None:
            raise ProviderNotConfigured()
        return self.provider

    def search(self, query: CatalogueQuery) -> Page[TitleSummary]:
        return self._configured().search(query)

    def get_cached_detail(self, ref: TitleRef, provider: str = "tmdb") -> TitleDetail | None:
        record = self.session.get(CatalogueDetailRecord, (provider, ref.kind, ref.tmdb_id))
        if record is not None:
            try:
                detail = TitleDetail.model_validate_json(record.payload)
            except ValidationError:
                return None
            if detail.ref == ref:
                return detail
        return None

    def detail(self, ref: TitleRef) -> TitleDetail:
        provider = self._configured()
        cached = self.get_cached_detail(ref, provider.provider)
        if cached is not None and (provider.provider != "tmdb" or cached.certifications is not None):
            return cached
        detail = provider.detail(ref)
        if detail.ref != ref:
            raise ProviderError()
        statement = insert(CatalogueDetailRecord).values(
            provider=provider.provider, kind=ref.kind, tmdb_id=ref.tmdb_id,
            payload=detail.model_dump_json(), fetched_at=datetime.now(UTC).replace(tzinfo=None),
        )
        self.session.execute(statement.on_conflict_do_update(
            index_elements=["provider", "kind", "tmdb_id"],
            set_={"payload": statement.excluded.payload, "fetched_at": statement.excluded.fetched_at},
        ))
        self.session.commit()
        return detail

    def episodes(self, ref: TitleRef, season: int) -> list[EpisodeSummary]:
        return self._configured().episodes(ref, season)

    def episode_detail(self, ref: EpisodeRef) -> EpisodeSummary:
        return self._configured().episode_detail(ref)
