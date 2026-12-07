"""Documented TMDB v3 metadata API, authenticated with the Read Access Token.

No API keys in query strings, redirects, provider error payloads or raw provider
objects in public responses. Search/discover limitations are surfaced explicitly.
"""
import re
from datetime import date
from typing import Annotated

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from ..catalogue import ProviderError, ProviderNotFound, ProviderRateLimited, ProviderUnauthorized
from ..models import (
    Attribution, CatalogueQuery, Credit, EpisodeRef, EpisodeSummary, ExternalIds, Genre,
    Page, SeasonSummary, TitleDetail, TitleKind, TitleRef, TitleSummary,
)

from ..ratings import certification_label
from .budget import ProviderBudget
from .private_http import private_http

TMDB_ATTRIBUTION = Attribution(
    provider="tmdb",
    source_url="https://www.themoviedb.org/",
    notice="This product uses the TMDB API but is not endorsed or certified by TMDB.",
)
PositiveInt = Annotated[int, Field(gt=0)]
NonnegativeInt = Annotated[int, Field(ge=0)]
Vote = Annotated[float, Field(ge=0, le=10)]


class WireModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore", allow_inf_nan=False)


class WireGenre(WireModel):
    id: PositiveInt
    name: str


class WireExternalIds(WireModel):
    imdb_id: str | None = None
    tvdb_id: PositiveInt | None = None


class WireCredit(WireModel):
    id: PositiveInt
    name: str
    character: str = ""
    job: str = ""


class WireCredits(WireModel):
    cast: list[WireCredit] = Field(default_factory=list)
    crew: list[WireCredit] = Field(default_factory=list)


class WireSeason(WireModel):
    season_number: NonnegativeInt
    name: str
    episode_count: NonnegativeInt
    air_date: str | None = None
    poster_path: str | None = None


class WireTitle(WireModel):
    id: PositiveInt
    title: str | None = None
    name: str | None = None
    original_title: str | None = None
    original_name: str | None = None
    overview: str | None = None
    release_date: str | None = None
    first_air_date: str | None = None
    poster_path: str | None = None
    backdrop_path: str | None = None
    genre_ids: list[PositiveInt] = Field(default_factory=list)
    genres: list[WireGenre] = Field(default_factory=list)
    popularity: float | None = None
    vote_average: Vote | None = None
    vote_count: NonnegativeInt | None = None
    runtime: NonnegativeInt | None = None
    episode_run_time: list[NonnegativeInt] = Field(default_factory=list)
    tagline: str | None = None
    imdb_id: str | None = None
    external_ids: WireExternalIds = Field(default_factory=WireExternalIds)
    release_dates: dict | None = None
    content_ratings: dict | None = None
    credits: WireCredits = Field(default_factory=WireCredits)
    seasons: list[WireSeason] = Field(default_factory=list)


class WirePage(WireModel):
    page: PositiveInt
    total_pages: NonnegativeInt
    total_results: NonnegativeInt
    results: list[WireTitle]


class WireEpisode(WireModel):
    id: PositiveInt
    episode_number: PositiveInt
    season_number: NonnegativeInt
    show_id: PositiveInt | None = None
    name: str
    air_date: str | None = None
    overview: str | None = None
    runtime: NonnegativeInt | None = None
    still_path: str | None = None
    vote_average: Vote | None = None
    vote_count: NonnegativeInt | None = None
    external_ids: WireExternalIds = Field(default_factory=WireExternalIds)


class WireEpisodes(WireModel):
    season_number: NonnegativeInt
    episodes: list[WireEpisode]


def parse_date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def image_url(path: str | None, size: str) -> str | None:
    # The documented image CDN accepts file paths, never arbitrary provider URLs.
    if path and re.fullmatch(r"/[A-Za-z0-9_-]+\.[A-Za-z0-9]+", path):
        return f"https://image.tmdb.org/t/p/{size}{path}"
    return None


def title_url(ref: TitleRef) -> str:
    return f"https://www.themoviedb.org/{ref.kind}/{ref.tmdb_id}"


def normalize_episode(raw: WireEpisode, ref: EpisodeRef) -> EpisodeSummary:
    if (raw.season_number != ref.season or raw.episode_number != ref.episode
            or raw.show_id is not None and raw.show_id != ref.series.tmdb_id):
        raise ValueError("Mismatched episode identity")
    return EpisodeSummary(
        ref=ref, tmdb_id=raw.id, title=raw.name, overview=raw.overview or "",
        external_ids=ExternalIds(imdb_id=raw.external_ids.imdb_id, tvdb_id=raw.external_ids.tvdb_id),
        air_date=parse_date(raw.air_date), runtime_minutes=raw.runtime or None,
        still_url=image_url(raw.still_path, "w780"), vote_count=raw.vote_count,
        vote_average=raw.vote_average if raw.vote_count else None,
        source_url=f"{title_url(ref.series)}/season/{ref.season}/episode/{ref.episode}",
        attribution=TMDB_ATTRIBUTION,
    )


def normalize_summary(raw: WireTitle, kind: TitleKind) -> TitleSummary:
    title = raw.title if kind == "movie" else raw.name
    released = parse_date(raw.release_date if kind == "movie" else raw.first_air_date)
    if not title or not title.strip():
        raise ValueError("Missing title")
    return TitleSummary(
        ref=TitleRef(kind=kind, tmdb_id=raw.id),
        title=title, year=released.year if released else None, release_date=released,
        overview=raw.overview or "", poster_url=image_url(raw.poster_path, "w500"),
        backdrop_url=image_url(raw.backdrop_path, "w780"),
        genre_ids=raw.genre_ids or [genre.id for genre in raw.genres],
        popularity=raw.popularity, vote_average=raw.vote_average if raw.vote_count else None,
        vote_count=raw.vote_count,
    )


def certifications(raw: WireTitle, kind: TitleKind) -> dict[str, str]:
    payload = raw.release_dates if kind == "movie" else raw.content_ratings
    results = payload.get("results") if payload else None
    if not isinstance(results, list):
        return {}
    candidates: dict[str, list[tuple[int, str, str]]] = {}
    priorities = {3: 0, 2: 1, 1: 2, 4: 3, 5: 4, 6: 5}
    for item in results:
        if not isinstance(item, dict):
            continue
        region = item.get("iso_3166_1")
        if not isinstance(region, str) or not re.fullmatch(r"[A-Z]{2}", region):
            continue
        entries = item.get("release_dates") if kind == "movie" else [item]
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            label = certification_label(entry.get("certification" if kind == "movie" else "rating"))
            if label is None:
                continue
            release_type = entry.get("type")
            priority = priorities.get(release_type, 6) if type(release_type) is int else 6
            release = entry.get("release_date")
            try:
                released = parse_date(release[:10]) if isinstance(release, str) else None
            except ValueError:
                released = None
            candidates.setdefault(region, []).append((priority, str(released or date.max), label))
    matched = {}
    for region, entries in candidates.items():
        best = min(entries)[:2]
        labels = {entry[2] for entry in entries if entry[:2] == best}
        if len(labels) == 1:
            matched[region] = labels.pop()
    return matched


def normalize_detail(raw: WireTitle, ref: TitleRef) -> TitleDetail:
    if raw.id != ref.tmdb_id:
        raise ValueError("Mismatched title ID")
    summary = normalize_summary(raw, ref.kind)
    credits = [
        Credit(person_id=person.id, name=person.name, role=person.character, kind="cast")
        for person in raw.credits.cast
    ] + [
        Credit(person_id=person.id, name=person.name, role=person.job, kind="crew")
        for person in raw.credits.crew
    ]
    imdb_id = raw.external_ids.imdb_id or (raw.imdb_id if ref.kind == "movie" else None)
    if raw.external_ids.imdb_id and raw.imdb_id and raw.external_ids.imdb_id != raw.imdb_id:
        raise ValueError("Conflicting IMDb IDs")
    return TitleDetail(
        **summary.model_dump(),
        certifications=certifications(raw, ref.kind),
        original_title=raw.original_title if ref.kind == "movie" else raw.original_name,
        tagline=raw.tagline or None,
        runtime_minutes=raw.runtime or None,
        episode_runtime_minutes=[runtime for runtime in raw.episode_run_time if runtime > 0],
        genres=[Genre(id=genre.id, name=genre.name) for genre in raw.genres],
        external_ids=ExternalIds(imdb_id=imdb_id or None, tvdb_id=raw.external_ids.tvdb_id),
        credits=credits,
        seasons=[
            SeasonSummary(
                season=season.season_number, name=season.name, episode_count=season.episode_count,
                air_date=parse_date(season.air_date), poster_url=image_url(season.poster_path, "w500"),
            ) for season in raw.seasons
        ] if ref.kind == "tv" else [],
        source_url=title_url(ref), attribution=TMDB_ATTRIBUTION,
    )


def search_page_filters(items: list[TitleSummary], query: CatalogueQuery, limitations: list[str]) -> list[TitleSummary]:
    if query.genre is not None:
        items = [item for item in items if query.genre in item.genre_ids]
        limitations.append("genre: title search filters only the returned page; totals are unfiltered.")
    if query.from_year is not None or query.to_year is not None:
        items = [
            item for item in items
            if item.year is not None
            and (query.from_year is None or item.year >= query.from_year)
            and (query.to_year is None or item.year <= query.to_year)
        ]
        if query.from_year != query.to_year:
            limitations.append("year range: title search filters only the returned page; totals are unfiltered.")
    if query.sort:
        field, direction = query.sort.split(".")
        values = [item for item in items if getattr(item, field) is not None]
        unknown = [item for item in items if getattr(item, field) is None]
        items = sorted(values, key=lambda item: getattr(item, field), reverse=direction == "desc") + unknown
        limitations.append("sort: title search sorts only the returned page.")
    return items


class ProviderTimeout(ProviderError):
    pass


class TMDBProvider:
    provider = "tmdb"

    def __init__(self, token: SecretStr, *, transport: httpx.BaseTransport | None = None,
                 budget: ProviderBudget | None = None):
        self._token = token
        self._budget = budget
        self._transport = transport

    def _get(self, path: str, params: dict | None = None):
        budget = self._budget or ProviderBudget()
        try:
            with private_http(), httpx.Client(
                base_url="https://api.themoviedb.org/3/",
                headers={"Authorization": f"Bearer {self._token.get_secret_value()}", "Accept": "application/json"},
                transport=self._transport, follow_redirects=False, trust_env=False,
            ) as client, client.stream("GET", path, params=params, timeout=budget.timeout()) as response:
                if response.status_code == 404:
                    raise ProviderNotFound()
                if response.status_code in (401, 403):
                    raise ProviderUnauthorized()
                if response.status_code == 429:
                    raise ProviderRateLimited()
                response.raise_for_status()
                return budget.read_json(response)
        except (httpx.TimeoutException, TimeoutError):
            raise ProviderTimeout() from None
        except (httpx.HTTPError, ValueError, OSError):
            raise ProviderError() from None

    def test_connection(self) -> dict:
        try:
            data = self._get("authentication")
            if not isinstance(data, dict) or data.get("success") is not True:
                raise ProviderError()
        except ProviderUnauthorized:
            return {"status": "invalid_key", "message": "TMDB rejected the API Read Access Token."}
        except ProviderRateLimited:
            return {"status": "rate_limited", "message": "TMDB request limit reached. Try again later."}
        except ProviderTimeout:
            return {"status": "timeout", "message": "TMDB did not respond in time. Try again later."}
        except ProviderError:
            return {"status": "unavailable", "message": "TMDB could not confirm the connection. Try again later."}
        return {"status": "connected", "message": "TMDB connection successful."}

    def search(self, query: CatalogueQuery) -> Page[TitleSummary]:
        params = {"page": str(query.page), "include_adult": "false"}
        date_field = "primary_release_date" if query.kind == "movie" else "first_air_date"
        if query.q:
            path = f"search/{query.kind}"
            params["query"] = query.q
            if query.from_year is not None and query.from_year == query.to_year:
                year_field = "primary_release_year" if query.kind == "movie" else "first_air_date_year"
                params[year_field] = str(query.from_year)
        else:
            path = f"discover/{query.kind}"
            if query.genre is not None:
                params["with_genres"] = str(query.genre)
            if query.from_year is not None:
                params[f"{date_field}.gte"] = f"{query.from_year:04}-01-01"
            if query.to_year is not None:
                params[f"{date_field}.lte"] = f"{query.to_year:04}-12-31"
            sort = query.sort or "popularity.desc"
            params["sort_by"] = sort.replace("release_date.", f"{date_field}.")
        try:
            raw = WirePage.model_validate(self._get(path, params))
            if raw.page != query.page:
                raise ValueError("Mismatched page")
            items = [normalize_summary(item, query.kind) for item in raw.results]
            limitations = []
            if raw.total_pages > 500:
                limitations.append("TMDB allows requests for pages 1–500; provider totals are preserved.")
            if query.q:
                items = search_page_filters(items, query, limitations)
            return Page[TitleSummary](
                items=items, page=raw.page, total_pages=raw.total_pages, total_results=raw.total_results,
                attribution=TMDB_ATTRIBUTION, limitations=limitations,
            )
        except (ValidationError, ValueError):
            raise ProviderError() from None

    def detail(self, ref: TitleRef) -> TitleDetail:
        try:
            certification_path = "release_dates" if ref.kind == "movie" else "content_ratings"
            raw = WireTitle.model_validate(self._get(
                f"{ref.kind}/{ref.tmdb_id}", {"append_to_response": f"external_ids,credits,{certification_path}"},
            ))
            return normalize_detail(raw, ref)
        except (ValidationError, ValueError):
            raise ProviderError() from None

    def episodes(self, ref: TitleRef, season: int) -> list[EpisodeSummary]:
        if ref.kind != "tv" or type(season) is not int or season < 0:
            raise ValueError("A TV reference and nonnegative season are required")
        try:
            raw = WireEpisodes.model_validate(self._get(f"tv/{ref.tmdb_id}/season/{season}"))
            if raw.season_number != season:
                raise ValueError("Mismatched season")
            results = []
            seen = set()
            for episode in raw.episodes:
                episode_ref = EpisodeRef(series=ref, season=season, episode=episode.episode_number)
                if episode_ref in seen:
                    raise ValueError("Duplicate episode identity")
                seen.add(episode_ref)
                results.append(normalize_episode(episode, episode_ref))
            return results
        except (ValidationError, ValueError):
            raise ProviderError() from None

    def episode_detail(self, ref: EpisodeRef) -> EpisodeSummary:
        try:
            path = f"tv/{ref.series.tmdb_id}/season/{ref.season}/episode/{ref.episode}"
            raw = WireEpisode.model_validate(self._get(path, {"append_to_response": "external_ids"}))
            return normalize_episode(raw, ref)
        except (ValidationError, ValueError):
            raise ProviderError() from None
