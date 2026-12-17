"""Watchlist actions for the signed-in profile."""
from fastapi import APIRouter, Response

from .catalogue import AgePolicy, Service, TMDBID, provider_http_error
from ..catalogue import ProviderError
from ..identity import CurrentProfile
from ..models import TitleKind, TitleRef, TitleSummary
from ..watchlist import WatchlistService

router = APIRouter(prefix="/api/watchlist")


@router.put("/{kind}/{tmdb_id}", status_code=204)
def save_title(kind: TitleKind, tmdb_id: TMDBID, catalogue: Service, profile_id: CurrentProfile, age: AgePolicy):
    ref = TitleRef(kind=kind, tmdb_id=tmdb_id)
    age.require(ref)
    try:
        WatchlistService(catalogue.session, catalogue).set_saved(profile_id, ref, True)
    except ProviderError as error:
        raise provider_http_error(error) from None
    return Response(status_code=204)


@router.delete("/{kind}/{tmdb_id}", status_code=204)
def remove_title(kind: TitleKind, tmdb_id: TMDBID, catalogue: Service, profile_id: CurrentProfile):
    WatchlistService(catalogue.session, catalogue).set_saved(profile_id, TitleRef(kind=kind, tmdb_id=tmdb_id), False)
    return Response(status_code=204)


@router.get("", response_model=list[TitleSummary])
def saved_titles(catalogue: Service, profile_id: CurrentProfile, age: AgePolicy):
    try:
        return age.filter(WatchlistService(catalogue.session, catalogue).list_saved(profile_id))
    except ProviderError as error:
        raise provider_http_error(error) from None
