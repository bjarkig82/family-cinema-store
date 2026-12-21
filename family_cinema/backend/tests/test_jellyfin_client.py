import logging
from time import monotonic

import httpx
import pytest
from pydantic import SecretStr

from family_cinema.models import Attribution, EpisodeRef, ExternalIds, TitleDetail, TitleRef
from family_cinema.providers.budget import ProviderBudget
from family_cinema.providers.jellyfin import (
    CAST_PROFILE,
    JellyfinAddressError,
    JellyfinCastUnsupported,
    JellyfinClient,
    JellyfinHls,
    JellyfinItem,
    JellyfinQuickConnectDisabled,
    JellyfinQuickConnectExpired,
    JellyfinOutdated,
    JellyfinStream,
    JellyfinTranscodingDenied,
    JellyfinUnauthorized,
    JellyfinUnavailable,
    QuickConnect,
    ServerInfo,
    SignedIn,
    UserPolicy,
)

from jellyfin_fixture import (
    COPY_MOVIE_ID, IMDB_ONLY_MOVIE_ID, ITEMS, LIBRARIES, LIBRARY_ID, MOVIE_ID, NESTED_MOVIE_ID, NEXT_EPISODE_ID,
    OTHER_LIBRARY_ID, SERIES_ID,
    ORIGIN, PASSWORD, PLAY_SESSION_ID, QUICK_CONNECT_CODE, QUICK_CONNECT_SECRET, SERVER_ID, TOKEN, USER_ID, USERNAME,
    JellyfinFixture,
)

DEVICE = "fixture-device-1"


def make(fixture=None, **options):
    fixture = fixture or JellyfinFixture()
    return fixture, JellyfinClient(transport=httpx.MockTransport(fixture), **options)


def test_server_info_reads_id_name_and_version():
    _, client = make()
    assert client.server_info(ORIGIN, ProviderBudget()) == ServerInfo(SERVER_ID, "Fixture Jellyfin", (10, 10, 0))


def test_outdated_server_is_reported():
    fixture = JellyfinFixture()
    fixture.version = "10.0.0"
    _, client = make(fixture)
    with pytest.raises(JellyfinOutdated):
        client.server_info(ORIGIN, ProviderBudget())


def test_sign_in_returns_token_and_never_sends_it_in_the_url():
    fixture, client = make()
    result = client.sign_in(ORIGIN, DEVICE, USERNAME, SecretStr(PASSWORD), ProviderBudget())
    assert result == SignedIn(USER_ID, USERNAME, SecretStr(TOKEN))
    assert TOKEN not in repr(result)
    for _, path, params in fixture.calls:
        assert TOKEN not in path and PASSWORD not in path
        assert TOKEN not in str(params) and PASSWORD not in str(params)


def test_requests_carry_the_authorization_header():
    seen = []

    def handler(request):
        seen.append(request.headers["authorization"])
        return JellyfinFixture()(request)

    client = JellyfinClient(transport=httpx.MockTransport(handler))
    client.sign_in(ORIGIN, DEVICE, USERNAME, SecretStr(PASSWORD), ProviderBudget())
    client.policy(ORIGIN, DEVICE, SecretStr(TOKEN), USER_ID, ProviderBudget())
    assert seen[0].startswith('MediaBrowser Client="Family Cinema", Device="Home Assistant", '
                              f'DeviceId="{DEVICE}", Version="')
    assert "Token=" not in seen[0]
    assert seen[1].endswith(f', Token="{TOKEN}"')


def test_wrong_password_is_unauthorized():
    _, client = make()
    with pytest.raises(JellyfinUnauthorized):
        client.sign_in(ORIGIN, DEVICE, USERNAME, SecretStr("wrong"), ProviderBudget())


def test_quick_connect_flow():
    fixture, client = make()
    pending = client.quick_connect_start(ORIGIN, DEVICE, ProviderBudget())
    assert pending.code == QUICK_CONNECT_CODE
    assert QUICK_CONNECT_SECRET not in repr(pending)
    assert pending.expires > monotonic() + 500
    assert client.quick_connect_poll(ORIGIN, DEVICE, pending, ProviderBudget()) is None
    fixture.approved = True
    result = client.quick_connect_poll(ORIGIN, DEVICE, pending, ProviderBudget())
    assert result == SignedIn(USER_ID, USERNAME, SecretStr(TOKEN))


def test_quick_connect_disabled_and_expired():
    fixture, client = make()
    fixture.quick_connect_enabled = False
    with pytest.raises(JellyfinQuickConnectDisabled):
        client.quick_connect_start(ORIGIN, DEVICE, ProviderBudget())
    past = QuickConnect(QUICK_CONNECT_SECRET, QUICK_CONNECT_CODE, monotonic() - 1)
    with pytest.raises(JellyfinQuickConnectExpired):
        client.quick_connect_poll(ORIGIN, DEVICE, past, ProviderBudget())
    unknown = QuickConnect("unknown-secret", QUICK_CONNECT_CODE, monotonic() + 100)
    with pytest.raises(JellyfinQuickConnectExpired):
        client.quick_connect_poll(ORIGIN, DEVICE, unknown, ProviderBudget())


def test_policy_reports_admin_and_transcoding():
    fixture, client = make()
    assert client.policy(ORIGIN, DEVICE, SecretStr(TOKEN), USER_ID, ProviderBudget()) == UserPolicy(False, True)
    fixture.administrator = True
    fixture.transcoding_allowed = False
    assert client.policy(ORIGIN, DEVICE, SecretStr(TOKEN), USER_ID, ProviderBudget()) == UserPolicy(True, False)


def test_revoked_token_is_unauthorized():
    fixture, client = make()
    fixture.revoked = True
    with pytest.raises(JellyfinUnauthorized):
        client.policy(ORIGIN, DEVICE, SecretStr(TOKEN), USER_ID, ProviderBudget())


def test_sign_out_posts_logout_and_never_raises():
    fixture, client = make()
    client.sign_out(ORIGIN, DEVICE, SecretStr(TOKEN), ProviderBudget())
    assert fixture.calls[-1][:2] == ("POST", "/Sessions/Logout")
    fixture.revoked = True
    client.sign_out(ORIGIN, DEVICE, SecretStr(TOKEN), ProviderBudget())
    client.sign_out("ftp://nowhere", DEVICE, SecretStr(TOKEN), ProviderBudget())


def test_http_hostname_that_turns_public_is_refused_before_sending():
    answers = iter(["192.168.1.10", "203.0.113.7"])

    def resolve(host, port, *args, **kwargs):
        return [(2, 1, 6, "", (next(answers), port))]

    fixture, client = make(resolve=resolve)
    client.server_info("http://jellyfin.home:8096", ProviderBudget())
    with pytest.raises(JellyfinAddressError):
        client.server_info("http://jellyfin.home:8096", ProviderBudget())
    assert len(fixture.calls) == 1


def test_no_redirects_and_no_secrets_logged(caplog):
    fixture, client = make()
    caplog.set_level(logging.DEBUG)
    fixture.redirect_next = True
    with pytest.raises(JellyfinUnavailable):
        client.server_info(ORIGIN, ProviderBudget())
    assert len(fixture.calls) == 1
    client.sign_in(ORIGIN, DEVICE, USERNAME, SecretStr(PASSWORD), ProviderBudget())
    client.policy(ORIGIN, DEVICE, SecretStr(TOKEN), USER_ID, ProviderBudget())
    assert TOKEN not in caplog.text and PASSWORD not in caplog.text


def test_timeout_and_transport_failures_are_distinguished():
    from family_cinema.providers.jellyfin import JellyfinTimeout

    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    def broken(request):
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(JellyfinTimeout):
        JellyfinClient(transport=httpx.MockTransport(slow)).server_info(ORIGIN, ProviderBudget())
    with pytest.raises(JellyfinUnavailable):
        JellyfinClient(transport=httpx.MockTransport(broken)).server_info(ORIGIN, ProviderBudget())


def test_client_version_matches_the_app_manifest():
    from pathlib import Path

    import yaml

    from family_cinema.providers import jellyfin

    app_dir = Path(__file__).resolve().parents[2]
    config = yaml.safe_load((app_dir / "config.yaml").read_text())
    assert jellyfin.APP_VERSION == config["version"]


SOURCE = "https://example.invalid/title"


def detail(kind="movie", tmdb_id=42, title="Fixture Film", imdb_id="tt0000042", tvdb_id=None):
    return TitleDetail(
        ref=TitleRef(kind=kind, tmdb_id=tmdb_id), title=title, source_url=SOURCE, certifications={},
        external_ids=ExternalIds(imdb_id=imdb_id, tvdb_id=tvdb_id),
        attribution=Attribution(provider="tmdb", source_url=SOURCE, notice="TMDB"),
    )


def lookup(client, title, episode=None, candidates=()):
    return client.lookup(ORIGIN, DEVICE, SecretStr(TOKEN), USER_ID, title, episode, candidates, ProviderBudget())


def test_library_items_pages_and_maps_ids():
    fixture, client = make()
    fixture.page_size = 2
    items = list(client.library_items(ORIGIN, DEVICE, SecretStr(TOKEN), USER_ID, ProviderBudget()))
    wanted = {item_id for item_id, row in ITEMS.items() if row["Type"] in ("Movie", "Series")}
    assert sorted(item.item_id for item in items) == sorted(wanted)
    by_id = {item.item_id: item for item in items}
    assert by_id[MOVIE_ID] == JellyfinItem(
        MOVIE_ID, "movie", "Fixture Film", LIBRARIES[LIBRARY_ID], {"tmdb": "42", "imdb": "tt0000042"})
    assert by_id[SERIES_ID].kind == "tv" and by_id[SERIES_ID].ids == {"tmdb": "9", "tvdb": "900"}
    assert by_id[COPY_MOVIE_ID].library == LIBRARIES[OTHER_LIBRARY_ID]
    listing = [params for _, path, params in fixture.calls if path == "/Items"]
    assert len(listing) > 1
    assert all(params["Fields"] == "ProviderIds,ParentId" and params["Limit"] == "500" for params in listing)
    assert sum(1 for _, path, _ in fixture.calls if path == "/UserViews") == 1


def test_library_items_take_the_library_from_the_view_they_are_listed_under():
    fixture, client = make()
    items = list(client.library_items(ORIGIN, DEVICE, SecretStr(TOKEN), USER_ID, ProviderBudget()))
    by_id = {item.item_id: item for item in items}
    # Its ParentId is a subfolder, not a library.
    assert by_id[NESTED_MOVIE_ID].library == LIBRARIES[LIBRARY_ID]
    assert len(items) == len(by_id)
    views = {params.get("ParentId") for _, path, params in fixture.calls if path == "/Items"}
    assert views == set(LIBRARIES)
    assert not [path for _, path, _ in fixture.calls if path.startswith("/Items/")]


def test_lookup_matches_movie_by_tmdb_and_returns_both_copies():
    fixture, client = make()
    matches, incomplete = lookup(client, detail())
    assert [(item.item_id, item.library) for item in matches] == [
        (MOVIE_ID, LIBRARIES[LIBRARY_ID]), (COPY_MOVIE_ID, LIBRARIES[OTHER_LIBRARY_ID])]
    assert incomplete is False
    assert all(item.kind == "movie" for item in matches)
    assert sum(1 for _, path, _ in fixture.calls if path == "/UserViews") == 1


def test_lookup_matches_imdb_only_item_from_candidates():
    _, client = make()
    title = detail(tmdb_id=77, title="Unrelated Search", imdb_id="tt0000077")
    assert lookup(client, title) == ([], False)
    matches, incomplete = lookup(client, title, candidates=[IMDB_ONLY_MOVIE_ID])
    assert [item.item_id for item in matches] == [IMDB_ONLY_MOVIE_ID] and incomplete is False


def test_conflicting_ids_do_not_match():
    _, client = make()
    ITEMS[COPY_MOVIE_ID]["ProviderIds"] = {"Tmdb": "42", "Imdb": "tt9999999"}
    try:
        matches, _ = lookup(client, detail())
    finally:
        ITEMS[COPY_MOVIE_ID]["ProviderIds"] = {"Tmdb": "42", "Imdb": "tt0000042"}
    assert [item.item_id for item in matches] == [MOVIE_ID]


def test_lookup_finds_exact_episode():
    _, client = make()
    series = detail(kind="tv", tmdb_id=9, title="Fixture Show", imdb_id=None, tvdb_id=900)

    def episode(number, season=1):
        return EpisodeRef(series=TitleRef(kind="tv", tmdb_id=9), season=season, episode=number)

    matches, incomplete = lookup(client, series, episode(2))
    assert [(item.item_id, item.kind, item.season, item.episode) for item in matches] == [
        (NEXT_EPISODE_ID, "episode", 1, 2)]
    assert incomplete is False
    assert lookup(client, series, episode(9)) == ([], False)
    assert lookup(client, series, episode(1, season=2)) == ([], False)


def test_lookup_skips_missing_episodes():
    series = detail(kind="tv", tmdb_id=9, title="Fixture Show", imdb_id=None, tvdb_id=900)
    unaired = EpisodeRef(series=TitleRef(kind="tv", tmdb_id=9), season=1, episode=3)
    fixture, client = make()
    assert lookup(client, series, unaired) == ([], False)
    listing = [params for _, path, params in fixture.calls if path == f"/Shows/{SERIES_ID}/Episodes"]
    assert listing and all(params["isMissing"] == "false" for params in listing)
    # A server that lists them anyway still marks them Virtual.
    fixture, client = make()
    fixture.ignores_is_missing = True
    assert lookup(client, series, unaired) == ([], False)


def test_failed_candidate_marks_incomplete():
    fixture, client = make()
    fixture.failing_items = {COPY_MOVIE_ID}
    matches, incomplete = lookup(client, detail(title="Unrelated Search"), candidates=[MOVIE_ID, COPY_MOVIE_ID])
    assert [item.item_id for item in matches] == [MOVIE_ID]
    assert incomplete is True


def test_deleted_candidate_is_not_a_match_and_keeps_the_lookup_complete():
    fixture, client = make()
    fixture.hidden_items = {MOVIE_ID, COPY_MOVIE_ID}
    assert lookup(client, detail(), candidates=[MOVIE_ID]) == ([], False)
    assert ("GET", f"/Items/{MOVIE_ID}") in [call[:2] for call in fixture.calls]


def test_lookup_confirms_only_matching_search_hits():
    fixture, client = make()
    # "Fixture" finds every movie; only the two copies of tmdb 42 match.
    matches, incomplete = lookup(client, detail(title="Fixture"))
    assert [item.item_id for item in matches] == [MOVIE_ID, COPY_MOVIE_ID] and incomplete is False
    searches = [params for _, path, params in fixture.calls if path == "/Items"]
    assert searches and all(params["Fields"] == "ProviderIds,ParentId" for params in searches)
    assert not [path for _, path, _ in fixture.calls
                if path.startswith("/Items/") and (IMDB_ONLY_MOVIE_ID in path or NESTED_MOVIE_ID in path)]


def test_lookup_names_a_nested_item_by_its_library():
    title = detail(tmdb_id=55, title="Fixture Saga Film", imdb_id="tt0000055")
    for candidates in ((), [NESTED_MOVIE_ID]):
        fixture, client = make()
        search = title if not candidates else detail(tmdb_id=55, title="Unrelated Search", imdb_id="tt0000055")
        matches, incomplete = lookup(client, search, candidates=candidates)
        assert [(item.item_id, item.library) for item in matches] == [(NESTED_MOVIE_ID, LIBRARIES[LIBRARY_ID])]
        assert incomplete is False
        ancestors = [params for _, path, params in fixture.calls if path == f"/Items/{NESTED_MOVIE_ID}/Ancestors"]
        assert ancestors == [{"userId": USER_ID}]
    # A flat item's ParentId is the library, so it needs no extra request.
    fixture, client = make()
    lookup(client, detail())
    assert not [path for _, path, _ in fixture.calls if path.endswith("/Ancestors")]


def test_lookup_falls_back_to_a_generic_name_when_ancestors_fail():
    fixture = JellyfinFixture()

    def handler(request):
        if request.url.path.endswith("/Ancestors"):
            return httpx.Response(500)
        return fixture(request)

    client = JellyfinClient(transport=httpx.MockTransport(handler))
    matches, incomplete = lookup(client, detail(tmdb_id=55, title="Fixture Saga Film", imdb_id="tt0000055"))
    assert [(item.item_id, item.library) for item in matches] == [(NESTED_MOVIE_ID, "Jellyfin")]
    assert incomplete is False


def test_lookup_ignores_candidate_ids_that_are_not_guids_and_asks_for_provider_ids():
    fixture, client = make()
    matches, _ = lookup(client, detail(title="Unrelated Search"), candidates=["../Users", "A" * 32, MOVIE_ID])
    assert [item.item_id for item in matches] == [MOVIE_ID]
    paths = [path for _, path, _ in fixture.calls]
    assert not any(".." in path or "Users" in path or "A" * 32 in path for path in paths)
    assert ("GET", f"/Items/{MOVIE_ID}") in [call[:2] for call in fixture.calls]
    for _, path, params in fixture.calls:
        if path == "/Items" or path == f"/Items/{MOVIE_ID}":
            assert params["Fields"] == "ProviderIds,ParentId" and params["userId"] == USER_ID


def test_lookup_reraises_a_revoked_token():
    fixture, client = make()
    fixture.revoked = True
    with pytest.raises(JellyfinUnauthorized):
        lookup(client, detail())


def cast(client, native_player=False, item_id=MOVIE_ID):
    return client.cast_stream(ORIGIN, DEVICE, SecretStr(TOKEN), USER_ID, item_id, native_player, ProviderBudget())


def test_direct_play_source_gives_seekable_stream():
    fixture, client = make()
    stream = cast(client)
    assert isinstance(stream, JellyfinStream)
    assert stream.mime == "video/mp4"
    assert stream.url == f"{ORIGIN}/Videos/{MOVIE_ID}/stream?static=true&mediaSourceId={MOVIE_ID}"
    assert TOKEN not in stream.url and TOKEN not in repr(stream)
    assert stream.params() == {}
    assert f'Token="{TOKEN}"' in stream.headers()["Authorization"]
    sent = [call for call in fixture.calls if call[0] == "POST"][-1]
    assert sent[1] == f"/Items/{MOVIE_ID}/PlaybackInfo"


def test_high_bitrate_file_with_default_subtitles_still_plays_directly():
    fixture, client = make()
    fixture.bitrate = 40_000_000
    fixture.default_subtitle = True
    assert isinstance(cast(client), JellyfinStream)
    body = fixture.playback_bodies[-1]
    assert body["MaxStreamingBitrate"] == 200_000_000
    assert body["SubtitleStreamIndex"] == -1
    profile = body["DeviceProfile"]
    assert profile["MaxStreamingBitrate"] == profile["MaxStaticBitrate"] == 200_000_000
    cast(client, native_player=True)
    assert "mkv" not in {entry["Container"] for entry in CAST_PROFILE["DirectPlayProfiles"]}
    assert "mkv" in {entry["Container"] for entry in fixture.playback_bodies[-1]["DeviceProfile"]["DirectPlayProfiles"]}


def test_mkv_only_direct_for_native_player():
    fixture, client = make()
    fixture.container = "mkv"
    converted = cast(client, native_player=False)
    assert isinstance(converted, JellyfinHls)
    stream = cast(client, native_player=True)
    assert isinstance(stream, JellyfinStream) and stream.mime == "video/x-matroska"


def test_conversion_strips_api_key_from_master_url():
    fixture, client = make()
    fixture.direct_play = False
    hls = cast(client)
    assert isinstance(hls, JellyfinHls)
    assert hls.url.startswith(f"{ORIGIN}/videos/{MOVIE_ID}/master.m3u8?")
    lowered = hls.url.lower()
    assert "apikey" not in lowered and "api_key" not in lowered and TOKEN not in hls.url
    assert f"PlaySessionId={PLAY_SESSION_ID}" in hls.url
    assert hls.play_session_id == PLAY_SESSION_ID
    assert TOKEN not in repr(hls)
    assert f'Token="{TOKEN}"' in hls.headers()["Authorization"]


def test_conversion_without_permission_is_denied():
    fixture, client = make()
    fixture.direct_play = False
    fixture.transcoding_allowed = False
    with pytest.raises(JellyfinTranscodingDenied):
        cast(client)


def test_conversion_url_to_another_host_is_refused():
    fixture = JellyfinFixture()
    fixture.direct_play = False

    def handler(request):
        reply = fixture(request)
        data = reply.json()
        data["MediaSources"][0]["TranscodingUrl"] = "http://203.0.113.7/videos/x/master.m3u8?ApiKey=1"
        return httpx.Response(200, json=data)

    client = JellyfinClient(transport=httpx.MockTransport(handler))
    with pytest.raises(JellyfinUnavailable):
        cast(client)


def test_no_usable_source_is_unsupported():
    def handler(request):
        return httpx.Response(200, json={"MediaSources": [], "PlaySessionId": PLAY_SESSION_ID})

    client = JellyfinClient(transport=httpx.MockTransport(handler))
    with pytest.raises(JellyfinCastUnsupported):
        cast(client)


def test_cast_rejects_malformed_item_id():
    fixture, client = make()
    with pytest.raises(JellyfinUnavailable):
        cast(client, item_id="../Users")
    assert not fixture.calls


def test_stop_encoding_sends_session_and_swallows_errors(caplog):
    fixture, client = make()
    caplog.set_level(logging.DEBUG)
    client.stop_encoding(ORIGIN, DEVICE, SecretStr(TOKEN), PLAY_SESSION_ID)
    deletes = [call for call in fixture.calls if call[0] == "DELETE"]
    assert deletes == [("DELETE", "/Videos/ActiveEncodings", {"deviceId": DEVICE, "playSessionId": PLAY_SESSION_ID})]
    client = JellyfinClient(transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    client.stop_encoding(ORIGIN, DEVICE, SecretStr(TOKEN), PLAY_SESSION_ID)
    assert TOKEN not in caplog.text


def test_stop_encoding_has_its_own_five_second_budget(monkeypatch):
    fixture, client = make()
    seen = []
    original = client._json

    def spy(*args, **kwargs):
        seen.append(args[4].deadline - monotonic())
        return original(*args, **kwargs)

    monkeypatch.setattr(client, "_json", spy)
    client.stop_encoding(ORIGIN, DEVICE, SecretStr(TOKEN), PLAY_SESSION_ID)
    assert 4 < seen[0] <= 5


def test_stop_encoding_gives_up_when_its_budget_is_spent(monkeypatch):
    monkeypatch.setattr("family_cinema.providers.jellyfin.STOP_SECONDS", -1)
    fixture, client = make()
    client.stop_encoding(ORIGIN, DEVICE, SecretStr(TOKEN), PLAY_SESSION_ID)
    assert fixture.calls == []
