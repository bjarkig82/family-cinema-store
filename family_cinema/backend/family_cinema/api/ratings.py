"""Rating sources are independent from TMDB metadata and separately configured."""
from fastapi import APIRouter, HTTPException, Request

from .catalogue import AgePolicy, Season, Service, TMDBID
from ..catalogue import ProviderError
from ..models import EpisodeRef, Rating, TitleKind, TitleRef
from ..providers.commonsense import CommonSenseAdapter
from ..providers.omdb import (
    OMDbClassificationAdapter, OMDbIMDbAdapter, OMDbLookup, OMDbMetacriticAdapter, OMDbRottenTomatoesAdapter,
)
from ..providers.screenwise import ScreenwiseGuidance
from ..settings import get_provider_key, load_public_settings
from ..ratings import RatingLookupError, RatingRef, RatingsService

router = APIRouter(prefix="/api")


def ratings_service(request: Request, catalogue: Service) -> RatingsService:
    adapters = request.app.state.rating_adapters
    region = None
    if adapters is None:
        region = load_public_settings(catalogue.session).region
        lookup = OMDbLookup(get_provider_key(catalogue.session, "omdb"), request.app.state.omdb_transport,
                            budget=request.state.provider_budget)
        adapters = [
            OMDbIMDbAdapter(lookup), OMDbRottenTomatoesAdapter(lookup),
            OMDbMetacriticAdapter(lookup), OMDbClassificationAdapter(lookup), CommonSenseAdapter(catalogue=catalogue),
        ]
    return RatingsService(catalogue.session, catalogue, adapters, classification_region=region,
                          imdb_cache=request.app.state.imdb_cache, budget=request.state.provider_budget)


@router.get("/titles/{kind}/{tmdb_id}/ratings", response_model=list[Rating])
def title_ratings(kind: TitleKind, tmdb_id: TMDBID, request: Request, catalogue: Service, age: AgePolicy):
    ref = TitleRef(kind=kind, tmdb_id=tmdb_id)
    age.require(ref)
    return ratings_service(request, catalogue).get(ref)


@router.get("/titles/{kind}/{tmdb_id}/screenwise", response_model=ScreenwiseGuidance | None)
def title_screenwise(kind: TitleKind, tmdb_id: TMDBID, request: Request, catalogue: Service, age: AgePolicy):
    ref = TitleRef(kind=kind, tmdb_id=tmdb_id)
    age.require(ref)
    try:
        detail = catalogue.get_cached_detail(ref) or catalogue.detail(ref)
    except ProviderError:
        return None
    return request.app.state.screenwise.guidance(catalogue.session, detail, request.state.provider_budget)


@router.post("/titles/{kind}/{tmdb_id}/ratings/refresh", response_model=list[Rating])
def refresh_title_ratings(kind: TitleKind, tmdb_id: TMDBID, request: Request, catalogue: Service, age: AgePolicy):
    ref = TitleRef(kind=kind, tmdb_id=tmdb_id)
    age.require(ref)
    return refresh(ratings_service(request, catalogue), ref)


def refresh(service: RatingsService, ref: RatingRef) -> list[Rating]:
    try:
        return service.get(ref, force_refresh=True)
    except RatingLookupError as error:
        statuses = {"not_configured": 409, "missing_id": 422, "no_match": 404, "rate_limited": 429}
        raise HTTPException(status_code=statuses.get(error.code, 502), detail=str(error)) from None


episode_path = "/titles/tv/{tmdb_id}/seasons/{season}/episodes/{episode}/ratings"


@router.get(episode_path, response_model=list[Rating])
def episode_ratings(tmdb_id: TMDBID, season: Season, episode: TMDBID, request: Request, catalogue: Service, age: AgePolicy):
    ref = EpisodeRef(series=TitleRef(kind="tv", tmdb_id=tmdb_id), season=season, episode=episode)
    age.require(ref)
    return ratings_service(request, catalogue).get(ref)


@router.post(episode_path + "/refresh", response_model=list[Rating])
def refresh_episode_ratings(tmdb_id: TMDBID, season: Season, episode: TMDBID, request: Request, catalogue: Service,
                            age: AgePolicy):
    ref = EpisodeRef(series=TitleRef(kind="tv", tmdb_id=tmdb_id), season=season, episode=episode)
    age.require(ref)
    return refresh(ratings_service(request, catalogue), ref)
