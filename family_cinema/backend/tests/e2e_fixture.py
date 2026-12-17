"""Offline provider and receiver transports shared by the household journey fixtures."""
import asyncio
import json
from contextlib import asynccontextmanager
from threading import Event

import httpx

from test_catalogue import fixture
from test_ha import CAST, HAFixture


class CatalogueFixture:
    availability_status = 200
    expected_key = "fixture-token"

    def transport(self):
        return httpx.MockTransport(self.respond)

    def respond(self, request):
        assert request.url.host == "api.themoviedb.org"
        assert request.headers["authorization"] == f"Bearer {self.expected_key}"
        if request.url.path in ("/3/certification/movie/list", "/3/certification/tv/list"):
            return httpx.Response(200, json={"certifications": {}})
        if request.url.path == "/3/configuration/languages":
            return httpx.Response(200, json=[{"iso_639_1": "en", "english_name": "English"}])
        if request.url.path in ("/3/search/movie", "/3/discover/movie"):
            page = fixture("movies")
            page["page"] = int(request.url.params["page"])
            for movie in page["results"]:
                movie.update(poster_path=None, backdrop_path=None)
            return httpx.Response(200, json=page)
        if request.url.path in ("/3/movie/41", "/3/movie/42"):
            movie = fixture("movie_detail")
            if request.url.path.endswith("/42"):
                movie.update(fixture("movies")["results"][1], imdb_id="tt0000042",
                             external_ids={"imdb_id": "tt0000042"})
            return httpx.Response(200, json={**movie, "poster_path": None, "backdrop_path": None})
        if request.url.path == "/3/tv/41":
            return httpx.Response(200, json={**fixture("tv_detail"), "poster_path": None, "backdrop_path": None})
        if request.url.path == "/3/movie/41/watch/providers":
            return httpx.Response(self.availability_status, json={"id": 41, "results": {"IS": {
                "link": "https://www.themoviedb.org/movie/41/watch?locale=IS",
                "flatrate": [{"provider_id": 1, "provider_name": "Fixture Cinema", "display_priority": 1}],
            }}})
        raise AssertionError(request.url.path)


class EventReceiver(HAFixture):
    """Keep the fixture subscription open so the real background monitor receives events."""
    def __init__(self):
        super().__init__()
        self.updates = asyncio.Queue()
        self.seek_received = Event()

    def http(self, request):
        response = super().http(request)
        if request.url.path == "/core/api/services/media_player/media_seek":
            self.seek_received.set()
        return response

    @asynccontextmanager
    async def ws(self, url):
        async with super().ws(url) as socket:
            recv = socket.recv

            async def receive():
                try:
                    return await recv()
                except OSError:
                    return await self.updates.get()

            socket.recv = receive
            yield socket

    def emit(self, client, current):
        client.portal.call(self.publish, current)

    def publish(self, current):
        previous = self.states[0]
        self.states[0] = current
        self.updates.put_nowait(json.dumps({"type": "event", "id": 2, "event": {
            "event_type": "state_changed", "data": {
                "entity_id": CAST, "old_state": previous, "new_state": current,
            },
        }}))


class LocalFileReceiver(EventReceiver):
    """Browse and serve the one MP4 saved by the provider workflow test."""
    def __init__(self, media_root):
        super().__init__()
        self.media_root = media_root

    @asynccontextmanager
    async def ws(self, url):
        files = list(self.media_root.glob("*.mp4"))
        if files:
            file, = files
            self.media = f"media-source://media_source/local/family_cinema/{file.name}"
            self.body = file.read_bytes()
        async with super().ws(url) as socket:
            yield socket

    def http(self, request):
        if request.url.path == "/core/api/services/media_player/play_media":
            assert self.media_reads
            assert json.loads(request.content) == {
                "entity_id": CAST, "media_content_id": self.media, "media_content_type": self.mime,
            }
        return super().http(request)
