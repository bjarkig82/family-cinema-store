"""A fake Jellyfin server for httpx.MockTransport, with a small synthetic library.

Use `JellyfinFixture()` as the handler (`httpx.MockTransport(fixture)`), flip its flags to
change what the server does, and read `fixture.calls` (method, path, query params) to see
what the code under test sent.
"""
import json

import httpx

ORIGIN = "http://192.168.1.10:8096"
TOKEN = "synthetic-jellyfin-token"
SERVER_ID = "fixtureserver0000000000000000001"
USER_ID = "fixtureuser00000000000000000001"
PASSWORD = "synthetic-password"
USERNAME = "fixture-family"
MOVIE_ID = "a" * 32
SERIES_ID = "b" * 32
EPISODE_ID = "c" * 32
NEXT_EPISODE_ID = "d" * 32
COPY_MOVIE_ID = "e" * 32
IMDB_ONLY_MOVIE_ID = "f" * 32
NESTED_MOVIE_ID = "7" * 32  # in a subfolder of LIBRARY_ID, so its ParentId is not a library
VIRTUAL_EPISODE_ID = "5" * 32  # a "missing" episode Jellyfin lists without a file
LIBRARY_ID = "1" * 32
OTHER_LIBRARY_ID = "2" * 32
SUBFOLDER_ID = "4" * 32
ROOT_FOLDER_ID = "8" * 32
PLAY_SESSION_ID = "fixture-play-session"
QUICK_CONNECT_SECRET = "fixture-quick-connect-secret"
QUICK_CONNECT_CODE = "123456"
STREAM_BYTES = bytes(range(256)) * 4
SEGMENT_BYTES = b"synthetic-ts-segment-"

ITEMS = {
    MOVIE_ID: {
        "Name": "Fixture Film", "Type": "Movie", "ParentId": LIBRARY_ID, "ProductionYear": 2001,
        "ProviderIds": {"Tmdb": "42", "Imdb": "tt0000042"},
    },
    SERIES_ID: {
        "Name": "Fixture Show", "Type": "Series", "ParentId": LIBRARY_ID, "ProductionYear": 2005,
        "ProviderIds": {"Tmdb": "9", "Tvdb": "900"},
    },
    IMDB_ONLY_MOVIE_ID: {
        "Name": "Fixture Imdb Only", "Type": "Movie", "ParentId": LIBRARY_ID, "ProductionYear": 2003,
        "ProviderIds": {"Imdb": "tt0000077"},
    },
    COPY_MOVIE_ID: {
        "Name": "Fixture Film", "Type": "Movie", "ParentId": OTHER_LIBRARY_ID, "ProductionYear": 2001,
        "ProviderIds": {"Tmdb": "42", "Imdb": "tt0000042"},
    },
    EPISODE_ID: {
        "Name": "Fixture Pilot", "Type": "Episode", "ParentId": "3" * 32, "SeriesId": SERIES_ID,
        "SeriesName": "Fixture Show", "ParentIndexNumber": 1, "IndexNumber": 1,
    },
    NEXT_EPISODE_ID: {
        "Name": "Fixture Second", "Type": "Episode", "ParentId": "3" * 32, "SeriesId": SERIES_ID,
        "SeriesName": "Fixture Show", "ParentIndexNumber": 1, "IndexNumber": 2,
    },
    VIRTUAL_EPISODE_ID: {
        "Name": "Fixture Unaired", "Type": "Episode", "ParentId": "3" * 32, "SeriesId": SERIES_ID,
        "SeriesName": "Fixture Show", "ParentIndexNumber": 1, "IndexNumber": 3, "LocationType": "Virtual",
    },
    NESTED_MOVIE_ID: {
        "Name": "Fixture Saga Film", "Type": "Movie", "ParentId": SUBFOLDER_ID, "ProductionYear": 2004,
        "ProviderIds": {"Tmdb": "55", "Imdb": "tt0000055"},
    },
}
EPISODE_IDS = [EPISODE_ID, NEXT_EPISODE_ID, VIRTUAL_EPISODE_ID]


LIBRARIES = {LIBRARY_ID: "Fixture Movies", OTHER_LIBRARY_ID: "Fixture Family Movies"}
# Folders inside a library that are not libraries themselves.
FOLDERS = {SUBFOLDER_ID: {"Name": "Fixture Sagas", "Type": "Folder", "ParentId": LIBRARY_ID}}


def ancestors(item_id: str) -> list[dict]:
    """The item's parents, nearest first, as GET /Items/{id}/Ancestors lists them."""
    found, parent = [], ITEMS[item_id]["ParentId"]
    while parent in FOLDERS:
        found.append({"Id": parent, "Name": FOLDERS[parent]["Name"], "Type": FOLDERS[parent]["Type"]})
        parent = FOLDERS[parent]["ParentId"]
    if parent in LIBRARIES:
        found.append({"Id": parent, "Name": LIBRARIES[parent], "Type": "CollectionFolder"})
    found.append({"Id": ROOT_FOLDER_ID, "Name": "Media Folders", "Type": "UserRootFolder"})
    return found


def streamed(status: int, content: bytes, headers: dict) -> httpx.Response:
    """A body the caller can stream; MockTransport would pre-read a `content=` body, and the
    Cast media relay streams media with `aiter_raw()`."""
    return httpx.Response(status, stream=httpx.ByteStream(content),
                          headers={**headers, "Content-Length": str(len(content))})


def item(item_id: str, fields: str | None = None) -> dict:
    """An item as the server returns it. Pass `fields` (the request's Fields value) to model
    Jellyfin leaving ProviderIds out unless the caller asked for it; None keeps everything."""
    row = {"Id": item_id, "ServerId": SERVER_ID, "RunTimeTicks": 54_000_000_000, **ITEMS[item_id]}
    if fields is not None and "providerids" not in fields.lower().split(","):
        row.pop("ProviderIds", None)
    return row


class JellyfinFixture:
    def __init__(self):
        self.version = "10.10.0"
        self.server_id = SERVER_ID
        self.quick_connect_enabled = True
        self.approved = False
        self.revoked = False
        self.administrator = False
        self.transcoding_allowed = True
        self.direct_play = True
        self.conversion_offered = True  # False: PlaybackInfo offers no conversion even when transcoding is allowed
        self.container = "mp4"  # the stored file's container; direct play also needs the profile to list it
        # Direct play also needs the request's bitrate limits to allow the file (Jellyfin assumes
        # 8 Mbps when neither the body nor the profile sets one) and, for a file with a default
        # subtitle track, a request for no subtitles (otherwise Jellyfin burns them in).
        self.bitrate = 4_000_000
        self.default_subtitle = False
        self.ignores_is_missing = False  # True: GET /Shows/{id}/Episodes lists virtual episodes anyway
        self.playback_bodies: list[dict] = []  # every PlaybackInfo request body, in order
        self.redirect_next = False
        self.timeout = False  # every request times out, as an unresponsive server would
        self.page_size: int | None = None  # caps `Limit` on GET /Items, as a server may
        self.failing_items: set[str] = set()  # GET /Items/{id} answers 500 for these
        self.hidden_items: set[str] = set()  # not in the library: absent from listings, 404 when fetched
        # (method, path, query params) of every request, in order.
        self.calls: list[tuple[str, str, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        params = dict(request.url.params)
        self.calls.append((method, path, params))
        if self.timeout:
            raise httpx.ReadTimeout("fixture timeout", request=request)
        route = path.lower()
        if self.redirect_next:
            self.redirect_next = False
            return httpx.Response(302, headers={"Location": "http://203.0.113.7/System/Info/Public"})
        if route == "/system/info/public":
            return httpx.Response(200, json={
                "ServerName": "Fixture Jellyfin", "Version": self.version, "Id": self.server_id,
                "ProductName": "Jellyfin Server", "StartupWizardCompleted": True,
            })
        if route == "/users/authenticatebyname":
            body = json.loads(request.content)
            if body.get("Username") != USERNAME or body.get("Pw") != PASSWORD:
                return httpx.Response(401)
            return self.signed_in()
        if route == "/quickconnect/initiate":
            if not self.quick_connect_enabled:
                return httpx.Response(401, text="Quick connect is not active on this server.")
            return httpx.Response(200, json={
                "Secret": QUICK_CONNECT_SECRET, "Code": QUICK_CONNECT_CODE, "Authenticated": False,
            })
        if route == "/quickconnect/connect":
            if params.get("secret") != QUICK_CONNECT_SECRET:
                return httpx.Response(404)
            return httpx.Response(200, json={
                "Secret": QUICK_CONNECT_SECRET, "Code": QUICK_CONNECT_CODE, "Authenticated": self.approved,
            })
        if route == "/users/authenticatewithquickconnect":
            body = json.loads(request.content)
            if body.get("Secret") != QUICK_CONNECT_SECRET or not self.approved:
                return httpx.Response(401)
            return self.signed_in()
        return self.authenticated(request, route, params)

    def signed_in(self) -> httpx.Response:
        return httpx.Response(200, json={
            "User": self.user(), "AccessToken": TOKEN, "ServerId": self.server_id,
        })

    def user(self) -> dict:
        return {
            "Id": USER_ID, "Name": USERNAME, "ServerId": self.server_id,
            "Policy": {
                "IsAdministrator": self.administrator,
                "EnableMediaPlayback": True,
                "EnableVideoPlaybackTranscoding": self.transcoding_allowed,
                "EnableAllFolders": True,
            },
        }

    def check_token(self, request: httpx.Request) -> None:
        """The token travels only in the Authorization header, never in the URL."""
        assert f'Token="{TOKEN}"' in request.headers.get("authorization", ""), request.url.path
        names = {name.lower() for name in request.url.params.keys()}
        assert not names & {"apikey", "api_key"}, f"token in the query string of {request.url.path}"

    def authenticated(self, request: httpx.Request, route: str, params: dict) -> httpx.Response:
        self.check_token(request)
        if self.revoked:
            return httpx.Response(401)
        method = request.method
        parts = route.strip("/").split("/")
        if method == "POST" and route == "/sessions/logout":
            return httpx.Response(204)
        if method == "GET" and route == f"/users/{USER_ID}":
            return httpx.Response(200, json=self.user())
        if method == "GET" and route == "/items":
            return self.list_items(params)
        if method == "GET" and route == "/userviews":
            views = [{"Id": view_id, "Name": name, "Type": "CollectionFolder"} for view_id, name in LIBRARIES.items()]
            return httpx.Response(200, json={"Items": views, "TotalRecordCount": len(views), "StartIndex": 0})
        if method == "GET" and route == f"/shows/{SERIES_ID}/episodes":
            lowered = {name.lower(): value for name, value in params.items()}
            hide_missing = lowered.get("ismissing") == "false" and not self.ignores_is_missing
            items = [item(episode_id, lowered.get("fields", "")) for episode_id in EPISODE_IDS
                     if episode_id not in self.hidden_items
                     and not (hide_missing and ITEMS[episode_id].get("LocationType") == "Virtual")
                     and ("season" not in lowered or str(ITEMS[episode_id]["ParentIndexNumber"]) == lowered["season"])]
            return httpx.Response(200, json={"Items": items, "TotalRecordCount": len(items), "StartIndex": 0})
        if method == "GET" and len(parts) == 2 and parts[0] == "items":
            return self.one_item(parts[1], params)
        if method == "GET" and len(parts) == 3 and parts[0] == "items" and parts[2] == "ancestors":
            if parts[1] not in ITEMS or parts[1] in self.hidden_items:
                return httpx.Response(404)
            return httpx.Response(200, json=ancestors(parts[1]))
        if method == "POST" and len(parts) == 3 and parts[0] == "items" and parts[2] == "playbackinfo":
            return self.playback_info(parts[1], request)
        if method == "GET" and len(parts) == 3 and parts[0] == "videos" and parts[2] == "stream":
            return self.stream(request, parts[1])
        if method == "DELETE" and route == "/videos/activeencodings":
            return httpx.Response(204)
        if method == "GET" and len(parts) >= 3 and parts[0] == "videos":
            return self.hls(parts[1], parts[2:])
        raise AssertionError(f"Unexpected Jellyfin request: {method} {request.url.path}")

    def list_items(self, params: dict) -> httpx.Response:
        lowered = {name.lower(): value for name, value in params.items()}
        types = (lowered.get("includeitemtypes") or "Movie,Series").split(",")
        fields = lowered.get("fields", "")
        matches = [
            item(item_id, fields) for item_id, row in ITEMS.items()
            if row["Type"] in types and item_id not in self.hidden_items
            and ("parentid" not in lowered
                 or lowered["parentid"] in {parent["Id"] for parent in ancestors(item_id)})
            and lowered.get("searchterm", "").lower() in row["Name"].lower()
        ]
        start, limit = int(lowered.get("startindex", 0)), int(lowered.get("limit", 100))
        limit = min(limit, self.page_size or limit)
        return httpx.Response(200, json={
            "Items": matches[start:start + limit], "TotalRecordCount": len(matches), "StartIndex": start,
        })

    def one_item(self, item_id: str, params: dict | None = None) -> httpx.Response:
        if item_id in self.failing_items:
            return httpx.Response(500)
        if item_id not in ITEMS or item_id in self.hidden_items:
            return httpx.Response(404)
        fields = {name.lower(): value for name, value in (params or {}).items()}.get("fields", "")
        return httpx.Response(200, json={**item(item_id, fields), "MediaSources": [self.source(item_id)]})

    def source(self, item_id: str, direct_play: bool | None = None) -> dict:
        direct_play = self.direct_play if direct_play is None else direct_play
        return {
            "Id": item_id, "Container": self.container, "Size": len(STREAM_BYTES),
            "SupportsDirectPlay": direct_play, "SupportsDirectStream": direct_play,
            "SupportsTranscoding": self.transcoding_allowed,
            "MediaStreams": [
                {"Type": "Video", "Codec": "h264", "Index": 0},
                {"Type": "Audio", "Codec": "aac", "Index": 1},
            ],
        }

    def playback_info(self, item_id: str, request: httpx.Request) -> httpx.Response:
        if item_id not in ITEMS:
            return httpx.Response(404)
        body = json.loads(request.content)
        self.playback_bodies.append(body)
        profile = body.get("DeviceProfile", {})
        listed = {name for direct_profile in profile.get("DirectPlayProfiles", [])
                  for name in direct_profile.get("Container", "").split(",")}
        limit = min(body.get("MaxStreamingBitrate") or profile.get("MaxStreamingBitrate") or 8_000_000,
                    profile.get("MaxStaticBitrate") or 8_000_000)
        burns_subtitles = self.default_subtitle and body.get("SubtitleStreamIndex") != -1
        direct = (self.direct_play and body.get("EnableDirectPlay") is True and self.container in listed
                  and self.bitrate <= limit and not burns_subtitles)
        source = self.source(item_id, direct)
        reply: dict = {"MediaSources": [source], "PlaySessionId": PLAY_SESSION_ID}
        if not direct:
            if not self.transcoding_allowed:
                reply["ErrorCode"] = "NotAllowed"
            elif self.conversion_offered:
                source["TranscodingSubProtocol"] = "hls"
                source["TranscodingContainer"] = "ts"
                source["TranscodingUrl"] = (
                    f"/videos/{item_id}/master.m3u8?MediaSourceId={item_id}"
                    f"&PlaySessionId={PLAY_SESSION_ID}&ApiKey={TOKEN}"
                )
        return httpx.Response(200, json=reply)

    def stream(self, request: httpx.Request, item_id: str) -> httpx.Response:
        if item_id not in ITEMS:
            return httpx.Response(404)
        headers = {"Content-Type": "video/x-matroska", "Accept-Ranges": "bytes"}
        wanted = request.headers.get("range", "")
        if not wanted.startswith("bytes="):
            return streamed(200, STREAM_BYTES, headers)
        first, _, last = wanted[len("bytes="):].partition("-")
        start = int(first)
        end = min(int(last) if last else len(STREAM_BYTES) - 1, len(STREAM_BYTES) - 1)
        headers["Content-Range"] = f"bytes {start}-{end}/{len(STREAM_BYTES)}"
        return streamed(206, STREAM_BYTES[start:end + 1], headers)

    def hls(self, item_id: str, rest: list[str]) -> httpx.Response:
        """Playlists and segments carry ApiKey in their relative URIs, as real Jellyfin does."""
        if item_id not in ITEMS:
            return httpx.Response(404)
        key = f"MediaSourceId={item_id}&PlaySessionId={PLAY_SESSION_ID}&ApiKey={TOKEN}"
        mpegurl = {"Content-Type": "application/vnd.apple.mpegurl"}
        if rest == ["master.m3u8"]:
            text = (
                "#EXTM3U\n"
                '#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720,CODECS="avc1.64001f,mp4a.40.2"\n'
                f"main.m3u8?{key}\n"
            )
            return httpx.Response(200, text=text, headers=mpegurl)
        if rest == ["main.m3u8"]:
            text = (
                "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:6\n#EXT-X-MEDIA-SEQUENCE:0\n"
                "#EXTINF:6.0,\n"
                f"hls1/main/0.ts?{key}\n"
                "#EXTINF:6.0,\n"
                f"hls1/main/1.ts?{key}\n"
                "#EXT-X-ENDLIST\n"
            )
            return httpx.Response(200, text=text, headers=mpegurl)
        if len(rest) == 3 and rest[:2] == ["hls1", "main"] and rest[2].endswith(".ts"):
            return streamed(200, SEGMENT_BYTES + rest[2].encode(), {"Content-Type": "video/mp2t"})
        raise AssertionError(f"Unexpected Jellyfin stream request: /videos/{item_id}/{'/'.join(rest)}")
