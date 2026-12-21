"""Local-only nested Ingress simulation serving the real built app and API."""
from contextlib import asynccontextmanager
import gzip
from itertools import count
import json
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import sys
from types import SimpleNamespace
from typing import Literal
from unittest.mock import patch

import httpx
from pydantic import SecretStr
import uvicorn
from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from e2e_fixture import CatalogueFixture, EventReceiver, LocalFileReceiver
from ingress_identity import identity_headers, SUPERVISOR_PEER, VIEWER_ID
from family_cinema.api.connections import can_manage
from family_cinema.api.flixtor_settings import can_manage_flixtor
from family_cinema.flixtor_account import FlixtorUpdate, save_flixtor_settings
from family_cinema.main import create_app
from family_cinema.settings import Settings, store_provider_key
from test_catalogue import fixture
from test_ha import FEATURES, state
from jellyfin_app import store_titles as store_jellyfin_titles
from jellyfin_fixture import JellyfinFixture
from test_flixtor_lookup import EMAIL, PASSWORD
from test_flixtor_playback import MEDIA_URL, PlaybackFeed
from test_flixtor_episode_playback import EpisodeFeed
from test_next_episode import tmdb as series_catalogue
from test_plex import store_titles as store_plex_titles
from test_plex_cast import PlexMediaFixture
from test_ratings import omdb_fixture

def no_screenwise():
    return httpx.MockTransport(lambda _: httpx.Response(503))


def simulated_ingress(instance, headers):
    identity = [(key.lower().encode(), value.encode()) for key, value in headers.items()]

    async def forward(scope, receive, send):
        incoming = [(key, value) for key, value in scope["headers"] if not key.startswith(b"x-remote-user-")]
        await instance({**scope, "client": SUPERVISOR_PEER, "headers": incoming + identity}, receive, send)

    return forward


class StreamingCatalogue(CatalogueFixture):
    def respond(self, request):
        if request.url.path != "/3/movie/41/watch/providers":
            return super().respond(request)
        assert request.url.host == "api.themoviedb.org"
        assert request.headers["authorization"] == f"Bearer {self.expected_key}"
        return httpx.Response(200, json={"id": 41, "results": {"IS": {
            "link": "https://www.themoviedb.org/movie/41/watch?locale=IS",
            "flatrate": [{"provider_id": 8, "provider_name": "Netflix"},
                         {"provider_id": 337, "provider_name": "Disney Plus"}],
        }}})


class DiscoverAvailabilityCatalogue(StreamingCatalogue):
    def respond(self, request):
        if request.url.path == "/3/movie/42/watch/providers":
            return httpx.Response(200, json={"id": 42, "results": {"IS": {
                "rent": [{"provider_id": 2, "provider_name": "Apple TV Store"}],
            }}})
        response = super().respond(request)
        if request.url.path in ("/3/discover/movie", "/3/search/movie") and request.url.params["page"] == "2":
            data = response.json()
            return httpx.Response(200, json={**data, "results": data["results"][1:]})
        return response


class FlixtorReceiver(EventReceiver):
    def __init__(self, start_at: float = 0):
        super().__init__()
        self.states[0] = state(status="paused", content="previous-media", app_name="Spotify")
        self.start_at = start_at

    def http(self, request):
        response = super().http(request)
        prefix = "/core/api/services/media_player/"
        if request.method != "POST" or not request.url.path.startswith(prefix):
            return response
        command = request.url.path.removeprefix(prefix)
        payload = json.loads(request.content)
        old = self.states[0]
        attrs = old["attributes"]
        if command == "play_media":
            position = 2100 if attrs["media_content_id"] == "previous-media" else self.start_at
            self.publish(state(status="playing", content=payload["media_content_id"],
                               app_name="Default Media Receiver", media_position=position, media_duration=9300,
                               volume_level=0.4, is_volume_muted=False,
                               supported_features=512 | 1 | 2 | 4 | 8 | 4096 | 16384))
        elif command == "media_stop" and attrs["media_content_id"] != "previous-media":
            self.publish(state())
        elif command in ("media_pause", "media_play", "media_seek", "volume_set", "volume_mute"):
            next_attrs = {**attrs}
            content = next_attrs.pop("media_content_id")
            next_attrs.pop("media_position_updated_at", None)
            status = {"media_pause": "paused", "media_play": "playing"}.get(command, old["state"])
            if command == "media_seek":
                next_attrs["media_position"] = payload["seek_position"]
            elif command == "volume_set":
                next_attrs["volume_level"] = payload["volume_level"]
            elif command == "volume_mute":
                next_attrs["is_volume_muted"] = payload["is_volume_muted"]
            self.publish(state(status=status, content=content, **next_attrs))
        return response


def synthetic_imdb(request):
    assert request.method == "GET" and str(request.url) == "https://datasets.imdbws.com/title.ratings.tsv.gz"
    rows = (f"tt{i:07d}\t7.4\t123\n" for i in range(1, 100_001))
    payload = gzip.compress(("tconst\taverageRating\tnumVotes\n" + "".join(rows)).encode())
    return httpx.Response(200, stream=httpx.ByteStream(payload))


def screenwise_fixture(request):
    title = {"title": "Shared Name", "releaseYear": int(fixture("movie_detail")["release_date"][:4]), "type": "movie", "slug": "shared-name-movie"}
    if request.url.path.endswith("/search"):
        payload = {"results": [{"matchType": "external_id", "media": title}]}
    else:
        assert request.url.path.endswith("/shared-name-movie")
        payload = {**title, "ageRange": {"low": 6, "high": 11}, "wise": {"overall": 85}}
    return httpx.Response(200, json=payload, headers={"Cache-Control": "private, max-age=60"})


def common_sense_fixture(request):
    assert request.headers["x-api-key"] == "fixture-partner"
    reviews = [{
        "id": "8310c211-1196-43bc-9081-a8e9954443ca", "updated": 1765400000,
        "url": "https://www.commonsensemedia.org/movie-reviews/shared-name", "title": "Shared Name",
        "mediaType": "movie", "ageRating": 8,
        "product": {"references": [{"type": "IMDb", "value": "tt0000041"}]},
        "stats": {"ageRating": {"avg": {"adult": 9, "child": 7}}, "reviewCount": {"count": {"adult": 3, "child": 1}}},
    }]
    return httpx.Response(200, json={"data": reviews if request.url.params["mediaType"] == "movie" else [],
                                    "pagination": {"nextPage": None}})


with TemporaryDirectory(prefix="family-cinema-e2e-") as temporary:
    root = Path(temporary)
    embedded = create_app(Settings(
        data_dir=root / "data",
        media_root=root / "media",
        ingress_only=False,
        static_dir=Path(__file__).resolve().parents[2] / "frontend" / "dist",
    ), tmdb_transport=httpx.MockTransport(lambda _: httpx.Response(401)), screenwise_transport=no_screenwise())

    catalogue = create_app(Settings(
        data_dir=root / "catalogue-data",
        media_root=root / "catalogue-media" / "family_cinema",
        ingress_only=False,
        static_dir=embedded.state.settings.static_dir,
    ), tmdb_transport=CatalogueFixture().transport(), ha_adapter=EventReceiver().adapter(),
       screenwise_transport=no_screenwise())

    rating_attempts = count(1)

    def changing_ratings(request):
        attempt = next(rating_attempts)
        if attempt == 2:
            return httpx.Response(503)
        data = omdb_fixture(request).json()
        data.update(Title="Shared Name", Metascore="79")
        if attempt == 1:
            data["Ratings"] = []
        else:
            data["imdbRating"] = "8.5"
        return httpx.Response(200, json=data)

    rating_catalogue = CatalogueFixture()

    def rating_titles(request):
        response = rating_catalogue.respond(request)
        if request.url.path == "/3/discover/movie":
            data = response.json()
            data.update(results=data["results"][:1], total_results=1, total_pages=1)
            return httpx.Response(200, json=data)
        return response

    ratings = create_app(Settings(
        data_dir=root / "ratings-data",
        media_root=root / "ratings-media" / "family_cinema",
        ingress_only=False,
        static_dir=embedded.state.settings.static_dir,
    ), tmdb_transport=httpx.MockTransport(rating_titles), omdb_transport=httpx.MockTransport(changing_ratings),
       screenwise_transport=no_screenwise())

    imdb = create_app(Settings(
        data_dir=root / "imdb-data", media_root=root / "imdb-media",
        ingress_only=False, static_dir=embedded.state.settings.static_dir,
    ), tmdb_transport=CatalogueFixture().transport(), imdb_transport=httpx.MockTransport(synthetic_imdb),
       screenwise_transport=no_screenwise())
    imdb.dependency_overrides[can_manage] = lambda: True

    guidance = create_app(Settings(
        data_dir=root / "guidance-data",
        media_root=root / "guidance-media" / "family_cinema",
        ingress_only=False,
        static_dir=embedded.state.settings.static_dir,
    ), tmdb_transport=CatalogueFixture().transport(), screenwise_transport=httpx.MockTransport(screenwise_fixture),
       common_sense_transport=httpx.MockTransport(common_sense_fixture))
    guidance.dependency_overrides[can_manage] = lambda: True

    provider_root = root / "provider-media" / "family_cinema"
    offline_flixtor = httpx.MockTransport(lambda _: httpx.Response(503))
    provider = create_app(Settings(
        data_dir=root / "provider-data", media_root=provider_root,
        ingress_only=False, static_dir=embedded.state.settings.static_dir,
    ), tmdb_transport=CatalogueFixture().transport(), screenwise_transport=no_screenwise(),
       ha_adapter=LocalFileReceiver(provider_root).adapter(), flixtor_transport=offline_flixtor)
    provider.dependency_overrides[can_manage] = lambda: True
    provider.dependency_overrides[can_manage_flixtor] = lambda: True
    provider_root.parent.mkdir()
    mount = catalogue.state.settings.media_root.parent
    mount.mkdir()

    receivers = EventReceiver()
    tv = "media_player.fixture_android_tv"
    receivers.rows.append({"entity_id": tv, "platform": "androidtv_remote",
                           "id": "fixture-android", "disabled_by": None})
    receivers.states.append(state(tv, "on", friendly_name="Fixture Android TV",
                                  device_class="tv", supported_features=512))
    streaming = create_app(Settings(
        data_dir=root / "streaming-data", media_root=root / "streaming-media",
        ingress_only=False, static_dir=embedded.state.settings.static_dir,
    ), tmdb_transport=StreamingCatalogue().transport(), ha_adapter=receivers.adapter(),
       screenwise_transport=no_screenwise())
    streaming.dependency_overrides[can_manage] = lambda: True

    discovery_availability = create_app(Settings(
        data_dir=root / "discover-availability-data", media_root=root / "discover-availability-media",
        static_dir=embedded.state.settings.static_dir,
    ), tmdb_transport=DiscoverAvailabilityCatalogue().transport(), screenwise_transport=no_screenwise())
    discovery_availability.state.supervisor_version.supported = True
    discovery_availability.state.supervisor_version.expires = float("inf")

    flixtor_receiver = FlixtorReceiver()
    flixtor_feed = PlaybackFeed()
    flixtor_feed.cors = None
    flixtor_feed.player_text = json.dumps({"file": MEDIA_URL, "downloadId": "", "tracks": [
        {"kind": "captions", "label": "English", "file": "https://flixtor.vip/sub/fixture/en.vtt", "default": True},
        {"kind": "captions", "label": "French", "file": "https://flixtor.vip/sub/fixture/fr.vtt"},
    ]})
    flixtor = create_app(Settings(
        data_dir=root / "flixtor-data", media_root=root / "flixtor-media",
        ingress_only=False, static_dir=embedded.state.settings.static_dir,
        plex_cast_url="http://127.0.0.1:8100",
    ), tmdb_transport=StreamingCatalogue().transport(), ha_adapter=flixtor_receiver.adapter(),
       flixtor_transport=httpx.MockTransport(flixtor_feed), screenwise_transport=no_screenwise(),
       monitor_playback=True, plex_relay_port=None)
    flixtor.dependency_overrides[can_manage] = lambda: True
    flixtor.dependency_overrides[can_manage_flixtor] = lambda: True

    # Each episode starts two minutes before its end, so Now Playing shows Up next at once.
    series_receiver = FlixtorReceiver(start_at=9180)
    series_receiver.states[0] = state()
    series_feed = EpisodeFeed()
    series_feed.cors = None
    flixtor_series = create_app(Settings(
        data_dir=root / "flixtor-series-data", media_root=root / "flixtor-series-media",
        ingress_only=False, static_dir=embedded.state.settings.static_dir,
    ), tmdb_transport=httpx.MockTransport(series_catalogue), ha_adapter=series_receiver.adapter(),
       flixtor_transport=httpx.MockTransport(series_feed), screenwise_transport=no_screenwise(),
       monitor_playback=True, plex_relay_port=None)
    flixtor_series.dependency_overrides[can_manage] = lambda: True

    def transfer_fixture(name):
        titles = CatalogueFixture()
        titles.expected_key = name + "-fixture-key"
        instance = create_app(Settings(
            data_dir=root / name / "data", media_root=root / name / "media" / "family_cinema",
            ingress_only=False, static_dir=embedded.state.settings.static_dir,
        ), tmdb_transport=titles.transport(), screenwise_transport=no_screenwise(),
           ha_adapter=EventReceiver().adapter())
        instance.dependency_overrides[can_manage] = lambda: True
        return instance

    source = transfer_fixture("transfer-source")
    destination = transfer_fixture("transfer-destination")
    profiles_media = root / "profiles-media"
    profiles_media.mkdir()
    profiles_receiver = EventReceiver()
    child_id = "e" * 32
    profiles_adapter = profiles_receiver.adapter()

    async def profile_users():
        return [{"id": child_id, "name": "Fixture child", "is_active": True, "system_generated": False}]

    profiles_adapter.list_users = profile_users
    profiles = create_app(Settings(
        data_dir=root / "profiles-data", static_dir=embedded.state.settings.static_dir,
        media_root=profiles_media / "family_cinema",
    ), tmdb_transport=CatalogueFixture().transport(), screenwise_transport=no_screenwise(),
       ha_adapter=profiles_adapter, monitor_playback=True)
    profiles.state.supervisor_version.supported = True
    profiles.state.supervisor_version.expires = float("inf")
    plex_feed = PlexMediaFixture()
    plex_feed.approved = True
    plex_receiver = FlixtorReceiver()
    plex_receiver.states[0] = state()
    plex = create_app(Settings(
        data_dir=root / "plex-data", static_dir=embedded.state.settings.static_dir,
        media_root=root / "plex-media" / "family_cinema", plex_cast_url="http://127.0.0.1:8100",
    ), plex_transport=httpx.MockTransport(plex_feed), screenwise_transport=no_screenwise(),
       ha_adapter=plex_receiver.adapter(), plex_relay_port=None,
       tmdb_transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"id": 42, "results": {}})))
    plex.state.supervisor_version.supported = True
    plex.state.supervisor_version.expires = float("inf")

    jellyfin_receiver = FlixtorReceiver()
    jellyfin_receiver.states[0] = state()

    def resolve_jellyfin(host, port, *args, **kwargs):
        # Only the fixture name resolves, and only to a local network address.
        if host != "jellyfin.fixture.home":
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.10", port))]

    jellyfin = create_app(Settings(
        data_dir=root / "jellyfin-data", static_dir=embedded.state.settings.static_dir,
        media_root=root / "jellyfin-media" / "family_cinema", plex_cast_url="http://127.0.0.1:8100",
    ), jellyfin_transport=httpx.MockTransport(JellyfinFixture()), jellyfin_resolve=resolve_jellyfin,
       screenwise_transport=no_screenwise(), ha_adapter=jellyfin_receiver.adapter(), plex_relay_port=None,
       tmdb_transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"id": 42, "results": {}})))
    jellyfin.state.supervisor_version.supported = True
    jellyfin.state.supervisor_version.expires = float("inf")

    @asynccontextmanager
    async def lifespan(_app):
        async with (
            embedded.router.lifespan_context(embedded),
            catalogue.router.lifespan_context(catalogue),
            ratings.router.lifespan_context(ratings),
            imdb.router.lifespan_context(imdb),
            guidance.router.lifespan_context(guidance),
            provider.router.lifespan_context(provider),
            streaming.router.lifespan_context(streaming),
            discovery_availability.router.lifespan_context(discovery_availability),
            flixtor.router.lifespan_context(flixtor),
            flixtor_series.router.lifespan_context(flixtor_series),
            source.router.lifespan_context(source),
            destination.router.lifespan_context(destination),
            profiles.router.lifespan_context(profiles),
            plex.router.lifespan_context(plex),
            jellyfin.router.lifespan_context(jellyfin),
        ):
            # Only these dedicated temporary directories are fixture mounts.
            with (patch("family_cinema.storage.is_media_mount",
                        lambda path, fd=None: path in (mount, provider_root.parent, profiles_media)),
                  patch("family_cinema.storage.disk_usage",
                        lambda fd: SimpleNamespace(total=100*1024**3, free=50*1024**3))):
                with flixtor.state.session_factory.begin() as session:
                    save_flixtor_settings(session, flixtor.state.settings.data_dir, FlixtorUpdate(
                        enabled=True, email=EMAIL, password=SecretStr(PASSWORD)), '"none"')
                with flixtor_series.state.session_factory.begin() as session:
                    save_flixtor_settings(session, flixtor_series.state.settings.data_dir, FlixtorUpdate(
                        enabled=True, email=EMAIL, password=SecretStr(PASSWORD)), '"none"')
                with flixtor_series.state.session_factory() as session:
                    store_provider_key(session, "tmdb", SecretStr("fixture-token"))
                with profiles.state.session_factory() as session:
                    store_provider_key(session, "tmdb", SecretStr("fixture-token"))
                with plex.state.session_factory() as session:
                    store_provider_key(session, "tmdb", SecretStr("fixture-token"))
                with jellyfin.state.session_factory() as session:
                    store_provider_key(session, "tmdb", SecretStr("fixture-token"))
                store_plex_titles(plex)
                store_jellyfin_titles(jellyfin)
                yield

    app = FastAPI(lifespan=lifespan)

    @app.get("/test/streaming/receiver-calls")
    def streaming_receiver_calls():
        return {
            "registry_reads": sum(command["type"] == "config/entity_registry/list" for command in receivers.commands),
            "service_calls": [{"path": path, "body": body} for method, path, body in receivers.calls
                              if method == "POST" and path.startswith("/core/api/services/")],
        }

    @app.get("/test/flixtor/receiver-calls")
    def flixtor_receiver_calls():
        return {
            "service_calls": [{"path": path, "body": body} for method, path, body in flixtor_receiver.calls
                              if method == "POST" and path.startswith("/core/api/services/")],
            "expected_media_url": MEDIA_URL,
        }

    @app.post("/test/profile-receiver")
    async def profile_receiver(status: Literal["idle", "playing"], filename: str | None = None,
                               position: float | None = None, seek: bool = True):
        if filename is not None:
            profiles_receiver.media = f"media-source://media_source/local/family_cinema/{filename}"
        attributes = {"supported_features": FEATURES if seek else FEATURES & ~2}
        if position is not None:
            attributes.update(media_position=position, media_duration=120)
        profiles_receiver.publish(state(status=status, content=profiles_receiver.media if status == "playing" else None,
                                        **attributes))

    app.mount("/api/hassio_ingress/fake-session", embedded)
    app.mount("/api/hassio_ingress/catalogue-fixture", catalogue)
    app.mount("/api/hassio_ingress/ratings-fixture", ratings)
    app.mount("/api/hassio_ingress/imdb-fixture", imdb)
    app.mount("/api/hassio_ingress/guidance-fixture", guidance)
    app.mount("/api/hassio_ingress/provider-fixture", provider)
    app.mount("/api/hassio_ingress/streaming-fixture", streaming)
    app.mount("/api/hassio_ingress/discover-availability-fixture",
              simulated_ingress(discovery_availability, identity_headers()))
    app.mount("/api/hassio_ingress/flixtor-fixture", flixtor)
    app.mount("/api/hassio_ingress/flixtor-series-fixture", flixtor_series)
    app.mount("/api/hassio_ingress/transfer-source", source)
    app.mount("/api/hassio_ingress/transfer-destination", destination)
    app.mount("/api/hassio_ingress/profile-admin", simulated_ingress(profiles, identity_headers()))
    app.mount("/api/hassio_ingress/profile-viewer", simulated_ingress(profiles, identity_headers(VIEWER_ID, admin=False)))
    app.mount("/api/hassio_ingress/profile-child", simulated_ingress(profiles, identity_headers(child_id, admin=False)))
    app.mount("/api/hassio_ingress/plex-admin", simulated_ingress(plex, identity_headers()))
    app.mount("/api/hassio_ingress/plex-viewer", simulated_ingress(plex, identity_headers(VIEWER_ID, admin=False)))
    app.mount("/api/hassio_ingress/jellyfin-admin", simulated_ingress(jellyfin, identity_headers()))
    uvicorn.run(app, host=os.environ.get("FAMILY_CINEMA_FIXTURE_HOST", "127.0.0.1"),
                port=8177, proxy_headers=False)
