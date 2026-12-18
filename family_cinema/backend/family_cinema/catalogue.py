"""Catalogue provider contract and durable normalized metadata cache."""
from collections.abc import Callable
from datetime import datetime, UTC
from typing import Protocol

from pydantic import ValidationError
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from .models import (
    CatalogueDetailRecord, CatalogueQuery, CertificationOption, CertificationOptions, EpisodeRef,
    EpisodeSummary, LanguageOption, Page, TitleDetail, TitleKind, TitleRef, TitleSummary,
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


class InvalidCertification(ProviderError):
    code = "invalid_certification"
    http_status = 422

    def __init__(self, region: str, *, has_options: bool):
        self.message = (f"Choose a content rating supported for {region}." if has_options
                        else f"Content rating filters are unavailable for {region}.")


# https://www.kvikmyndaskodun.is/aldursmerkingar/
ICELANDIC_CERTIFICATIONS = tuple(
    CertificationOption(label=label, order=order)
    for order, label in enumerate(("L", "6", "9", "12", "14", "16", "18"))
)
# Icelandic labels are ages. L means suitable for all ages.
ICELANDIC_AGES = {"l": 0, **{label: int(label) for label in ("6", "9", "12", "14", "16", "18")}}
PAGE_FILTER_LIMITATION = "Some filters check this results page. Page totals come from TMDB and may include other titles."


class CatalogueProvider(Protocol):
    provider: str

    def search(self, query: CatalogueQuery, *, movie_certification: tuple[str, str] | None = None) -> Page[TitleSummary]: ...
    def certification_scales(self, kind: TitleKind) -> dict[str, list[CertificationOption]]: ...
    def languages(self) -> list[LanguageOption]: ...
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

    def certification_options(self, kind: TitleKind, region: str) -> CertificationOptions:
        options, _ = self._certification_scale(kind, region)
        return CertificationOptions(region=region, options=options)

    def _certification_scale(self, kind: TitleKind, region: str) -> tuple[list[CertificationOption], bool]:
        options = self._configured().certification_scales(kind).get(region, [])
        if not options and region == "IS":
            return list(ICELANDIC_CERTIFICATIONS), False
        return options, bool(options)

    def languages(self) -> list[LanguageOption]:
        return self._configured().languages()

    def search(self, query: CatalogueQuery, *, region: str | None = None,
               fallback_age: Callable[[TitleDetail], int | None] | None = None) -> Page[TitleSummary]:
        """Search the catalogue. fallback_age gives a minimum age for a title that has no
        Icelandic classification, because TMDB rarely has one."""
        provider = self._configured()
        selected = None
        movie_certification = None
        orders = {}
        age_fallback = None
        if query.max_certification is not None:
            assert region is not None
            options, native = self._certification_scale(query.kind, region)
            orders = {option.label.casefold(): option.order for option in options}
            selected = next((option for option in options
                             if option.label.casefold() == query.max_certification.casefold()), None)
            if selected is None:
                raise InvalidCertification(region, has_options=bool(options))
            if native and query.kind == "movie" and not query.q:
                movie_certification = (region, selected.label)
            if not native and region == "IS" and fallback_age is not None:
                age_fallback = fallback_age
        page = (provider.search(query, movie_certification=movie_certification) if movie_certification
                else provider.search(query))
        runtime = query.max_runtime_minutes if query.q else None
        if selected is None and runtime is None:
            return page
        items = []
        incomplete = False
        for item in page.items:
            try:
                detail = self.detail(item.ref, require_certifications=selected is not None)
            except ProviderError:
                incomplete = True
                continue
            if runtime is not None and (detail.runtime_minutes is None or detail.runtime_minutes > runtime):
                continue
            if selected is not None and region is not None:
                label = (detail.certifications or {}).get(region, "")
                order = orders.get(label.casefold())
                if order is None and age_fallback is not None:
                    age = age_fallback(detail)
                    if age is None or age > ICELANDIC_AGES[selected.label.casefold()]:
                        continue
                elif order is None or order > selected.order:
                    continue
            items.append(item)
        limitations = [*page.limitations]
        if selected is not None:
            if age_fallback is not None:
                limitations.append(f"Content ratings use {region} classifications, or the Screenwise minimum age "
                                   "when a title has none. Titles with neither are excluded.")
            else:
                limitations.append(f"Content ratings use {region} classifications. "
                                   "Titles without a recognized rating are excluded.")
        if PAGE_FILTER_LIMITATION not in limitations:
            limitations.append(PAGE_FILTER_LIMITATION)
        if incomplete:
            limitations.append("Some title details could not be checked. Filter results may be incomplete.")
        return page.model_copy(update={"items": items, "limitations": limitations})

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

    def detail(self, ref: TitleRef, *, require_certifications: bool = True) -> TitleDetail:
        provider = self._configured()
        cached = self.get_cached_detail(ref, provider.provider)
        if cached is not None and (not require_certifications or provider.provider != "tmdb"
                                   or cached.certifications is not None):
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
