"""HTTP contract for typed discovery and title/season metadata."""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request

from ..catalogue import CatalogueService, ProviderError
from ..models import CatalogueQuery, EpisodeSummary, Page, TitleDetail, TitleKind, TitleRef, TitleSummary
from ..providers.budget import ProviderBudget
from ..providers.tmdb import TMDBProvider
from ..settings import get_provider_key

router = APIRouter(prefix="/api")


def get_catalogue(request: Request):
    request.state.provider_budget = ProviderBudget()
    with request.app.state.session_factory() as session:
        token = get_provider_key(session, "tmdb")
        provider = TMDBProvider(token, transport=request.app.state.tmdb_transport,
                                budget=request.state.provider_budget) if token else None
        yield CatalogueService(session, provider)


def provider_http_error(error: ProviderError) -> HTTPException:
    return HTTPException(
        status_code=error.http_status,
        detail={"code": error.code, "provider": "tmdb", "message": error.message},
    )


Service = Annotated[CatalogueService, Depends(get_catalogue)]
TMDBID = Annotated[int, Path(gt=0, le=2**31 - 1)]
Season = Annotated[int, Path(ge=0, le=2**31 - 1)]


@router.get("/catalogue", response_model=Page[TitleSummary])
def search_catalogue(query: Annotated[CatalogueQuery, Query()], service: Service, request: Request):
    try:
        from .ratings import ratings_service
        return ratings_service(request, service).filter_page(service.search(query), query)
    except ProviderError as error:
        raise provider_http_error(error) from None


@router.get("/titles/{kind}/{tmdb_id}", response_model=TitleDetail)
def title_detail(kind: TitleKind, tmdb_id: TMDBID, service: Service):
    try:
        return service.detail(TitleRef(kind=kind, tmdb_id=tmdb_id))
    except ProviderError as error:
        raise provider_http_error(error) from None


@router.get("/titles/tv/{tmdb_id}/seasons/{season}", response_model=list[EpisodeSummary])
def season_episodes(tmdb_id: TMDBID, season: Season, service: Service):
    try:
        return service.episodes(TitleRef(kind="tv", tmdb_id=tmdb_id), season)
    except ProviderError as error:
        raise provider_http_error(error) from None
