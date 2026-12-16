import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx
import pytest

from family_cinema.ha import HAAdapter, HAError, ContentProof

CAST = 'media_player.screen'
OTHER = 'media_player.other'
DISABLED = 'media_player.disabled'
MEDIA = 'media-source://media_source/local/family_cinema/' + 'a'*32 + '.mp4'
FEATURES = 512 | 131072 | 1 | 2 | 4096 | 16384
MP4 = b'\x00\x00\x00\x18ftypisom\x00\x00\x00\x00isommp42'
CONTENT = ContentProof(len(MP4), hashlib.sha256(MP4).hexdigest())


def state(entity=CAST, status='idle', content=None, **attrs):
    stamp = datetime.now(UTC).isoformat()
    if 'media_position' in attrs:
        attrs.setdefault('media_position_updated_at', stamp)
    return {'entity_id': entity, 'state': status, 'last_updated': stamp,
            'attributes': {'friendly_name': 'Cinema', 'supported_features': FEATURES,
                           'media_content_id': content, **attrs}}


class HAFixture:
    def __init__(self):
        self.calls = []
        self.commands = []
        self.states = [state(), state(OTHER), state(DISABLED)]
        self.rows = [{'entity_id': CAST, 'platform': 'cast', 'id':'cast-registry', 'disabled_by':None},
                     {'entity_id': OTHER, 'platform':'other', 'id':'other-registry', 'disabled_by':None},
                     {'entity_id': DISABLED, 'platform':'cast', 'id':'disabled-registry', 'disabled_by':'user'}]
        self.media = MEDIA
        self.mime = 'video/mp4'
        self.browse = True
        self.connections = 0
        self.events = []
        self.body = MP4
        self.read_status = 200
        self.media_reads = []
        self.core_port = 8123
        self.tls_hostname = None
        self.core_config = {'internal_url':'http://ha.test:8123'}
        self.http_config = {'active_config_type': 'stable', 'stable': {'server_port': self.core_port}}

    def http(self, request):
        if request.url.host == 'homeassistant':
            assert request.url.scheme == ('https' if self.tls_hostname else 'http')
            assert (request.url.port or (443 if self.tls_hostname else 80)) == self.core_port
            assert request.extensions.get('sni_hostname') == self.tls_hostname
            assert request.method == 'GET' and request.url.path == '/media/local/' + self.media.split('/local/',1)[1]
            assert 'Authorization' not in request.headers
            assert request.url.params == httpx.QueryParams({'authSig':'signed-fixture'})
            self.media_reads.append(request.url.path)
            return httpx.Response(self.read_status,content=self.body,headers={'content-type':self.mime})
        assert request.url.host == 'supervisor'
        assert request.headers['Authorization'] == 'Bearer fixture-token'
        self.calls.append((request.method, request.url.path, json.loads(request.content) if request.content else None))
        if request.url.path == '/core/api/states':
            return httpx.Response(200, json=self.states)
        if request.url.path == '/core/api/config':
            return httpx.Response(200, json=self.core_config)
        if request.url.path.startswith('/core/api/services/media_player/'):
            return httpx.Response(200, json=[])
        raise AssertionError(request.url.path)

    @asynccontextmanager
    async def ws(self, url):
        assert url == 'ws://supervisor/core/websocket'
        self.connections += 1
        fixture = self
        class Socket:
            queue = [{'type':'auth_required'}]
            async def send(self, message):
                cmd = json.loads(message)
                fixture.commands.append(cmd)
                if cmd['type'] == 'auth':
                    assert cmd['access_token'] == 'fixture-token'
                    self.queue.append({'type':'auth_ok'})
                    return
                if cmd['type'] == 'config/entity_registry/list':
                    result = fixture.rows
                elif cmd['type'] == 'media_player/browse_media':
                    result = {'children': [{'media_content_id':fixture.media, 'media_content_type':fixture.mime,
                                            'can_play':True}] if fixture.browse else []}
                elif cmd['type'] == 'media_source/resolve_media':
                    result = {'url':'/media/local/' + fixture.media.split('/local/',1)[1] + '?authSig=secret',
                              'mime_type': fixture.mime}
                elif cmd['type'] == 'http/config':
                    if fixture.http_config is None:
                        self.queue.append({'id': cmd['id'], 'type': 'result', 'success': False,
                                           'error': {'code': 'unknown_command'}})
                        return
                    result = fixture.http_config
                elif cmd['type'] == 'auth/sign_path':
                    assert cmd['expires']==30 and cmd['path']=='/media/local/'+fixture.media.split('/local/',1)[1]
                    result={'path':cmd['path']+'?authSig=signed-fixture'}
                elif cmd['type'] == 'subscribe_events':
                    result = None
                else:
                    raise AssertionError(cmd)
                self.queue.append({'id':cmd['id'], 'type':'result', 'success':True, 'result':result})
                if cmd['type']=='subscribe_events':
                    self.queue.extend(fixture.events)
            async def recv(self):
                if self.queue:
                    return json.dumps(self.queue.pop(0))
                raise OSError('fixture disconnect')
        yield Socket()

    def adapter(self, **kwargs):
        return HAAdapter('fixture-token', transport=httpx.MockTransport(self.http), websocket_connect=self.ws,
                         reconnect_delay=0, **kwargs)


@pytest.mark.parametrize('core_port', [80, 8123])
def test_registry_filters_cast_and_only_supported_actions_sent(core_port):
    async def run():
        fake = HAFixture()
        fake.core_port = core_port
        fake.http_config['stable']['server_port'] = core_port
        ha = fake.adapter()
        receivers = await ha.list_receivers()
        assert [r.entity_id for r in receivers] == [CAST]
        await ha.play_media(CAST, MEDIA, 'video/mp4',content=CONTENT)
        assert fake.calls[-1] == ('POST','/core/api/services/media_player/play_media',
            {'entity_id':CAST, 'media_content_id':MEDIA, 'media_content_type':'video/mp4'})
        for receiver, media, mime in [(OTHER,MEDIA,'video/mp4'), (CAST,'http://anything.test/x','video/mp4'),
                                       (CAST,MEDIA,'video/x-matroska')]:
            with pytest.raises(HAError):
                await ha.play_media(receiver, media, mime,content=CONTENT)
        with pytest.raises(HAError):
            await ha.control(CAST, 'turn_off')
        fake.states[0] = state(status='unavailable')
        with pytest.raises(HAError):
            await ha.play_media(CAST, MEDIA, 'video/mp4',content=CONTENT)
        assert len([c for c in fake.calls if c[0]=='POST']) == 1
    asyncio.run(run())


@pytest.mark.parametrize(('listener', 'message'), [
    ({}, 'port unavailable'),
    ({'server_port': '80'}, 'port unavailable'),
    ({'server_port': 65536}, 'port unavailable'),
    ({'server_port': 8123, 'ssl_certificate': '/ssl/fullchain.pem'}, 'Core TLS hostname'),
])
def test_unusable_core_listener_blocks_managed_media_read(listener, message):
    fake = HAFixture()
    fake.http_config['stable'] = listener
    with pytest.raises(HAError, match=message):
        asyncio.run(fake.adapter().play_media(CAST, MEDIA, 'video/mp4', content=CONTENT))
    assert not fake.media_reads
    assert not any(method == 'POST' for method, _, _ in fake.calls)


@pytest.mark.parametrize(('active', 'port'), [
    ('pending', 80), ('default', 80), ('default_legacy_port', 8123), (None, 8123),
])
def test_media_proof_uses_the_active_core_listener_or_legacy_port(active, port):
    fake = HAFixture()
    fake.core_port = port
    fake.http_config = None if active is None else {
        'active_config_type': active,
        'stable': {'server_port': 8123},
        'pending': {'server_port': 80},
        'default': {'server_port': 80},
    }
    asyncio.run(fake.adapter().play_media(CAST, MEDIA, 'video/mp4', content=CONTENT))
    assert len(fake.media_reads) == 1


@pytest.mark.parametrize(('internal_url', 'override', 'expected'), [
    ('https://ha.test:443', None, 'ha.test'),
    ('http://ha.test', None, 'external.test'),
    ('https://reverse-proxy.test', 'Core.Example.Test', 'core.example.test'),
])
def test_https_media_proof_connects_only_to_core_and_verifies_the_certificate_name(internal_url, override, expected):
    fake = HAFixture()
    fake.core_port = 443
    fake.tls_hostname = expected
    fake.core_config = {'internal_url': internal_url, 'external_url': 'https://external.test'}
    fake.http_config['stable'] = {'server_port': 443, 'ssl_certificate': '/ssl/fullchain.pem'}
    asyncio.run(fake.adapter(core_tls_hostname=override).play_media(CAST, MEDIA, 'video/mp4', content=CONTENT))
    assert len(fake.media_reads) == 1
    assert fake.calls[-1][1] == '/core/api/services/media_player/play_media'


def test_core_https_connection_error_never_retries_in_plain_http_or_starts_cast():
    fake = HAFixture()
    fake.core_port = 443
    fake.tls_hostname = 'ha.test'
    fake.core_config = {'internal_url': 'https://ha.test'}
    fake.http_config['stable'] = {'server_port': 443, 'ssl_certificate': '/ssl/fullchain.pem'}
    original_http = fake.http

    def failing_tls(request):
        response = original_http(request)
        if request.url.host == 'homeassistant':
            raise httpx.ConnectError('certificate mismatch', request=request)
        return response

    fake.http = failing_tls
    with pytest.raises(HAError, match='verify the Home Assistant Core HTTPS connection'):
        asyncio.run(fake.adapter().play_media(CAST, MEDIA, 'video/mp4', content=CONTENT))
    assert len(fake.media_reads) == 1
    assert not any(method == 'POST' for method, _, _ in fake.calls)


def test_media_verification_and_seek_bounds():
    async def run():
        fake = HAFixture()
        ha = fake.adapter()
        fake.browse = False
        with pytest.raises(HAError):
            await ha.play_media(CAST, MEDIA, 'video/mp4',content=CONTENT)
        fake.browse = True
        fake.mime = 'video/webm'
        with pytest.raises(HAError):
            await ha.play_media(CAST, MEDIA, 'video/mp4',content=CONTENT)
        fake.mime = 'video/mp4'
        fake.states[0] = state(status='playing', content=MEDIA, media_duration=60)
        for position in (-1, 61, float('inf'), None):
            with pytest.raises(HAError):
                await ha.control(CAST, 'seek', position)
        await ha.control(CAST, 'seek', 25)
        assert fake.calls[-1] == ('POST','/core/api/services/media_player/media_seek',
                                 {'entity_id':CAST,'seek_position':25})
        fake.states[0] = state(status='playing',content=MEDIA,supported_features=512)
        with pytest.raises(HAError):
            await ha.control(CAST,'pause')
    asyncio.run(run())


def test_event_disconnect_reconnect_and_exact_cast_filter():
    async def run():
        fake = HAFixture()
        def event(entity):
            return {'id':2, 'type':'event', 'event': {'event_type':'state_changed',
                'data': {'entity_id':entity,'new_state':state(entity,status='playing',content=MEDIA)}}}
        fake.events = [event(OTHER),event(CAST)]
        stream = fake.adapter().events()
        try:
            first = await anext(stream)
            assert first.entity_id == CAST and first.media_id == MEDIA
            assert (await anext(stream)).entity_id is None  # lost stream marker
            assert (await anext(stream)).entity_id == CAST
            assert fake.connections >= 2
        finally:
            await stream.aclose()
    asyncio.run(run())


def test_receiver_identity_changes_and_unconfigured_origin_refused():
    async def run():
        fake=HAFixture()
        original=fake.http
        def unconfigured(request):
            if request.url.path=='/core/api/config':
                return httpx.Response(200,json={})
            return original(request)
        ha=HAAdapter('fixture-token',transport=httpx.MockTransport(unconfigured),websocket_connect=fake.ws)
        with pytest.raises(HAError,match='URL'):
            await ha.play_media(CAST,MEDIA,'video/mp4',content=CONTENT)
        assert not [c for c in fake.calls if c[0]=='POST']
    asyncio.run(run())


def test_websocket_connection_policy_never_follows_redirects():
    # Offline policy inspection: no connection, server, or redirect target.
    from websockets.datastructures import Headers
    from websockets.exceptions import InvalidStatus
    from websockets.http11 import Response
    from family_cinema.ha import SupervisorWebSocketConnect, WS
    connector = SupervisorWebSocketConnect(WS,proxy=None)
    response = Response(307,'Temporary Redirect',Headers({'Location':'/core/websocket'}))
    rejected = InvalidStatus(response)
    assert connector.process_redirect(rejected) is rejected


def test_browse_and_resolve_alone_do_not_prove_readable_content():
    async def run():
        fake=HAFixture()
        ha=fake.adapter()
        with pytest.raises(HAError):
            await ha.play_media(CAST,MEDIA,'video/mp4')
        assert not [c for c in fake.calls if c[0]=='POST']
    asyncio.run(run())


def test_signed_content_proof_requires_exact_bytes_and_readability(caplog):
    async def run():
        fake=HAFixture()
        ha=fake.adapter()
        for status, body in [(403,MP4),(200,b'x'*len(MP4)),(200,MP4[:-1]),(200,MP4+b'x'),(302,MP4)]:
            fake.read_status=status
            fake.body=body
            with pytest.raises(HAError):
                await ha.play_media(CAST,MEDIA,'video/mp4',content=CONTENT)
        assert len(fake.media_reads)==5 and not [c for c in fake.calls if c[0]=='POST']
        fake.read_status=200
        fake.body=MP4
        await ha.play_media(CAST,MEDIA,'video/mp4',content=CONTENT)
        assert fake.calls[-1][1]=='/core/api/services/media_player/play_media'
        assert len(fake.media_reads)==6
    with caplog.at_level('DEBUG'):
        asyncio.run(run())
    assert 'signed-fixture' not in caplog.text and 'fixture-token' not in caplog.text


def test_media_verification_grant_is_exact_and_single_use():
    async def run():
        fake=HAFixture()
        ha=fake.adapter()
        proof=await ha.verify_media(CAST,MEDIA,'video/mp4',content=CONTENT)
        await ha.play_media(CAST,MEDIA,'video/mp4',content=CONTENT,verification=proof)
        with pytest.raises(HAError):
            await ha.play_media(CAST,MEDIA,'video/mp4',content=CONTENT,verification=proof)
        assert len([c for c in fake.calls if c[0]=='POST'])==1
        assert len(fake.media_reads)==1
    asyncio.run(run())


@pytest.mark.parametrize('change',['unavailable','playing','replacement'])
def test_direct_cast_rechecks_receiver_after_proof(change):
    async def run():
        fake=HAFixture()
        ha=fake.adapter()
        original=ha.verify_media
        async def verify(*args,**kwargs):
            proof=await original(*args,**kwargs)
            if change=='replacement':
                fake.rows[0]['id']='new-cast-registry'
            else:
                fake.states[0]=state(status=change)
            return proof
        ha.verify_media=verify
        with pytest.raises(HAError):
            await ha.play_media(CAST,MEDIA,'video/mp4',content=CONTENT)
        assert not [c for c in fake.calls if c[0]=='POST']
    asyncio.run(run())


def test_independent_receiver_proofs_remain_valid():
    async def run():
        fake=HAFixture()
        fake.rows[1].update(platform='cast',id='second-registry')
        ha=fake.adapter()
        first=await ha.verify_media(CAST,MEDIA,'video/mp4',content=CONTENT)
        second=await ha.verify_media(OTHER,MEDIA,'video/mp4',content=CONTENT)
        await ha.play_media(CAST,MEDIA,'video/mp4',content=CONTENT,verification=first)
        await ha.play_media(OTHER,MEDIA,'video/mp4',content=CONTENT,verification=second)
        assert len([c for c in fake.calls if c[0]=='POST'])==2
    asyncio.run(run())

def test_final_play_state_read_requires_same_registry_before_dispatch():
    async def run():
        fixture = HAFixture()
        adapter = fixture.adapter()
        grant = await adapter.verify_media(CAST, MEDIA, 'video/mp4', content=CONTENT)
        read = adapter._rest

        async def reassign_during_read(method, path, payload=None):
            if method == "GET" and path == "states":
                fixture.rows[0]["id"] = "replacement-registry"
                fixture.states[0] = state(status="idle")
            return await read(method, path, payload)

        adapter._rest = reassign_during_read
        with pytest.raises(HAError, match="identity changed"):
            await adapter.play_media(CAST, MEDIA, "video/mp4", content=CONTENT,
                                     expected_registry="cast-registry", verification=grant)
        assert not [call for call in fixture.calls if call[0] == "POST"]
    asyncio.run(run())



def test_volume_requires_current_capability_identity_and_finite_level():
    async def run():
        fake = HAFixture()
        ha = fake.adapter()
        fake.states[0] = state(status='playing', content=MEDIA, supported_features=FEATURES | 4)
        identity = dict(expected_registry='cast-registry', expected_media=MEDIA)
        with pytest.raises(HAError):
            await ha.control(CAST, 'volume', 0.3)
        for level in (None, -0.1, 1.1, float('inf'), float('nan'), True):
            with pytest.raises(HAError):
                await ha.control(CAST, 'volume', level, **identity)
        with pytest.raises(HAError):
            await ha.control(CAST, 'volume', 0.3, expected_registry='different', expected_media=MEDIA)
        with pytest.raises(HAError):
            await ha.control(CAST, 'volume', 0.3, expected_registry='cast-registry', expected_media=MEDIA.replace('/aa', '/bb'))
        fake.states[0] = state(status='playing', content=MEDIA, supported_features=FEATURES)
        with pytest.raises(HAError):
            await ha.control(CAST, 'volume', 0.3, **identity)
        assert not [call for call in fake.calls if call[0] == 'POST']
        fake.states[0] = state(status='paused', content=MEDIA, supported_features=FEATURES | 4)
        await ha.control(CAST, 'volume', 0.3, **identity)
        assert fake.calls[-1] == ('POST', '/core/api/services/media_player/volume_set',
                                  {'entity_id': CAST, 'volume_level': 0.3})
    asyncio.run(run())
