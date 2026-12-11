"""The fixed household profile is the only identity exposed through admin Ingress."""
from fastapi import APIRouter, Response

from .catalogue import Service, TMDBID, provider_http_error
from ..catalogue import ProviderError
from ..models import TitleKind, TitleRef, TitleSummary
from ..watchlist import WatchlistService

router = APIRouter(prefix="/api/watchlist")
HOUSEHOLD = "household"



@router.put("/{kind}/{tmdb_id}", status_code=204)
def save_title(kind: TitleKind, tmdb_id: TMDBID, catalogue: Service):
    try:
        WatchlistService(catalogue.session, catalogue).set_saved(HOUSEHOLD, TitleRef(kind=kind, tmdb_id=tmdb_id), True)
    except ProviderError as error:
        raise provider_http_error(error) from None
    return Response(status_code=204)


@router.delete("/{kind}/{tmdb_id}", status_code=204)
def remove_title(kind: TitleKind, tmdb_id: TMDBID, catalogue: Service):
    WatchlistService(catalogue.session, catalogue).set_saved(HOUSEHOLD, TitleRef(kind=kind, tmdb_id=tmdb_id), False)
    return Response(status_code=204)


@router.get("", response_model=list[TitleSummary])
def saved_titles(catalogue: Service):
    """List saved titles for the household."""
    try:
        return WatchlistService(catalogue.session, catalogue).list_saved(HOUSEHOLD)
    except ProviderError as error:
        raise provider_http_error(error) from None
