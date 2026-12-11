"""The fixed household profile is the only identity exposed through admin Ingress."""
import asyncio
from fastapi import APIRouter, Response

from .catalogue import Service, TMDBID, provider_http_error
from ..catalogue import ProviderError
from ..ha import HAAdapter, HAError
from ..models import Receiver, TitleKind, TitleRef, TitleSummary
from ..watchlist import WatchlistService

router = APIRouter(prefix="/api/watchlist")
HOUSEHOLD = "household"


# Global Home Assistant adapter instance
ha_adapter: HAAdapter | None = None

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


@router.get("/ha/receivers", response_model=list[Receiver])
async def list_ha_receivers() -> list[Receiver]:
    """List available Home Assistant receivers."""
    global ha_adapter
    from ..main import get_settings
    settings = get_settings()
    
    # Initialize HA adapter if not already done
    if ha_adapter is None or ha_adapter._token != settings.supervisor_token:
        ha_adapter = HAAdapter(settings.supervisor_token)
    
    try:
        receivers = await ha_adapter.list_receivers()
        return receivers
    except HAError:
        # Return empty list rather than failing on missing/unconfigured Home Assistant
        return []
