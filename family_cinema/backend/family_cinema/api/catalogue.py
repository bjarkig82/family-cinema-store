"""HTTP contract for typed discovery and title/season metadata."""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request

from ..age_policy import TitleAgePolicy
from ..catalogue import CatalogueService, ProviderError
from ..identity import account
from ..models import (
    CatalogueQuery, CertificationOptions, EpisodeSummary, HouseholdProfile, LanguageOption, Page, TitleDetail,
    TitleKind, TitleRef, TitleSummary,
)
from ..providers.budget import ProviderBudget
from ..providers.tmdb import TMDBProvider
from ..settings import get_provider_key, load_public_settings

router = APIRouter(prefix="/api")


def catalogue_for(state, session, budget: ProviderBudget) -> CatalogueService:
    token = get_provider_key(session, "tmdb")
    provider = TMDBProvider(token, transport=state.tmdb_transport, budget=budget,
                            options_cache=state.tmdb_options_cache) if token else None
    return CatalogueService(session, provider)


def get_catalogue(request: Request):
    request.state.provider_budget = ProviderBudget()
    with request.app.state.session_factory() as session:
        yield catalogue_for(request.app.state, session, request.state.provider_budget)


def provider_http_error(error: ProviderError) -> HTTPException:
    return HTTPException(
        status_code=error.http_status,
        detail={"code": error.code, "provider": "tmdb", "message": error.message},
    )


Service = Annotated[CatalogueService, Depends(get_catalogue)]


def get_age_policy(request: Request, service: Service) -> TitleAgePolicy:
    profile = service.session.get(HouseholdProfile, account(request).id)
    return TitleAgePolicy(profile.age_limit if profile else None, service,
                          request.app.state.screenwise, request.state.provider_budget)


AgePolicy = Annotated[TitleAgePolicy, Depends(get_age_policy)]


def recheck_age_limit(request: Request, age: TitleAgePolicy) -> None:
    with request.app.state.session_factory() as session:
        profile = session.get(HouseholdProfile, account(request).id)
        if (profile.age_limit if profile else None) != age.limit:
            raise HTTPException(409, "This account’s age limit changed. Open the title again.")


def screenwise_age(request: Request, service: CatalogueService):
    def age(detail: TitleDetail) -> int | None:
        guidance = request.app.state.screenwise.guidance(service.session, detail, request.state.provider_budget)
        return guidance.age_low if guidance is not None else None
    return age


TMDBID = Annotated[int, Path(gt=0, le=2**31 - 1)]
Season = Annotated[int, Path(ge=0, le=2**31 - 1)]


@router.get("/catalogue", response_model=Page[TitleSummary])
def search_catalogue(query: Annotated[CatalogueQuery, Query()], service: Service, request: Request, age: AgePolicy):
    try:
        from .ratings import ratings_service
        region = load_public_settings(service.session).region if query.max_certification is not None else None
        page = service.search(query, region=region, fallback_age=screenwise_age(request, service))
        if age.limit is not None:
            page = page.model_copy(update={
                "items": age.filter(page.items),
                "limitations": [*page.limitations, "This account only shows titles within its age limit."],
            })
        return ratings_service(request, service).filter_page(page, query)
    except ProviderError as error:
        raise provider_http_error(error) from None


@router.get("/catalogue/certifications", response_model=CertificationOptions)
def catalogue_certifications(kind: TitleKind, service: Service):
    try:
        return service.certification_options(kind, load_public_settings(service.session).region)
    except ProviderError as error:
        raise provider_http_error(error) from None


@router.get("/catalogue/languages", response_model=list[LanguageOption])
def catalogue_languages(service: Service):
    try:
        return service.languages()
    except ProviderError as error:
        raise provider_http_error(error) from None


@router.get("/titles/{kind}/{tmdb_id}", response_model=TitleDetail)
def title_detail(kind: TitleKind, tmdb_id: TMDBID, service: Service, age: AgePolicy):
    ref = TitleRef(kind=kind, tmdb_id=tmdb_id)
    age.require(ref)
    try:
        return service.detail(ref)
    except ProviderError as error:
        raise provider_http_error(error) from None


@router.get("/titles/tv/{tmdb_id}/seasons/{season}", response_model=list[EpisodeSummary])
def season_episodes(tmdb_id: TMDBID, season: Season, service: Service, age: AgePolicy):
    ref = TitleRef(kind="tv", tmdb_id=tmdb_id)
    age.require(ref)
    try:
        return service.episodes(ref, season)
    except ProviderError as error:
        raise provider_http_error(error) from None
