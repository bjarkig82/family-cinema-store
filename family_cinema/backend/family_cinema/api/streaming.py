"""Household service selection and explicit, server-resolved TV launches."""
import asyncio
import json
from hashlib import sha256
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .availability import AvailabilityRequest
from .catalogue import AgePolicy, recheck_age_limit
from .connections import Admin
from .playback import ReceiverId
from .state_transfer import read_input
from ..availability import AvailabilityService
from ..ha import HACommandUncertain, HAError
from ..identity import account
from ..models import TitleKind
from ..settings import SETTINGS_LOCK, ProviderKey, ServiceSelection, StreamingPreferences, load_public_settings, save_streaming_preferences
from ..streaming import canonical_netflix_title_url, choices, resolve_target, supported_services

router = APIRouter(prefix="/api")


class SelectedOffer(AvailabilityRequest):
    model_config = ConfigDict(strict=True, extra="forbid")
    region: str = Field(pattern=r"^[A-Z]{2}$")
    provider_id: int = Field(gt=0, le=2**31 - 1)


class NetflixLink(SelectedOffer):
    url: str | None = Field(max_length=2048)


class SavedLinkKey(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: TitleKind
    id: int = Field(gt=0, le=2**31-1)
    region: str = Field(pattern=r"^[A-Z]{2}$")


class Launch(SelectedOffer):
    launch_kind: Literal["title", "app"]
    title_version: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    receiver_id: ReceiverId
    registry_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field")
        result[key] = value
    return result


def can_use_receiver(request, admin):
    return admin or (request.app.state.settings.ingress_only and bool(account(request)))


async def read_action_body(request):
    if request.headers.get("x-family-cinema-streaming") != "1":
        raise HTTPException(403, "Use Family Cinema for this streaming action")
    if request.query_params or request.headers.get("content-encoding", "identity") != "identity":
        raise HTTPException(400, "Unsupported streaming request")
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "This action requires JSON")
    raw = await read_input(request, 4096)
    try:
        decoded = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if isinstance(decoded, dict):
            return decoded
    except (ValueError, RecursionError):
        pass
    raise HTTPException(422, "Invalid streaming request")


async def action_body(request: Request, admin: Admin):
    if not admin:
        raise HTTPException(403, "Use Family Cinema administrator settings for this action")
    return await read_action_body(request)


async def launch_body(request: Request, admin: Admin):
    if not can_use_receiver(request, admin):
        raise HTTPException(403, "Home Assistant sign-in required")
    return await read_action_body(request)


Body = Annotated[dict, Depends(action_body)]
LaunchBody = Annotated[dict, Depends(launch_body)]


def _parse(model, body):
    try:
        return model.model_validate(body)
    except ValueError:
        raise HTTPException(422, "Invalid streaming selection") from None


def _settings(public, admin):
    links = []
    if admin:
        for key, number in sorted(public.streaming.netflix_titles.items()):
            region, kind, tmdb_id = key.split(":")
            links.append({"region": region, "kind": kind, "id": int(tmdb_id),
                          "url": f"https://www.netflix.com/title/{number}"})
    return {"services": supported_services(), "enabled_services": public.streaming.enabled_services,
            "can_manage": admin, "saved_links": links}


@router.get("/settings/streaming")
def settings(request: Request, admin: Admin):
    with request.app.state.session_factory() as session:
        return _settings(load_public_settings(session), admin)


@router.put("/settings/streaming")
def update_settings(request: Request, body: Body):
    selection = _parse(ServiceSelection, body)
    with SETTINGS_LOCK, request.app.state.session_factory() as session:
        public = load_public_settings(session)
        preferences = StreamingPreferences(enabled_services=selection.enabled_services,
                                           netflix_titles=public.streaming.netflix_titles)
        save_streaming_preferences(session, public, preferences)
        return _settings(public, True)


def _key(query, region):
    return f"{region}:{query.kind}:{query.id}"


def _offers(request, query, public):
    if query.region is not None and query.region != public.region:
        raise HTTPException(409, "The household region changed. Check availability again.")
    region = public.region
    state = request.app.state
    ref = query.ref()
    with state.session_factory() as session:
        if not session.scalar(select(ProviderKey.provider).where(ProviderKey.provider == "tmdb")):
            return []
    reader = AvailabilityService(state.session_factory, [], cache_hours=public.availability_cache_hours,
                                 coordinator=state.availability_coordinator, clock=state.availability_clock)
    try:
        record = reader.cached_record("tmdb", ref, region)
        offered = choices(record, ref, region, now=state.availability_clock()) if record else []
    except (ValueError, TypeError, OverflowError):
        raise HTTPException(409, "The saved availability cannot be verified. Check availability again.") from None
    items = []
    for choice in offered:
        configured = choice.service in public.streaming.enabled_services
        number = public.streaming.netflix_titles.get(_key(query, region)) if choice.accepts_title_link else None
        url = f"https://www.netflix.com/title/{number}" if number else None
        target = resolve_target(choice, url)
        mode = None
        if target:
            mode = "title" if url and choice.accepts_title_link else "app"
        version = sha256(url.encode("ascii")).hexdigest() if mode == "title" else None
        items.append((choice, target, {**choice.model_dump(), "configured": configured,
                                      "title_url": url, "title_version": version, "launch_kind": mode}))
    return items


def _selected(request, query, public):
    for choice, target, data in _offers(request, query, public):
        if choice.provider_id == query.provider_id:
            return choice, target, data
    raise HTTPException(409, "This service needs a current regional offer for the selected title.")


@router.get("/streaming/options")
def options(request: Request, query: Annotated[AvailabilityRequest, Query()], admin: Admin, age: AgePolicy):
    age.require(query.ref())
    with request.app.state.session_factory() as session:
        public = load_public_settings(session)
    items = _offers(request, query, public)
    return {"region": public.region, "choices": [data for _, _, data in items], "can_manage": admin,
            "can_use_receiver": can_use_receiver(request, admin)}


@router.put("/streaming/netflix-link", status_code=204)
def netflix_link(request: Request, body: Body):
    query = _parse(NetflixLink, body)
    if query.season is not None:
        raise HTTPException(422, "Choose an exact movie or series for a Netflix title link")
    try:
        number = canonical_netflix_title_url(query.url).rsplit("/", 1)[1] if query.url is not None else None
    except ValueError:
        raise HTTPException(422, "Choose a supported public Netflix title page") from None
    with SETTINGS_LOCK, request.app.state.session_factory() as session:
        public = load_public_settings(session)
        if number is not None:
            choice, _, _ = _selected(request, query, public)
            if not choice.accepts_title_link or choice.service != "netflix":
                raise HTTPException(409, "This offer does not support a Netflix title link")
        key = _key(query, query.region)
        titles = dict(public.streaming.netflix_titles)
        if number is None:
            titles.pop(key, None)
        else:
            titles[key] = number
        try:
            updated = StreamingPreferences(enabled_services=public.streaming.enabled_services, netflix_titles=titles)
        except ValueError:
            raise HTTPException(422, "The household title link limit has been reached") from None
        save_streaming_preferences(session, public, updated)
    return Response(status_code=204)


@router.delete("/streaming/netflix-link", status_code=204)
def remove_link(request: Request, body: Body):
    query = _parse(SavedLinkKey, body)
    with SETTINGS_LOCK, request.app.state.session_factory() as session:
        public = load_public_settings(session)
        if public.streaming.netflix_titles.pop(_key(query, query.region), None) is not None:
            save_streaming_preferences(session, public, public.streaming)
    return Response(status_code=204)


@router.get("/streaming/receivers")
async def receivers(request: Request, admin: Admin):
    if not can_use_receiver(request, admin):
        raise HTTPException(403, "Home Assistant sign-in required")
    try:
        return await request.app.state.playback_service.ha.list_streaming_receivers()
    except HAError:
        raise HTTPException(503, "Home Assistant receiver discovery is unavailable") from None


@router.post("/streaming/launch")
async def launch(request: Request, body: LaunchBody, age: AgePolicy):
    query = _parse(Launch, body)
    await asyncio.to_thread(age.require, query.ref())

    def current_target():
        with request.app.state.session_factory() as session:
            public = load_public_settings(session)
        _, target, data = _selected(request, query, public)
        if target is None or data["launch_kind"] != query.launch_kind or data["title_version"] != query.title_version:
            raise HTTPException(409, "The requested launch option is unavailable. Choose again.")
        return target

    target = await asyncio.to_thread(current_target)

    def revalidate():
        recheck_age_limit(request, age)
        if current_target() != target:
            raise HTTPException(409, "The title or app selection changed. Choose again.")

    try:
        await request.app.state.playback_service.ha.launch_streaming(
            query.receiver_id, query.registry_id, target, before_send=revalidate)
    except HACommandUncertain:
        raise HTTPException(502, "Home Assistant could not confirm the request. Check the TV before retrying.") from None
    except HAError:
        raise HTTPException(409, "This receiver is unavailable or cannot launch this selection.") from None
    return {"status": "requested", "launch_kind": query.launch_kind}
