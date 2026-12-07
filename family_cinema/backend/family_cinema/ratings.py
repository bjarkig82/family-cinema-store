"""Independent, attributed ratings with no source substitution."""
from datetime import UTC, datetime, timedelta
from typing import Callable, Protocol
from unicodedata import normalize

import httpx
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from .catalogue import CatalogueService, ProviderError
from .models import (
    CatalogueQuery, EpisodeRef, ExternalIds, Page, Rating, RatingCacheRecord,
    RatingKind, RatingSource, RatingStatus, TitleRef, TitleSummary,
)

RatingRef = TitleRef | EpisodeRef
RatingLookup = Callable[[RatingRef, ExternalIds], list[Rating]]
RATING_LIST = TypeAdapter(list[Rating])
RATING_CACHE_TTL = timedelta(days=7)


class RatingLookupError(ValueError):
    """A sanitized provider failure with a user-facing diagnostic."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def normalized_title(title: str) -> str:
    folded = normalize("NFKC", title).casefold()
    return " ".join("".join(character if character.isalnum() else " " for character in folded).split())


def certification_label(value: object) -> str | None:
    if isinstance(value, str):
        label = value.strip()
        if 0 < len(label) <= 32 and label.casefold() not in {"n/a", "not rated", "unrated", "nr", "unknown"}:
            return label
    return None


def ref_key(ref: RatingRef) -> str:
    if isinstance(ref, EpisodeRef):
        return f"tv:{ref.series.tmdb_id}:{ref.season}:{ref.episode}"
    return f"{ref.kind}:{ref.tmdb_id}"


class RatingAdapter(Protocol):
    source: RatingSource
    kinds: tuple[RatingKind, ...]
    setup: str
    configured: bool
    version: str

    def get(self, ref: RatingRef, external_ids: ExternalIds) -> list[Rating]: ...


def unavailable(adapter: RatingAdapter, status: RatingStatus) -> list[Rating]:
    return [
        Rating(source=adapter.source, kind=kind, status=status,
               setup=adapter.setup if status == "not_configured" else None)
        for kind in adapter.kinds
    ]


class LocalLookupAdapter:
    """Contract for integration fixtures, not a provider network implementation."""

    def __init__(self, lookup: RatingLookup | None = None):
        self._lookup = lookup

    @property
    def configured(self) -> bool:
        return self._lookup is not None

    @property
    def version(self) -> str:
        return "local-lookup-v1"

    def get(self, ref: RatingRef, external_ids: ExternalIds) -> list[Rating]:
        if self._lookup is None:
            return unavailable(self, "not_configured")
        return self._lookup(ref, external_ids)


class RatingsService:
    def __init__(self, session: Session, catalogue: CatalogueService, adapters: list[RatingAdapter],
                 classification_region: str | None = None):
        self.session = session
        self.catalogue = catalogue
        self.adapters = adapters
        self.classification_region = classification_region

    def _external_ids(self, ref: RatingRef) -> ExternalIds:
        # The episode contract currently exposes no episode IMDb ID. Never reuse the series ID.
        if isinstance(ref, EpisodeRef):
            return ExternalIds()
        try:
            detail = self.catalogue.get_cached_detail(ref) or self.catalogue.detail(ref)
            return detail.external_ids
        except ProviderError:
            return ExternalIds()

    @staticmethod
    def _valid(adapter: RatingAdapter, ratings: list[Rating]) -> bool:
        return (len(ratings) == len(adapter.kinds)
                and {r.kind for r in ratings} == set(adapter.kinds)
                and all(r.source == adapter.source for r in ratings))

    def get(self, ref: RatingRef, *, force_refresh: bool = False) -> list[Rating]:
        if force_refresh and not any(
            adapter.configured and not getattr(adapter, "local_only", False) for adapter in self.adapters
        ):
            raise RatingLookupError("not_configured", "Save an OMDb API key in Settings to refresh ratings.")
        regional = self._regional_classification(ref)
        adapters = [adapter for adapter in self.adapters if regional is None or adapter.source != "omdb"]
        result = self._get(ref, adapters, force_refresh=force_refresh)
        result = [rating for rating in result if rating.kind != "classification" or rating.status == "known"]
        if regional:
            result.append(regional)
        return result

    def _regional_classification(self, ref: RatingRef) -> Rating | None:
        region = self.classification_region
        if region is None or isinstance(ref, EpisodeRef) or self.catalogue.provider is None:
            return None
        try:
            detail = self.catalogue.detail(ref)
        except ProviderError:
            return None
        label = (detail.certifications or {}).get(region)
        if label:
            return Rating(source="tmdb", kind="classification", status="known", certification=label,
                          region=region, source_url=detail.source_url, attribution="TMDB")
        return None

    def _get(self, ref: RatingRef, adapters: list[RatingAdapter], *, force_refresh: bool = False) -> list[Rating]:
        key = ref_key(ref)
        result = []
        ids = None
        for adapter in adapters:
            if not adapter.configured:
                result.extend(unavailable(adapter, "not_configured"))
                continue
            if getattr(adapter, "local_only", False):
                result.extend(adapter.get(ref, ExternalIds()))
                continue
            version = adapter.version
            cached = None if force_refresh else self.session.get(RatingCacheRecord, (adapter.source, key))
            if cached and cached.version == version and cached.fetched_at > (
                datetime.now(UTC).replace(tzinfo=None) - RATING_CACHE_TTL
            ):
                try:
                    previous = RATING_LIST.validate_json(cached.payload)
                    if self._valid(adapter, previous):
                        result.extend(previous)
                        continue
                except ValidationError:
                    pass
            if ids is None:
                ids = self._external_ids(ref)
            successful = False
            try:
                ratings = RATING_LIST.validate_python(adapter.get(ref, ids))
                if not self._valid(adapter, ratings):
                    raise ValueError("Mismatched source or kinds")
                successful = True
            except RatingLookupError as error:
                if force_refresh:
                    raise
                ratings = [r.model_copy(update={"setup": str(error)}) for r in unavailable(adapter, "unknown")]
            except (TimeoutError, OSError, httpx.HTTPError, ValueError):
                if force_refresh:
                    raise RatingLookupError("unavailable", "Could not refresh ratings. Try again later.") from None
                ratings = unavailable(adapter, "unknown")
            # Cache valid OMDb replies even if a score is missing; retry failed lookups.
            if successful and (getattr(adapter, "cache_missing", False) or all(r.status == "known" for r in ratings)):
                statement = insert(RatingCacheRecord).values(
                    source=adapter.source, ref_key=key, version=version,
                    payload=RATING_LIST.dump_json(ratings).decode("utf-8"),
                    fetched_at=datetime.now(UTC).replace(tzinfo=None),
                )
                self.session.execute(statement.on_conflict_do_update(
                    index_elements=["source", "ref_key"],
                    set_={field: getattr(statement.excluded, field) for field in ("version", "payload", "fetched_at")},
                ))
                self.session.commit()
            result.extend(ratings)
        return result

    def filter_page(self, page: Page[TitleSummary], query: CatalogueQuery) -> Page[TitleSummary]:
        if query.min_rating is None and query.max_age is None:
            return page
        selected = {
            "imdb": ("imdb", "user"),
            "rotten_tomatoes_critic": ("rotten_tomatoes", "critic"),
            "rotten_tomatoes_audience": ("rotten_tomatoes", "audience"),
        }[query.rating_source]
        required_sources = set()
        if query.min_rating is not None:
            required_sources.add(selected[0])
        if query.max_age is not None:
            required_sources.add("common_sense_media")
        adapters = [adapter for adapter in self.adapters if adapter.source in required_sources]
        # Populate every rating available in the same upstream response so opening
        # a card after filtering does not fetch its other rating a second time.
        groups = {group for adapter in adapters if (group := getattr(adapter, "cache_group", None))}
        if groups:
            adapters = [
                adapter for adapter in self.adapters
                if adapter.source in required_sources or getattr(adapter, "cache_group", None) in groups
            ]
        items = []
        # An absent required source cannot match. Avoid detail lookups when the filter
        # is known to be impossible, and never query unrelated enrichment sources.
        configured = {adapter.source for adapter in adapters if adapter.configured}
        candidates = page.items if required_sources <= configured else []
        for item in candidates:
            ratings = {(r.source, r.kind): r for r in self._get(item.ref, adapters) if r.status == "known"}
            score = ratings.get(selected)
            age = ratings.get(("common_sense_media", "age_guidance"))
            if query.min_rating is not None and (
                score is None or score.value is None or score.value < query.min_rating
            ):
                continue
            if query.max_age is not None and (
                age is None or age.recommended_age is None or age.recommended_age > query.max_age
            ):
                continue
            items.append(item)
        limitations = list(page.limitations)
        if query.min_rating is not None:
            limitations.append(f"min_rating: filters {query.rating_source} on this returned page only.")
        if query.max_age is not None:
            limitations.append("max_age: filters Common Sense Media editorial age on this returned page only, not certification.")
        limitations.append("Titles with unknown requested ratings or age are excluded; provider totals are unfiltered and may include nonmatches on other pages.")
        return page.model_copy(update={"items": items, "limitations": limitations})
