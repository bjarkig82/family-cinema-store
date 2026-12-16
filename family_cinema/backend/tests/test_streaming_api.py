import asyncio
from datetime import timedelta
import json

from fastapi.testclient import TestClient
from ingress_identity import VIEWER_ID, identity_headers, ingress_client
import httpx
import pytest
from sqlalchemy import event

from family_cinema.ha import HACommandUncertain, HAError
from family_cinema.main import create_app
from family_cinema.settings import PublicSettings, SettingsPatch, StreamingPreferences, patch_public_settings
from family_cinema.streaming import supported_services
from test_availability import Clock, Feed, MOVIE
from test_state_transfer import apply, dump, pair


SUPERVISOR = ("172.30.32.2", 12345)
HEADERS = {"X-Family-Cinema-Streaming": "1"}
SETTINGS = "/api/settings/streaming"
OPTIONS = "/api/streaming/options"
LAUNCH = "/api/streaming/launch"
LINK = "/api/streaming/netflix-link"
MOVIE_IS = {**MOVIE, "region": "IS"}
RECEIVER = {"receiver_id": "media_player.fixture", "registry_id": "synthetic"}
NETFLIX = {**MOVIE_IS, "provider_id": 8}
TARGET = {**NETFLIX, **RECEIVER, "launch_kind": "app"}


class FixtureHA:
    def __init__(self):
        self.commands = []
        self.on_dispatch = None
        self.uncertain = False

    async def list_streaming_receivers(self):
        return [{"entity_id": RECEIVER["receiver_id"], "registry_id": RECEIVER["registry_id"],
                 "name": "Fixture", "state": "on", "platform": "androidtv_remote", "can_launch": True}]

    async def launch_streaming(self, entity, registry, target, *, before_send):
        if (entity, registry) != tuple(RECEIVER.values()):
            raise HAError("Receiver changed")
        if self.on_dispatch:
            self.on_dispatch()
        await asyncio.to_thread(before_send)
        self.commands.append(target)
        if self.uncertain:
            raise HACommandUncertain("Fixture uncertain")


@pytest.fixture
def household(settings):
    clock, ha, feed = Clock(), FixtureHA(), Feed()
    feed.data["results"]["IS"]["flatrate"] = [
        {"provider_id": 8, "provider_name": "Netflix"},
        {"provider_id": 9, "provider_name": "Amazon Prime Video"},
        {"provider_id": 9999, "provider_name": "Fixture Channel"},
    ]
    settings = settings.model_copy(update={"ingress_only": True, "supervisor_token": None})
    app = create_app(settings, tmdb_transport=httpx.MockTransport(feed), availability_clock=clock, ha_adapter=ha)
    with ingress_client(app, client=SUPERVISOR) as client:
        assert client.patch("/api/settings", json={"region": "IS"}).is_success
        assert client.put("/api/settings/provider-keys/tmdb", json={"key": "fixture-token"}).is_success
        yield client, clock, ha, feed


def refresh(client):
    assert client.post("/api/availability/refresh", json=MOVIE_IS).is_success


def test_exact_offers_and_advisory_preferences(household):
    client, _, ha, feed = household
    assert client.get(OPTIONS, params=MOVIE_IS).json()["choices"] == []
    assert not feed.paths
    refresh(client)
    changed = client.put(SETTINGS, json={"enabled_services": ["netflix"]}, headers=HEADERS)
    assert changed.json()["enabled_services"] == ["netflix"]
    assert client.get(SETTINGS).json() == changed.json()
    choices = {item["provider_id"]: item for item in client.get(OPTIONS, params=MOVIE_IS).json()["choices"]}
    assert choices[8]["configured"] and choices[8]["launch_kind"] == "app"
    assert not choices[9]["configured"] and choices[9]["launch_kind"] == "app"
    assert choices[9999]["launch_kind"] is None
    assert client.get("/api/streaming/receivers").json()[0]["registry_id"] == "synthetic"
    launched = client.post(LAUNCH, json={**TARGET, "provider_id": 9}, headers=HEADERS)
    assert launched.json() == {"status": "requested", "launch_kind": "app"}
    assert ha.commands[-1].media_id == "https://app.primevideo.com"
    for change in ({"provider_id": 9999}, {"id": 12}, {"region": "GB"}, {"registry_id": "new"}):
        assert client.post(LAUNCH, json={**TARGET, **change}, headers=HEADERS).status_code == 409
    assert len(ha.commands) == 1 and len(feed.paths) == 1


def test_regular_user_can_launch_on_a_shared_receiver_but_cannot_change_streaming_settings(household):
    client, _, ha, _ = household
    refresh(client)
    headers = {**HEADERS, **identity_headers(VIEWER_ID, admin=False)}
    options = client.get(OPTIONS, params=MOVIE_IS, headers=headers).json()
    assert options["can_use_receiver"] and not options["can_manage"]
    assert client.put(SETTINGS, json={"enabled_services": ["netflix"]}, headers=headers).status_code == 403
    assert client.get("/api/streaming/receivers", headers=headers).is_success
    assert client.post(LAUNCH, json=TARGET, headers=headers).is_success
    assert len(ha.commands) == 1


def test_verified_link_scope_cleanup_and_uncertain_outcome(household):
    client, clock, ha, _ = household
    refresh(client)
    for link in ("https://example.org/title/123", "https://www.netflix.com/title/123?token=private"):
        reply = client.put(LINK, headers=HEADERS, json={**NETFLIX, "url": link})
        assert reply.status_code == 422 and "private" not in reply.text
    link = "https://www.netflix.com/title/12345"
    assert client.put(LINK, headers=HEADERS, json={**NETFLIX, "url": link + "?trkid=7"}).status_code == 204
    choice = client.get(OPTIONS, params=MOVIE_IS).json()["choices"][0]
    assert choice["title_url"] == link and choice["launch_kind"] == "title"
    version = choice["title_version"]
    assert len(version) == 64
    assert client.get(SETTINGS).json()["saved_links"] == [{**MOVIE_IS, "url": link}]
    assert client.post(LAUNCH, json=TARGET, headers=HEADERS).status_code == 409
    ha.uncertain = True
    selected = {**TARGET, "launch_kind": "title", "title_version": version}
    assert client.post(LAUNCH, json={**selected, "title_version": "a"*64}, headers=HEADERS).status_code == 409
    assert client.post(LAUNCH, json={**TARGET, "launch_kind": "title"}, headers=HEADERS).status_code == 409
    response = client.post(LAUNCH, json=selected, headers=HEADERS)
    assert response.status_code == 502
    assert [command.media_id for command in ha.commands] == [link + "?source=30"]
    clock.now += timedelta(days=2)
    assert client.get(OPTIONS, params=MOVIE_IS).json()["choices"] == []
    assert client.post(LAUNCH, json=selected, headers=HEADERS).status_code == 409
    assert client.request("DELETE", LINK, headers=HEADERS, json=MOVIE_IS).status_code == 204
    assert client.get(SETTINGS).json()["saved_links"] == []


def test_region_rechecked_after_device_lookup(household):
    client, _, ha, _ = household
    refresh(client)
    def switch_region():
        with client.app.state.session_factory() as session:
            patch_public_settings(session, SettingsPatch(region="GB"))
    ha.on_dispatch = switch_region
    assert client.post(LAUNCH, json=TARGET, headers=HEADERS).status_code == 409
    assert ha.commands == []


def test_both_launch_offer_reads_run_off_the_http_event_loop(household, monkeypatch):
    from family_cinema.api import streaming
    from test_ha_streaming import REGISTRY, TV, StreamingFixture

    client, _, _, _ = household
    refresh(client)
    fixture = StreamingFixture()
    client.app.state.playback_service.ha = fixture.adapter()
    selected = streaming._selected
    checks = []

    def observe(*args):
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        checks.append(True)
        return selected(*args)

    monkeypatch.setattr(streaming, "_selected", observe)
    response = client.post(LAUNCH, json={**TARGET, "receiver_id": TV, "registry_id": REGISTRY}, headers=HEADERS)
    assert response.status_code == 200
    assert len(checks) == 2 and len(fixture.posts()) == 1


def test_cached_actions_never_select_credentials_and_refuse_removed_provider(household):
    client, _, ha, feed = household
    refresh(client)
    engine = client.app.state.session_factory.kw["bind"]
    reads = []
    def observe(conn, cursor, statement, params, context, many):
        if "provider_keys" in statement and statement.lstrip().upper().startswith("SELECT"):
            reads.append(statement)
    event.listen(engine, "before_cursor_execute", observe)
    try:
        assert client.get(OPTIONS, params=MOVIE_IS).json()["choices"]
        assert client.post(LAUNCH, json=TARGET, headers=HEADERS).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert reads and all("provider_keys.key" not in sql for sql in reads)
    assert client.put("/api/settings/provider-keys/tmdb", json={"key": ""}).is_success
    assert client.post(LAUNCH, json=TARGET, headers=HEADERS).status_code == 409
    assert len(ha.commands) == len(feed.paths) == 1


def test_validation_permissions_and_no_generic_settings_bypass(household, settings):
    client, _, ha, _ = household
    for services in (["netflix", "netflix"], ["invented"], "netflix"):
        assert client.put(SETTINGS, json={"enabled_services": services}, headers=HEADERS).status_code == 422
    assert client.patch("/api/settings", json={"streaming": {"enabled_services": ["netflix"]}}).status_code == 422
    assert client.put(SETTINGS, json={"enabled_services": []}).status_code == 403
    assert client.post(LAUNCH + "?to=other", json=TARGET, headers=HEADERS).status_code == 400
    assert client.post(LAUNCH, json={**TARGET, "url": "https://example.org"}, headers=HEADERS).status_code == 422
    assert client.post(LAUNCH, content=b"x"*4097, headers={**HEADERS, "Content-Type": "application/json"}).status_code == 413
    assert client.put(SETTINGS, content=b'{"enabled_services":[],"enabled_services":[]}',
                      headers={**HEADERS, "Content-Type": "application/json"}).status_code == 422
    assert client.get(SETTINGS).json()["enabled_services"] == [] and not ha.commands
    with TestClient(create_app(settings)) as direct:
        assert direct.post(LAUNCH, json=TARGET, headers={**HEADERS, "X-Forwarded-For": SUPERVISOR[0]}).status_code == 403
        assert direct.get("/api/streaming/receivers").status_code == 403


def test_transfer_backward_compatibility_and_persisted_size(pair):
    from family_cinema.settings import SettingRecord
    source, destination, settings = pair
    empty = dump(source, settings)
    assert "streaming" not in json.loads(empty)["state"]["settings"]
    assert apply(destination, settings, empty, True)["reauthorization"] == []
    ids = [service.id for service in supported_services()]
    links = {f"IS:movie:{2**31-1-i}": str(1234567890123456+i) for i in range(100)}
    public = PublicSettings(streaming=StreamingPreferences(enabled_services=ids, netflix_titles=links))
    assert len(public.model_dump_json().encode()) < 8192
    with source() as session:
        session.add(SettingRecord(name="public", value=public.model_dump_json()))
        session.commit()
    changed = dump(source, settings)
    assert json.loads(changed)["state"]["settings"]["streaming"] == public.streaming.model_dump()
    apply(destination, settings, changed)
    assert dump(destination, settings) == changed
