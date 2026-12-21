"""Discover's progressive, account-scoped title availability endpoint."""
import asyncio
from functools import partial
from hashlib import sha256
import logging
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from ..availability import AvailabilityService
from ..discover_availability import (
    LOOKUP_SECONDS, UNVERIFIED, AvailabilityPage, DiscoverAvailability, Observation, Source,
)
from ..flixtor_account import FlixtorAccount
from ..identity import account
from ..jellyfin_account import JellyfinAccount
from ..models import HouseholdProfile, TitleRef
from ..plex_account import PlexAccount
from ..plex_library import REFRESH_SYNC_BUDGET_SECONDS, REFRESH_SYNC_SECONDS, token_revision
from ..providers.budget import ProviderBudget
from ..providers.flixtor import FOUND_TTL, MISSING_TTL, load_credentials
from ..providers.watch_providers import TMDBWatchProviderAdapter
from ..settings import PublicSettings, get_provider_key, load_public_settings
from ..streaming import choices
from .catalogue import AgePolicy, catalogue_for
from .flixtor import _sign_in_recorder

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/discover/availability")
RunID = Annotated[str, Path(pattern=r"^[a-f0-9]{32}$")]
STOREFRONTS = {
    (2, "Apple TV Store"): "apple_tv",
    (10, "Amazon Video"): "prime_video",
}
PAID_TYPES = {"rent", "buy"}


class CheckPage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    titles: list[TitleRef] = Field(min_length=1, max_length=25)
    refresh: bool = False


def provider_sources(state, session, public: PublicSettings) -> tuple[Source, ...]:
    sources = []
    token = get_provider_key(session, "tmdb")
    if token and public.streaming.enabled_services:
        config = (token.get_secret_value(), public.region, public.availability_cache_hours,
                  tuple(sorted(public.streaming.enabled_services)))
        sources.append(Source("tmdb", sha256(repr(config).encode()).hexdigest()))
    plex = session.get(PlexAccount, 1)
    if plex and plex.status == "connected":
        sources.append(Source("plex", token_revision(plex.token_ciphertext)))
    jellyfin = session.get(JellyfinAccount, 1)
    if jellyfin and jellyfin.status == "connected":
        sources.append(Source("jellyfin", token_revision(jellyfin.token_ciphertext)))
    flixtor = session.get(FlixtorAccount, 1)
    if flixtor and flixtor.enabled:
        sources.append(Source("flixtor", sha256(flixtor.password_ciphertext).hexdigest()))
    elif flixtor is None and state.settings.flixtor_email and state.settings.flixtor_password:
        credentials = load_credentials(session, state.settings)
        if credentials:
            sources.append(Source("flixtor", credentials.revision))
    return tuple(sources)


def _regional(state, session, ref: TitleRef, public: PublicSettings,
              budget: ProviderBudget, force: bool) -> Observation:
    adapter = TMDBWatchProviderAdapter(get_provider_key(session, "tmdb"), transport=state.tmdb_transport,
                                       budget=budget, clock=state.availability_clock)
    service = AvailabilityService(
        state.session_factory, [adapter],
        cache_hours=public.availability_cache_hours, coordinator=state.availability_coordinator,
        clock=state.availability_clock,
    )
    region = public.region
    cached = service.cached_record("tmdb", ref, region)
    if force or cached is None or cached.status in ("stale", "error", "not_checked"):
        record, *_ = service.get(ref, region, force_refresh=True, budget=budget)
    else:
        record = cached
    if record.status not in ("available", "unavailable") or record.last_error or record.expires_at is None:
        return UNVERIFIED
    now = state.availability_clock()
    enabled = set(public.streaming.enabled_services)
    types = set()
    for offer in choices(record, ref, region, now=now):
        if offer.service in enabled:
            types.update(offer.offer_types)
        elif (STOREFRONTS.get((offer.provider_id, offer.name)) in enabled
              and all(row.name == offer.name for row in record.offers if row.id == offer.provider_id)):
            # Storefronts count as paid offers without inheriting subscription or launch rights.
            types.update(PAID_TYPES.intersection(offer.offer_types))
    return Observation(
        included=bool(types - PAID_TYPES), paid=bool(types & PAID_TYPES),
        seconds=max(0, (record.expires_at - now).total_seconds()),
    )


def check_source(state, source: Source, ref: TitleRef, refresh: bool, background: bool,
                 deadline: float) -> Observation | None:
    budget = ProviderBudget()
    budget.deadline = deadline
    with state.session_factory() as session:
        public = load_public_settings(session)
        if source not in provider_sources(state, session, public) or (background and not public.availability_warming_enabled):
            return None
        if source.provider == "tmdb":
            return _regional(state, session, ref, public, budget, refresh)
        catalogue = catalogue_for(state, session, budget)
        if source.provider in ("plex", "jellyfin"):
            library = state.plex_library if source.provider == "plex" else state.jellyfin_library
            # Once a refresh sync was cut short, the worker owns the full sync; the other titles
            # on the page answer from the stored copy instead of starting another one.
            if refresh and not background and not library.sync_requested:
                # The sync gets its own budget; the stored lookup below makes no network requests.
                sync_budget = ProviderBudget()
                sync_budget.deadline = monotonic() + REFRESH_SYNC_BUDGET_SECONDS
                if not library.sync(sync_budget, max_age=REFRESH_SYNC_SECONDS):
                    library.request_sync()
                # The sync can outlast this title's lookup budget; restart it for the detail fetch below.
                budget.deadline = max(budget.deadline, monotonic() + LOOKUP_SECONDS)
            # seconds=0 keeps Plex and Jellyfin out of the in-memory cache, so each check reads the latest sync.
            detail = catalogue.get_cached_detail(ref)
            status = library.lookup(ref, detail, source.revision)
            if status != "found" and detail is None and library.has_items_without_tmdb(ref.kind, source.revision):
                # Items from legacy IMDb and TVDB agents match only by the IDs in the TMDB details.
                status = library.lookup(ref, catalogue.detail(ref), source.revision)
            if status == "found":
                return Observation(included=True, seconds=0)
            # A stored lookup is cheap, so an unverified Plex or Jellyfin result is not cached either.
            return Observation(seconds=0) if status == "not_found" else Observation(unverified=True, seconds=0)
        credentials = load_credentials(session, state.settings)
        if credentials is None:
            return None
        detail = catalogue.get_cached_detail(ref) or catalogue.detail(ref)
        imdb_id = detail.external_ids.imdb_id
        if not imdb_id:
            return UNVERIFIED
        match = state.flixtor.lookup(ref, imdb_id, credentials, _sign_in_recorder(session),
                                     deadline=deadline, force_refresh=True)
        if match.status == "found":
            return Observation(included=True, seconds=FOUND_TTL.total_seconds())
        return Observation(seconds=MISSING_TTL.total_seconds()) if match.status == "not_found" else UNVERIFIED


def warm_settings(state) -> tuple[int, tuple[Source, ...]]:
    with state.session_factory() as session:
        settings = load_public_settings(session)
        # Sources are returned even without warming, so saved results are pruned against them.
        sources = tuple(source for source in provider_sources(state, session, settings)
                        if source.provider not in ("tmdb", "plex", "jellyfin"))
        if not settings.availability_warming_enabled:
            return 0, sources
        return 60 * settings.availability_warming_interval_minutes, sources


def library_interval(state) -> int:
    """Seconds between Plex and Jellyfin library syncs; 0 when warming is off."""
    with state.session_factory() as session:
        settings = load_public_settings(session)
        return 60 * settings.availability_warming_interval_minutes if settings.availability_warming_enabled else 0


def create_service(state) -> DiscoverAvailability:
    return DiscoverAvailability(partial(check_source, state), partial(warm_settings, state),
                                store=state.availability_store)


def current_context(state, owner: str) -> tuple[int | None, tuple[Source, ...]]:
    with state.session_factory() as session:
        profile = session.get(HouseholdProfile, owner)
        return (profile.age_limit if profile else None,
                provider_sources(state, session, load_public_settings(session)))


@router.post("", response_model=AvailabilityPage)
async def start_check(request: Request, body: CheckPage, age: AgePolicy):
    state = request.app.state
    owner = account(request).id

    def authorize():
        age_limit, sources = current_context(state, owner)
        if age_limit != age.limit:
            raise HTTPException(409, "This account’s age limit changed. Refresh Discover.")
        titles = [ref for ref in dict.fromkeys(body.titles) if age.allows(ref)]
        if age_limit is not None and current_context(state, owner) != (age_limit, sources):
            raise HTTPException(409, "Availability settings changed. Refresh Discover.")
        for source in sources:
            if source.provider == "flixtor":
                try:
                    state.availability_store.touch(source, titles)
                except SQLAlchemyError:
                    logger.warning("Discover availability could not record recent titles")
        return age_limit, sources, titles

    age_limit, sources, titles = await asyncio.to_thread(authorize)
    return state.discover_availability.start(owner, age_limit, sources, titles, body.refresh)


@router.get("/{run_id}", response_model=AvailabilityPage)
async def read_check(request: Request, run_id: RunID):
    state = request.app.state
    owner = account(request).id
    age_limit, sources = await asyncio.to_thread(current_context, state, owner)
    result = state.discover_availability.read(run_id, owner, age_limit, sources)
    if result is None:
        raise HTTPException(404, "This availability check expired or settings changed. Refresh availability.")
    return result
