"""Resolve the opened title's exact Flixtor watch page with the saved account."""
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Path, Request
from sqlalchemy.exc import SQLAlchemyError

from ..catalogue import CatalogueService, ProviderError
from ..flixtor_account import FlixtorAccount, FlixtorCredentialError
from ..models import TitleKind, TitleRef
from ..providers.budget import ProviderBudget
from ..providers.flixtor import FlixtorLookup, load_credentials
from ..providers.tmdb import TMDBProvider
from ..settings import get_provider_key

router = APIRouter(prefix="/api/flixtor")
TMDBID = Annotated[int, Path(gt=0, le=2**31 - 1)]


def _imdb_id(request: Request, session, ref: TitleRef) -> str | None:
    token = get_provider_key(session, "tmdb")
    provider = (TMDBProvider(token, transport=request.app.state.tmdb_transport,
                             budget=ProviderBudget()) if token else None)
    service = CatalogueService(session, provider)
    cached = service.get_cached_detail(ref)
    if cached is not None and cached.external_ids.imdb_id:
        return cached.external_ids.imdb_id
    if provider is None:
        return None
    try:
        return service.detail(ref).external_ids.imdb_id
    except ProviderError:
        return None


@router.get("/title/{kind}/{tmdb_id}", response_model=FlixtorLookup)
def title_link(kind: TitleKind, tmdb_id: TMDBID, request: Request):
    ref = TitleRef(kind=kind, tmdb_id=tmdb_id)
    try:
        with request.app.state.session_factory() as session:
            credentials = load_credentials(session, request.app.state.settings)
            if credentials is None:
                return FlixtorLookup(status="not_configured")

            def record_signed_in():
                try:
                    account = session.get(FlixtorAccount, 1)
                    if account is not None:
                        account.last_successful_connection_at = datetime.now(UTC).replace(tzinfo=None)
                        session.commit()
                except SQLAlchemyError:
                    session.rollback()

            return request.app.state.flixtor.lookup(ref, _imdb_id(request, session, ref), credentials,
                                                    record_signed_in)
    except (FlixtorCredentialError, SQLAlchemyError):
        # This optional shortcut must never prevent the manual browser handoff.
        return FlixtorLookup(status="unavailable")
