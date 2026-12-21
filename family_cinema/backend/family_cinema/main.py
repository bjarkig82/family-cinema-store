"""Application factory. Production requests must come from the Supervisor."""
import asyncio
import json
from functools import partial
import os
import logging
import socket
import stat
from time import monotonic
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from typing import Awaitable, Callable

import httpx
from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError

from .api.age_limits import router as age_limits_router
from .api.availability import router as availability_router
from .api.connections import router as connections_router
from .api.discover_availability import create_service as create_discover_availability, library_interval, router as discover_router
from .api.flixtor import router as flixtor_router
from .api.flixtor_settings import router as flixtor_settings_router
from .api.jellyfin import JellyfinFlow, router as jellyfin_router
from .api.jellyfin_cast import router as jellyfin_cast_router
from .api.plex import PlexAuthorization, router as plex_router
from .api.plex_cast import router as plex_cast_router
from .api.next_episode import AutoPlay, router as next_episode_router
from .api.provider_checks import router as provider_checks_router
from .api.imdb_cache import router as imdb_cache_router
from .api.state_transfer import router as state_transfer_router
from .api.streaming import router as streaming_router
from .availability import AvailabilityCoordinator, utc_now
from .api.catalogue import router as catalogue_router
from .api.ratings import router as ratings_router
from .api.watchlist import router as watchlist_router
from .api.library import router as library_router
from .storage import StorageError, STORAGE_LOCK
from .library import LibraryService, storage_from_settings
from .acquisition import JobService
from .providers.acquisition import AcquisitionSource
from .providers.mock import MockProvider
from .providers.mock_acquisition import SyntheticAcquisitionSource
from .api.jobs import router as jobs_router
from .api.playback import router as playback_router
from .ha import HAAdapter, HAError
from .identity import Account, SUPERVISOR_PEER, SupervisorVersion, account, ingress_account, require_admin
from .models import HouseholdProfile
from .playback import PlaybackService
from .availability_store import AvailabilityStore
from .jellyfin_library import JellyfinLibrary
from .plex_library import PlexLibrary
from .plex_relay import CAST_PORT, PlexRelay
from .relay_discovery import RelayProbe, detect_relay_origin
from .progress import HOUSEHOLD
from .retention import RetentionService
from .api.progress import router as progress_router
from .ratings import RatingAdapter
from .providers.commonsense import CommonSenseSync, PROVIDER as COMMON_SENSE, public_sync_state
from .providers.flixtor import FlixtorService
from .providers.jellyfin import JellyfinClient
from .providers.plex import PlexClient
from .providers.screenwise import ScreenwiseClient
from .providers.tmdb import TMDBOptionsCache
from .providers.imdb_snapshot import IMDbSnapshot
from .imdb_cache import IMDbCacheService
from .db import create_database, make_session_factory, migrate
from .settings import (
    PROVIDERS, ProviderKeyInput, Settings, SettingsPatch,
    get_public_settings, patch_public_settings, store_provider_key,
)


def create_app(settings: Settings, *, tmdb_transport: httpx.BaseTransport | None = None,
               rating_adapters: list[RatingAdapter] | None = None,
               availability_clock=utc_now,
               acquisition_sources: list[AcquisitionSource] | None = None,
               ha_adapter: HAAdapter | None = None, monitor_playback: bool = False,
               omdb_transport: httpx.BaseTransport | None = None,
               imdb_transport: httpx.BaseTransport | None = None,
               screenwise_transport: httpx.BaseTransport | None = None,
               common_sense_transport: httpx.AsyncBaseTransport | None = None,
               flixtor_transport: httpx.BaseTransport | None = None,
               plex_transport: httpx.BaseTransport | None = None,
               plex_relay_port: int | None = None,
               jellyfin_transport: httpx.BaseTransport | None = None,
               jellyfin_resolve: Callable | None = None,
               relay_detect: Callable[[HAAdapter], Awaitable[RelayProbe]] | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.flixtor = FlixtorService(settings.flixtor_url, transport=flixtor_transport)
        app.state.plex = PlexClient(plex_transport)
        app.state.plex_authorization = PlexAuthorization()
        app.state.jellyfin = JellyfinClient(jellyfin_transport, jellyfin_resolve or socket.getaddrinfo)
        app.state.jellyfin_flow = JellyfinFlow()
        relay_transport = next((transport for transport in (plex_transport, jellyfin_transport)
                                if isinstance(transport, httpx.AsyncBaseTransport)), None)
        app.state.plex_relay = PlexRelay(settings.plex_cast_url, relay_transport)
        app.state.plex_relay.jellyfin_resolve = jellyfin_resolve or socket.getaddrinfo
        # Requests asking Jellyfin to stop a conversion, kept until they finish.
        app.state.jellyfin_stops = set()
        engine = create_database(settings.data_dir)
        try:
            migrate(engine)
            # Only remove the obsolete, regenerable app-owned dataset, never household data.
            legacy = settings.data_dir / "imdb-ratings.sqlite3"
            try:
                if stat.S_ISREG(legacy.lstat().st_mode):
                    legacy.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                logging.getLogger(__name__).warning("Could not remove obsolete IMDb dataset")
            app.state.session_factory = make_session_factory(engine)
            app.state.imdb_cache = IMDbCacheService(settings.data_dir, IMDbSnapshot(settings.data_dir, transport=imdb_transport))
            app.state.common_sense = CommonSenseSync(app.state.session_factory, common_sense_transport)

            def library_factory(session):
                return LibraryService(session, storage_from_settings(session, settings),
                    current_storage=lambda: storage_from_settings(session, settings),
                    is_active=app.state.library_is_active)

            app.state.playback_service = PlaybackService(app.state.session_factory, library_factory,
                ha_adapter or HAAdapter(settings.supervisor_token, core_tls_hostname=settings.core_tls_hostname))
            app.state.library_is_active = app.state.playback_service.is_active
            app.state.autoplay = AutoPlay(app.state)
            app.state.playback_service.on_episode_finished = app.state.autoplay.finished
            app.state.playback_service.recover()
            ha = app.state.playback_service.ha
            app.state.plex_relay.detect = partial(
                relay_detect or partial(detect_relay_origin, token=settings.supervisor_token), ha)
            await app.state.plex_relay.start(plex_relay_port)
            demo_provider = MockProvider(app.state.session_factory, availability_clock)
            app.state.connected_providers = {demo_provider.provider: demo_provider}
            app.state.job_service = JobService(app.state.session_factory, library_factory,
                [SyntheticAcquisitionSource(demo_provider), *(acquisition_sources or [])])
            app.state.job_service.reconcile()
            app.state.retention_service = RetentionService(app.state.session_factory, library_factory)
            app.state.plex_library = PlexLibrary(app.state.session_factory, app.state.plex, settings.data_dir)
            app.state.jellyfin_library = JellyfinLibrary(
                app.state.session_factory, app.state.jellyfin, settings.data_dir)
            app.state.availability_store = AvailabilityStore(app.state.session_factory)
            app.state.discover_availability = create_discover_availability(app.state)
            try:
                await app.state.discover_availability.load()
            except SQLAlchemyError:
                logging.getLogger(__name__).warning("Discover availability could not load saved results")
            availability_worker = asyncio.create_task(app.state.discover_availability.worker())
            library_worker = asyncio.create_task(
                app.state.plex_library.worker(partial(library_interval, app.state)))
            jellyfin_library_worker = asyncio.create_task(
                app.state.jellyfin_library.worker(partial(library_interval, app.state)))
            retention_worker = asyncio.create_task(app.state.retention_service.worker())
            worker = asyncio.create_task(app.state.job_service.run_worker())
            monitor = (asyncio.create_task(app.state.playback_service.monitor())
                       if monitor_playback and (settings.supervisor_token or ha_adapter) else None)
            sync = asyncio.create_task(app.state.playback_service.sync_worker()) if monitor is not None else None
            common_sense_worker = asyncio.create_task(app.state.common_sense.worker())
            plex_worker = (asyncio.create_task(app.state.plex_relay.monitor(app.state.playback_service))
                           if app.state.plex_relay.enabled else None)
            relay_worker = asyncio.create_task(app.state.plex_relay.discover())
            app.state.imdb_cache.start()
            try:
                yield
            finally:
                availability_worker.cancel()
                await asyncio.gather(availability_worker, return_exceptions=True)
                await app.state.autoplay.close()
                library_worker.cancel()
                await asyncio.gather(library_worker, return_exceptions=True)
                jellyfin_library_worker.cancel()
                await asyncio.gather(jellyfin_library_worker, return_exceptions=True)
                relay_worker.cancel()
                await asyncio.gather(relay_worker, return_exceptions=True)
                await app.state.discover_availability.close()
                await asyncio.to_thread(app.state.imdb_cache.close)
                if plex_worker is not None:
                    plex_worker.cancel()
                    try:
                        await plex_worker
                    except asyncio.CancelledError:
                        pass
                common_sense_worker.cancel()
                try:
                    await common_sense_worker
                except asyncio.CancelledError:
                    pass
                if sync is not None:
                    sync.cancel()
                    try:
                        await sync
                    except asyncio.CancelledError:
                        pass
                if monitor is not None:
                    monitor.cancel()
                    try:
                        await monitor
                    except asyncio.CancelledError:
                        pass
                retention_worker.cancel()
                try:
                    await retention_worker
                except asyncio.CancelledError:
                    pass
                worker.cancel()
                try:
                    await worker
                except asyncio.CancelledError:
                    pass
        finally:
            await app.state.plex_relay.close()
            await asyncio.gather(*app.state.jellyfin_stops, return_exceptions=True)
            app.state.flixtor.close()
            app.state.plex.close()
            app.state.jellyfin.close()
            engine.dispose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.omdb_transport = omdb_transport
    app.state.tmdb_transport = tmdb_transport
    app.state.tmdb_options_cache = TMDBOptionsCache()
    app.state.rating_adapters = rating_adapters
    app.state.screenwise = ScreenwiseClient(screenwise_transport)
    app.state.availability_clock = availability_clock
    app.state.availability_coordinator = AvailabilityCoordinator()
    app.state.supervisor_version = SupervisorVersion(settings.supervisor_token)
    app.state.history_cursors = Fernet(Fernet.generate_key())

    @app.middleware("http")
    async def supervisor_only(request: Request, call_next):
        # Uvicorn must be launched with --no-proxy-headers: trust the TCP peer,
        # never a caller-supplied forwarding header.
        path = request.scope["path"]
        root_path = request.scope.get("root_path", "")
        if root_path and path.startswith(root_path + "/"):
            path = path[len(root_path):]
        is_api = path.startswith("/api/")
        if settings.ingress_only:
            if not request.client or request.client.host != SUPERVISOR_PEER:
                return JSONResponse({"detail": "Supervisor ingress required"}, status_code=403)
            if is_api and path != "/api/health":
                if not await app.state.supervisor_version.verify():
                    return JSONResponse({"detail": "Family Cinema requires verified Home Assistant Supervisor 2026.11.0 or newer."},
                                        status_code=503, headers={"Cache-Control": "no-store"})
                request.state.account = ingress_account(request)
                if request.state.account is None:
                    return JSONResponse({"detail": "Sign in to Home Assistant to open your Family Cinema profile."},
                                        status_code=401, headers={"Cache-Control": "no-store"})
        else:
            request.state.account = Account(HOUSEHOLD, True)
        started = monotonic()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
        finally:
            elapsed = monotonic() - started
            if elapsed >= 1.0:
                route = request.scope.get("route")
                template = getattr(route, "path", "")
                if template.startswith("/api/"):
                    method = request.method if request.method in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"} else "OTHER"
                    logging.getLogger(__name__).warning(
                        "Slow API request method=%s route=%s status=%d elapsed_ms=%d",
                        method, template, status, round(elapsed * 1000),
                    )
        if is_api:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError):
        # Validation errors can contain the original input, including a secret.
        return JSONResponse({"detail": "Invalid request"}, status_code=422)

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/profile")
    def current_profile(request: Request):
        user = account(request)
        public = {"id": user.id, "is_admin": user.is_admin}
        if not settings.ingress_only:
            public["can_manage_age_limits"] = False
        with app.state.session_factory() as session:
            profile = session.get(HouseholdProfile, user.id)
            if profile and profile.age_limit is not None:
                public["age_limit"] = profile.age_limit
        return public

    def public_settings(session):
        public = get_public_settings(session, settings)
        public["common_sense_media"] = public_sync_state(session, configured=public["provider_keys"][COMMON_SENSE])
        return public

    @app.get("/api/settings")
    def read_settings(request: Request):
        with app.state.session_factory() as session:
            public = public_settings(session)
            if not account(request).is_admin:
                return {key: public[key] for key in (
                    "theme", "region", "preferred_receiver", "provider_keys", "common_sense_media",
                )}
            return public

    def save_settings(patch: SettingsPatch):
        independent = {"region", "theme", "availability_cache_hours", "preferred_receiver",
                       "availability_warming_enabled", "availability_warming_interval_minutes"}
        guard = nullcontext() if patch.model_fields_set <= independent else STORAGE_LOCK
        with app.state.session_factory() as session:
            with guard:
                if patch.storage_selection is not None:
                    manager = storage_from_settings(session, settings, selection=patch.storage_selection)
                    try:
                        # bind validates the selected mount, namespace, and ownership itself.
                        manager.bind(explicit=True)
                    except StorageError:
                        raise HTTPException(409, "Selected media mount unavailable") from None
                patch_public_settings(session, patch)
                return public_settings(session)

    @app.patch("/api/settings", dependencies=[Depends(require_admin)])
    async def update_settings(patch: SettingsPatch):
        if selection := patch.preferred_receiver:
            try:
                receiver = await app.state.playback_service.ha.receiver_state(selection.entity_id)
                if receiver.registry_id != selection.registry_id:
                    raise HAError('Cast receiver identity changed; select again')
            except HAError as error:
                raise HTTPException(409, str(error)) from None
        return await asyncio.to_thread(save_settings, patch)

    def save_key(provider: str, payload: ProviderKeyInput):
        with app.state.session_factory() as session:
            return store_provider_key(session, provider, payload.key)

    @app.put("/api/settings/provider-keys/{provider}", dependencies=[Depends(require_admin)])
    async def put_key(provider: str, payload: ProviderKeyInput):
        if provider not in PROVIDERS:
            raise HTTPException(status_code=404, detail="Unsupported provider")
        configured = (await app.state.common_sense.set_key(payload.key) if provider == COMMON_SENSE
                      else await asyncio.to_thread(save_key, provider, payload))
        return {"configured": configured}

    app.include_router(provider_checks_router)
    app.include_router(age_limits_router)
    app.include_router(catalogue_router)
    app.include_router(discover_router)
    app.include_router(availability_router)
    app.include_router(connections_router)
    app.include_router(flixtor_router)
    app.include_router(flixtor_settings_router)
    app.include_router(plex_router)
    app.include_router(plex_cast_router)
    app.include_router(jellyfin_router)
    app.include_router(jellyfin_cast_router)
    app.include_router(next_episode_router)
    app.include_router(imdb_cache_router)
    app.include_router(state_transfer_router)
    app.include_router(streaming_router)
    app.include_router(ratings_router)
    app.include_router(watchlist_router)
    app.include_router(library_router)
    app.include_router(jobs_router)
    app.include_router(playback_router)
    app.include_router(progress_router)

    static_dir = settings.static_dir
    if static_dir is not None:
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="frontend")
    return app


def production_app() -> FastAPI:
    os.umask(0o077)
    try:
        options = json.loads(Path("/data/options.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        options = {}
    return create_app(Settings(
        supervisor_token=os.environ.get("SUPERVISOR_TOKEN"),
        core_tls_hostname=options.get("core_tls_hostname"),
        plex_cast_url=options.get("plex_cast_url"),
        flixtor_email=os.environ.get("FLIXTOR_EMAIL"),
        flixtor_password=os.environ.get("FLIXTOR_PASSWORD"),
        flixtor_url=os.environ.get("FLIXTOR_URL") or "https://flixtor.vip",
        static_dir=Path("/app/static"),
    ), monitor_playback=True, plex_relay_port=CAST_PORT)
