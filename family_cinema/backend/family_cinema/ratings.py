"""Independent, attributed ratings with no source substitution."""
from datetime import UTC, datetime, timedelta
from typing import Callable, Protocol
from unicodedata import normalize

import httpx
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from .catalogue import CatalogueService, ProviderError
from .providers.budget import ProviderBudget
from .models import (
    CatalogueDetailRecord, CatalogueQuery, EpisodeRef, EpisodeSummary, ExternalIds, Page, Rating, RatingCacheRecord,
    RatingKind, RatingSource, RatingStatus, TitleDetail, TitleRef, TitleSummary,
)

RatingRef = TitleRef | EpisodeRef
RatingLookup = Callable[[RatingRef, ExternalIds], list[Rating]]
RATING_LIST = TypeAdapter(list[Rating])
RATING_CACHE_TTL = timedelta(days=7)


class IMDbRatingStore(Protocol):
    @property
    def enabled(self) -> bool: ...

    def rating(self, tconst: str) -> tuple[float, int, datetime, bool] | None: ...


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
                 classification_region: str | None = None, imdb_cache: IMDbRatingStore | None = None,
                 budget: ProviderBudget | None = None):
        self.session = session
        self.catalogue = catalogue
        self.adapters = adapters
        self.classification_region = classification_region
        self.imdb_cache = imdb_cache
        self.budget = budget
        self._details: dict[RatingRef, TitleDetail | EpisodeSummary | None] = {}

    def _detail(self, ref: RatingRef) -> TitleDetail | EpisodeSummary | None:
        if ref not in self._details:
            cached = None if isinstance(ref, EpisodeRef) else self.catalogue.get_cached_detail(ref)
            try:
                if isinstance(ref, EpisodeRef):
                    detail = self.catalogue.episode_detail(ref)
                elif cached is not None and (cached.certifications is not None or not self.catalogue.provider):
                    detail = cached
                else:
                    detail = self.catalogue.detail(ref)
            except ProviderError:
                detail = cached
            self._details[ref] = detail
        return self._details[ref]

    def _dataset_score(self, ref: RatingRef, *, cached_ids_only: bool = False) -> Rating | None:
        if self.imdb_cache is None or not self.imdb_cache.enabled:
            return None
        if cached_ids_only and isinstance(ref, TitleRef):
            detail = self.catalogue.get_cached_detail(ref)
        else:
            detail = self._detail(ref)
        ident = detail.external_ids.imdb_id if detail else None
        row = self.imdb_cache.rating(ident) if ident else None
        if row is None:
            return None
        score, votes, published, stale = row
        return Rating(source="imdb", kind="user", status="known", value=score, scale=10, count=votes,
                      fetched_at=published, stale=stale, provenance="imdb_dataset",
                      source_url=f"https://www.imdb.com/title/{ident}/",
                      attribution="Information courtesy of IMDb (https://www.imdb.com). Used with permission.")

    @staticmethod
    def _valid(adapter: RatingAdapter, ratings: list[Rating]) -> bool:
        return (len(ratings) == len(adapter.kinds)
                and {r.kind for r in ratings} == set(adapter.kinds)
                and all(r.source == adapter.source for r in ratings))

    def get(self, ref: RatingRef, *, force_refresh: bool = False) -> list[Rating]:
        local = self._dataset_score(ref)
        if force_refresh and local is None and not any(
            adapter.configured and not getattr(adapter, "local_only", False) for adapter in self.adapters
        ) and not self.catalogue.provider:
            raise RatingLookupError("not_configured", "Save an OMDb API key in Settings to refresh ratings.")
        regional = self._regional_classification(ref)
        adapters = [adapter for adapter in self.adapters if (regional is None or adapter.source != "omdb")
                    and (local is None or adapter.source != "imdb")]
        result = self._get(ref, adapters, force_refresh=force_refresh)
        if local is not None:
            # Return the snapshot result directly. It must never enter the regular ratings cache.
            result.insert(0, local)
        elif self.imdb_cache is not None and self.imdb_cache.enabled:
            result = [r.model_copy(update={"status": "unknown", "setup": "No matching local IMDb rating."})
                      if r.source == "imdb" and r.status == "not_configured" else r for r in result]
        if self.classification_region is not None and not any(
            r.source == "imdb" and r.kind == "user" and r.status == "known" for r in result
        ):
            detail = self._detail(ref)
            if detail and detail.vote_average is not None and detail.vote_count:
                fetched = datetime.now(UTC)
                if isinstance(ref, TitleRef):
                    row = self.session.get(CatalogueDetailRecord, ("tmdb", ref.kind, ref.tmdb_id))
                    if row is not None:
                        fetched = row.fetched_at.replace(tzinfo=UTC)
                result.append(Rating(source="tmdb", kind="user", status="known", value=detail.vote_average,
                                     scale=10, count=detail.vote_count, source_url=detail.source_url, fetched_at=fetched,
                                     attribution="TMDB user score"))
        result = [rating for rating in result if rating.kind != "classification" or rating.status == "known"]
        if regional:
            result.append(regional)
        return result

    def _regional_classification(self, ref: RatingRef) -> Rating | None:
        region = self.classification_region
        if region is None or isinstance(ref, EpisodeRef) or self.catalogue.provider is None:
            return None
        detail = self._detail(ref)
        if not isinstance(detail, TitleDetail):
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
            if isinstance(ref, EpisodeRef) and getattr(adapter, "cache_group", None) == "omdb":
                # An episode may be renumbered or its external ID corrected.
                # Only reuse an OMDb response for the same currently resolved ID.
                episode = self._detail(ref)
                ids = episode.external_ids if episode else ExternalIds()
                version = f"{version}:{ids.imdb_id or 'missing'}"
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
                detail = self._detail(ref)
                ids = detail.external_ids if detail else ExternalIds()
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
        dataset_enabled = self.imdb_cache is not None and self.imdb_cache.enabled
        if dataset_enabled:
            configured.add("imdb")
        candidates = page.items if required_sources <= configured else []
        wants_imdb = selected[0] == "imdb" and query.min_rating is not None
        limitations = list(page.limitations)
        for item in candidates:
            if self.budget and not self.budget.remaining():
                break
            local = self._dataset_score(item.ref, cached_ids_only=True) if wants_imdb else None
            pending = ([a for a in adapters if a.source in required_sources and a.source != "imdb"]
                       if local else adapters)
            ratings = {(r.source, r.kind): r for r in self._get(item.ref, pending) if r.status == "known"}
            # An existing OMDb fallback lookup may just have resolved this ID.
            # Apply the same preference without issuing another metadata request.
            if wants_imdb and not local and self._details.get(item.ref):
                local = self._dataset_score(item.ref)
            if local:
                ratings[("imdb", "user")] = local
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
        if candidates and self.budget and not self.budget.remaining():
            limitations.append("Provider lookups timed out. These filter results may be incomplete.")
        if query.min_rating is not None:
            limitations.append(f"min_rating: filters {query.rating_source} on this returned page only.")
            if wants_imdb and dataset_enabled:
                limitations.append("Local IMDb ratings require an exact IMDb ID. Opening a title can supply its missing ID.")
        if query.max_age is not None:
            limitations.append("max_age: filters Common Sense Media editorial age on this returned page only, not certification.")
        limitations.append("Titles with unknown requested ratings or age are excluded; provider totals are unfiltered and may include nonmatches on other pages.")
        return page.model_copy(update={"items": items, "limitations": limitations})
