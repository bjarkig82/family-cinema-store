"""Read a cached availability observation; refresh only by explicit POST."""
from typing import Annotated

from fastapi import APIRouter, Query, Request
from .catalogue import AgePolicy
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..availability import AvailabilityRecord, AvailabilityService
from ..models import EpisodeRef, TitleKind, TitleRef
from ..providers.budget import ProviderBudget
from ..providers.watch_providers import TMDBWatchProviderAdapter
from ..settings import get_provider_key, get_public_settings

router = APIRouter(prefix="/api")


class AvailabilityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: TitleKind
    id: int = Field(gt=0, le=2**31 - 1)
    season: int | None = Field(default=None, ge=0, le=2**31 - 1)
    episode: int | None = Field(default=None, gt=0, le=2**31 - 1)
    region: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")

    @model_validator(mode="after")
    def validate_episode(self):
        if self.season is not None or self.episode is not None:
            if self.kind != "tv" or self.season is None or self.episode is None:
                raise ValueError("An exact episode requires a TV reference, season and episode")
        return self

    def ref(self):
        title = TitleRef(kind=self.kind, tmdb_id=self.id)
        if self.season is not None:
            return EpisodeRef(series=title, season=self.season, episode=self.episode)
        return title


class AvailabilityRefreshRequest(AvailabilityRequest):
    model_config = ConfigDict(extra="forbid", strict=True)


def availability(request: Request, query: AvailabilityRequest, refresh: bool):
    state = request.app.state
    budget = ProviderBudget()
    with state.session_factory() as session:
        settings = get_public_settings(session, state.settings)
        token = get_provider_key(session, "tmdb")
    service = AvailabilityService(
        state.session_factory,
        [TMDBWatchProviderAdapter(token, transport=state.tmdb_transport, clock=state.availability_clock, budget=budget),
         *state.connected_providers.values()],
        cache_hours=settings["availability_cache_hours"], coordinator=state.availability_coordinator,
        clock=state.availability_clock,
    )
    return service.get(query.ref(), query.region or settings["region"], force_refresh=refresh, budget=budget)


@router.get("/availability", response_model=list[AvailabilityRecord])
def get_availability(request: Request, query: Annotated[AvailabilityRequest, Query()], age: AgePolicy):
    age.require(query.ref())
    return availability(request, query, False)


@router.post("/availability/refresh", response_model=list[AvailabilityRecord])
def refresh_availability(request: Request, query: AvailabilityRefreshRequest, age: AgePolicy):
    age.require(query.ref())
    return availability(request, query, True)
