"""Narrow backend-only Home Assistant Supervisor Core adapter."""
import asyncio
import hashlib
import json
import logging
import math
import re
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from ipaddress import ip_address
from urllib.parse import parse_qsl, quote, unquote, urlsplit

import httpx
from pydantic import SecretStr

from .ha_streaming import ENTITY, StreamingReceiver, registered_players, registered_video_states
from .ha_transport import (HACommandUncertain, HAError, REST_TIMEOUT, WS, WS_SEND_TIMEOUT,
                           SupervisorWebSocketConnect, discovery_deadline, supervisor_websocket)
from .models import Receiver
from .remote_media import PlexRelayMedia, RelayHlsMedia, RelayPlaylistMedia, RemoteCastIdentity, RemoteMedia
from .storage import SELECTION_PATH
from .streaming import LaunchTarget, valid_target

REST = 'http://supervisor/core/api/'
CORE_MEDIA_HOST = 'homeassistant'
LEGACY_CORE_MEDIA_PORT = 8123
UNSUPPORTED_COMMAND = object()
DNS_NAME = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', re.ASCII)
MAX_PROOF_BYTES = 128*1024**3
PROOF_TIMEOUT = 120
PROOF_CHUNK = 1024**2
# Only generated, completed library filenames and supported local selections.
MEDIA = re.compile(r'^media-source://media_source/local/' + SELECTION_PATH + r'/[0-9a-f]{32}\.(mp4|webm)$')
MIMES = {'mp4': 'video/mp4', 'webm': 'video/webm'}
FEATURES = {'play_media': 512, 'pause': 1, 'seek': 2, 'stop': 4096, 'play': 16384, 'volume': 4, 'mute': 8}
OFFLINE = {'unavailable', 'unknown', 'standby'}
ACTIVE_STATES = {'playing', 'paused', 'buffering'}
READY_STATES = {'idle', 'off', 'on'}
CAST_STOP_TIMEOUT = 5


def number(value):
    try:
        if type(value) in (int, float) and math.isfinite(value) and value >= 0:
            return float(value)
    except OverflowError:
        pass
    return None


def timestamp(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(UTC) if stamp.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def origin(value):
    try:
        url = urlsplit(value)
        if url.scheme in ('http', 'https') and url.hostname and not url.username and not url.password:
            return f'{url.scheme}://{url.netloc}'
    except (ValueError, TypeError, AttributeError):
        pass
    return None


def local_path(media_id):
    match = MEDIA.fullmatch(media_id) if isinstance(media_id, str) else None
    if not match:
        raise HAError('Unsupported managed media source')
    return '/media/' + media_id.split('media_source/', 1)[1], MIMES[match.group(1)]


@dataclass(frozen=True)
class PlayerState:
    entity_id: str | None
    registry_id: str | None = None
    state: str = 'unknown'
    name: str = ''
    supported_features: int = 0
    media_id: str | None = field(default=None,repr=False)  # private; may contain signed URL
    position: float | None = None
    duration: float | None = None
    updated_at: datetime | None = None
    previous_state: str | None = None
    previous_media_id: str | None = field(default=None,repr=False)
    position_updated_at: datetime | None = None  # HA media_position_updated_at, not last_updated
    media_id_clear: bool = False
    volume: float | None = None
    muted: bool | None = None

    @classmethod
    def from_ha(cls, raw, registry_id):
        if not isinstance(raw, dict) or not isinstance(raw.get('entity_id'), str):
            raise HAError('Invalid Home Assistant media player state')
        attrs = raw.get('attributes')
        attrs = attrs if isinstance(attrs, dict) else {}
        bits = attrs.get('supported_features')
        features = bits if type(bits) is int and bits >= 0 else 0
        entity = raw['entity_id']
        volume = number(attrs.get('volume_level'))
        muted = attrs.get('is_volume_muted')
        return cls(entity, registry_id, raw.get('state') if isinstance(raw.get('state'), str) else 'unknown',
                   attrs.get('friendly_name') if isinstance(attrs.get('friendly_name'), str) else entity,
                   features, attrs.get('media_content_id') if isinstance(attrs.get('media_content_id'), str) else None,
                   number(attrs.get('media_position')), number(attrs.get('media_duration')), timestamp(raw.get('last_updated')),
                   position_updated_at=timestamp(attrs.get('media_position_updated_at')),
                   media_id_clear=attrs.get('media_content_id') is None,
                   volume=volume if volume is not None and volume <= 1 else None,
                   muted=muted if isinstance(muted, bool) else None)

    def receiver(self):
        return Receiver(entity_id=self.entity_id, registry_id=self.registry_id, name=self.name, state=self.state,
                        supported_features=self.supported_features)

    def current_position(self, at: datetime) -> float | None:
        if self.position is None or self.duration is None or not 0 <= self.position <= self.duration or self.duration <= 0:
            return None
        if self.state == 'playing' and self.position_updated_at and self.position_updated_at <= at:
            return min(self.duration, self.position + (at - self.position_updated_at).total_seconds())
        return self.position


@dataclass(frozen=True)
class ContentProof:
    size: int
    sha256: str


@dataclass(frozen=True)
class VerifiedMedia:
    receiver_id: str
    registry_id: str
    media_id: str
    media_type: str
    content: ContentProof
    origins: tuple[str,...]
    issued_at: float


class HAAdapter:
    def __init__(self, token: SecretStr | str | None, *, transport=None,
                 websocket_connect=supervisor_websocket, reconnect_delay=1, core_tls_hostname=None):
        self._token = token.get_secret_value() if isinstance(token, SecretStr) else token
        self._transport = transport
        self._connect = websocket_connect
        self._reconnect_delay = reconnect_delay
        self._core_tls_hostname = core_tls_hostname
        self._verified_media: dict[str,VerifiedMedia] = {}

    def _configured(self):
        if not self._token:
            raise HAError('Home Assistant connection not configured')

    async def _rest(self, method, path, payload=None):
        self._configured()
        try:
            async with asyncio.timeout(REST_TIMEOUT), httpx.AsyncClient(
                transport=self._transport, trust_env=False, follow_redirects=False, timeout=REST_TIMEOUT,
                headers={'Authorization': f'Bearer {self._token}'}
            ) as client:
                response = await client.request(method, REST + path, json=payload)
                response.raise_for_status()
                return await asyncio.to_thread(response.json)
        except (httpx.HTTPError, TimeoutError, ValueError):
            if method == 'POST':
                raise HACommandUncertain('Home Assistant command outcome unknown') from None
            raise HAError('Home Assistant API unavailable') from None

    @staticmethod
    async def _receive(socket, timeout=15):
        raw = await asyncio.wait_for(socket.recv(), timeout)
        # Registry responses can be several MB. Keep small state events on their fast path.
        data = await asyncio.to_thread(json.loads, raw) if len(raw) >= 65536 else json.loads(raw)
        if not isinstance(data, dict):
            raise HAError('Invalid Home Assistant message')
        return data

    @asynccontextmanager
    async def _socket(self):
        self._configured()
        try:
            async with self._connect(WS) as socket:
                if (await self._receive(socket)).get('type') != 'auth_required':
                    raise HAError('Home Assistant authentication unavailable')
                await asyncio.wait_for(socket.send(json.dumps({'type':'auth', 'access_token':self._token})), WS_SEND_TIMEOUT)
                if (await self._receive(socket)).get('type') != 'auth_ok':
                    raise HAError('Home Assistant authentication unavailable')
                yield socket
        except HAError:
            raise
        except Exception:
            raise HAError('Home Assistant WebSocket unavailable') from None

    @classmethod
    async def _command(cls, socket, msg_id, command, *, allow_unsupported=False, **payload):
        await asyncio.wait_for(socket.send(json.dumps({'id':msg_id, 'type':command, **payload})), WS_SEND_TIMEOUT)
        response = await cls._receive(socket)
        if response.get('type') != 'result' or response.get('id') != msg_id:
            raise HAError('Home Assistant request unavailable')
        if response.get('success') is not True:
            error = response.get('error')
            if allow_unsupported and isinstance(error, dict) and error.get('code') == 'unknown_command':
                return UNSUPPORTED_COMMAND
            raise HAError('Home Assistant request unavailable')
        return response.get('result')

    async def network_ipv4(self) -> list[str]:
        """IPv4 addresses of Home Assistant's enabled network adapters, its default adapter first."""
        async with self._socket() as socket:
            result = await self._command(socket, 1, 'network')
        adapters = result.get('adapters') if isinstance(result, dict) else None
        if not isinstance(adapters, list):
            raise HAError('Home Assistant network adapters unavailable')
        enabled = [item for item in adapters if isinstance(item, dict) and item.get('enabled') is True]
        addresses = []
        for item in sorted(enabled, key=lambda adapter: adapter.get('default') is not True):
            for entry in item.get('ipv4') if isinstance(item.get('ipv4'), list) else ():
                try:
                    address = ip_address(entry.get('address')) if isinstance(entry, dict) else None
                except ValueError:
                    continue
                if address is not None and address.version == 4:
                    addresses.append(str(address))
        return addresses

    async def list_users(self) -> list[dict]:
        async with self._socket() as socket:
            result = await self._command(socket, 1, 'config/auth/list')
        if not isinstance(result, list):
            raise HAError('Home Assistant user list unavailable')
        return result

    @classmethod
    async def _registry_entries(cls, socket, platforms):
        result = await cls._command(socket, 1, 'config/entity_registry/list')
        if not isinstance(result, list):
            raise HAError('Home Assistant entity registry unavailable')
        return await asyncio.to_thread(registered_players, result, platforms)

    @classmethod
    async def _registry(cls, socket):
        entries = await cls._registry_entries(socket, ('cast',))
        return {entity: entry[0] for entity, entry in entries.items()}

    @discovery_deadline()
    async def _registered_states(self, platforms):
        async with self._socket() as socket:
            entries = await self._registry_entries(socket, platforms)
        result = await self._rest('GET','states')
        if not isinstance(result,list):
            raise HAError('Home Assistant player states unavailable')
        def players():
            return [(PlayerState.from_ha(raw, identity), platform)
                    for raw, identity, platform in registered_video_states(result, entries)]
        return await asyncio.to_thread(players)

    async def _states(self):
        return [state for state, _ in await self._registered_states(('cast',))]

    async def list_streaming_receivers(self) -> list[StreamingReceiver]:
        players = await self._registered_states(('cast', 'androidtv_remote'))
        receivers = [StreamingReceiver(**state.receiver().model_dump(), platform=platform,
                     can_launch=platform == 'androidtv_remote' and state.state == 'on'
                     and bool(state.supported_features & FEATURES['play_media'])) for state, platform in players]
        return sorted(receivers, key=lambda receiver: receiver.entity_id)

    async def launch_streaming(self, receiver_id: str, registry_id: str, target: LaunchTarget, *,
                               before_send: Callable[[], None] | None = None) -> None:
        if not valid_target(target):
            raise HAError('Unsupported streaming app target')
        receivers = await self.list_streaming_receivers()
        if not any(r.entity_id == receiver_id and r.registry_id == registry_id and r.can_launch for r in receivers):
            raise HAError('Reselect a powered-on Android TV Remote receiver that supports app launches')
        # Recheck identity after the state read, immediately before dispatch by entity ID.
        await self._confirm_registry(receiver_id, registry_id, platform='androidtv_remote')
        if before_send is not None:
            await asyncio.to_thread(before_send)
        result = await self._rest('POST', 'services/media_player/play_media', {
            'entity_id': receiver_id, 'media_content_type': target.media_type, 'media_content_id': target.media_id})
        if not isinstance(result, list):
            raise HACommandUncertain('Home Assistant command outcome unknown')

    async def play_remote_media(self, receiver_id: str, registry_id: str, media: RemoteMedia | PlexRelayMedia | RelayPlaylistMedia | RelayHlsMedia, *,
                                allow_active: bool = False,
                                before_send: Callable[[], None] | None = None) -> datetime:
        """Dispatch one backend-resolved URL without creating a managed session.

        A service acknowledgement only means that Core accepted the request. It
        is not evidence that the receiver fetched, decoded or played the media.
        """
        if not isinstance(media, (RemoteMedia, PlexRelayMedia, RelayPlaylistMedia, RelayHlsMedia)):
            raise HAError('Unsupported remote media target')
        try:
            media.validate()
        except ValueError:
            raise HAError('Unsupported remote media target') from None
        allowed_states = READY_STATES | ACTIVE_STATES if allow_active else READY_STATES
        receiver = await self.receiver_state(receiver_id)
        if receiver.registry_id != registry_id:
            raise HAError('Cast receiver identity changed; select again')
        if receiver.state not in allowed_states:
            raise HAError('Cast receiver is already in use')
        await self._confirm_registry(receiver_id, registry_id)
        if before_send is not None:
            await asyncio.to_thread(before_send)
        latest = await self.receiver_state(receiver_id)
        if latest.registry_id != registry_id:
            raise HAError('Cast receiver identity changed; select again')
        if latest.state not in allowed_states:
            raise HAError('Cast receiver is already in use')
        await self._confirm_registry(receiver_id, registry_id)
        requested_at = datetime.now(UTC)
        result = await self._rest('POST', 'services/media_player/play_media', {
            'entity_id': receiver_id, 'media_content_id': media.url,
            'media_content_type': media.cast_content_type,
        })
        if not isinstance(result, list):
            raise HACommandUncertain('Home Assistant command outcome unknown')
        return requested_at

    async def stop_for_remote_cast(self, receiver_id: str, registry_id: str, *,
                                   before_send: Callable[[], None] | None = None) -> PlayerState | None:
        """Request Stop once and return the rechecked state, or None if already ready."""
        if before_send is not None:
            await asyncio.to_thread(before_send)
        receiver = await self.receiver_state(receiver_id)
        if receiver.registry_id != registry_id:
            raise HAError('Cast receiver identity changed; select again')
        if receiver.state in READY_STATES:
            return None
        if receiver.state not in ACTIVE_STATES or not receiver.supported_features & FEATURES['stop']:
            raise HAError('The selected receiver cannot stop its current playback')
        await self._confirm_registry(receiver_id, registry_id)
        result = await self._rest('POST', 'services/media_player/media_stop', {'entity_id': receiver_id})
        if not isinstance(result, list):
            raise HACommandUncertain('Home Assistant could not confirm the stop command')

        try:
            async with asyncio.timeout(CAST_STOP_TIMEOUT):
                while True:
                    current = await self.receiver_state(receiver_id)
                    if current.registry_id != registry_id:
                        raise HAError('Cast receiver identity changed; select again')
                    if current.state in READY_STATES:
                        return current
                    await asyncio.sleep(0.25)
        except TimeoutError:
            # Some Cast apps acknowledge Stop while continuing to report an active session.
            current = await self.receiver_state(receiver_id)
            if current.registry_id != registry_id:
                raise HAError('Cast receiver identity changed; select again') from None
            if current.state not in READY_STATES | ACTIVE_STATES:
                raise HAError('The receiver did not stop playback. Check the TV before retrying.') from None
            return current

    async def list_receivers(self) -> list[Receiver]:
        return sorted((state.receiver() for state in await self._states() if state.supported_features & 512),
                      key=lambda state:state.entity_id)

    async def receiver_state(self, receiver_id, *, feature=512):
        if not isinstance(receiver_id,str) or not ENTITY.fullmatch(receiver_id):
            raise HAError('Unknown Cast receiver')
        for state in await self._states():
            if state.entity_id == receiver_id:
                if state.state in OFFLINE or (feature and not state.supported_features & feature):
                    raise HAError('Cast receiver unavailable or action unsupported')
                return state
        raise HAError('Unknown Cast receiver')

    async def verified_idle(self, receiver_id, registry_id):
        state = await self.receiver_state(receiver_id)
        if (state.registry_id != registry_id or state.state != "idle" or not state.media_id_clear or
                state.updated_at is None):
            raise HAError("Original receiver has no verified idle state after playback")
        # The state snapshot and registry are separate HA reads. Check both sides
        # of the state read before using it to release a durable pin.
        await self._confirm_registry(receiver_id, registry_id)
        return state

    @discovery_deadline()
    async def _confirm_registry(self, receiver_id, registry_id, platform='cast'):
        async with self._socket() as socket:
            entries = await self._registry_entries(socket, (platform,))
            if entries.get(receiver_id) != (registry_id, platform):
                raise HAError("Original Cast receiver identity changed" if platform == 'cast'
                              else "Streaming receiver identity changed")

    @staticmethod
    def _require_content(content):
        if (not isinstance(content,ContentProof) or type(content.size) is not int or
                not 0 < content.size <= MAX_PROOF_BYTES or not isinstance(content.sha256,str) or
                not re.fullmatch(r'[0-9a-f]{64}',content.sha256)):
            raise HAError('Verified managed file content proof required')

    def _tls_hostname(self, config) -> str:
        hostname = self._core_tls_hostname
        if not hostname:
            for key in ('internal_url', 'external_url'):
                configured = origin(config.get(key))
                if configured and configured.startswith('https://'):
                    hostname = urlsplit(configured).hostname
                    break
        if isinstance(hostname, str):
            hostname = hostname.strip().lower()
            try:
                if '%' not in hostname:
                    return str(ip_address(hostname))
            except ValueError:
                pass
            if len(hostname) <= 253 and DNS_NAME.fullmatch(hostname):
                return hostname
        raise HAError('Configure a Home Assistant HTTPS URL or set the Core TLS hostname in Family Cinema app options')

    async def _core_media_listener(self, socket) -> tuple[int, bool]:
        config = await self._command(socket, 3, 'http/config', allow_unsupported=True)
        if config is UNSUPPORTED_COMMAND:
            # Before http/config, an explicit TLS name also selects HTTPS on
            # the legacy listener. A reverse proxy alone does not imply TLS here.
            return LEGACY_CORE_MEDIA_PORT, bool(self._core_tls_hostname)
        active = config.get('active_config_type') if isinstance(config, dict) else None
        if active == 'default_legacy_port':
            return LEGACY_CORE_MEDIA_PORT, False
        listener = config.get(active) if active in ('stable', 'pending', 'default') else None
        port = listener.get('server_port') if isinstance(listener, dict) else None
        if type(port) is not int or not 1 <= port <= 65535:
            raise HAError('Home Assistant Core HTTP port unavailable')
        return port, bool(listener.get('ssl_certificate'))

    async def _verify_core_content(self, signed, expected_path, media_type, content, core_port, tls_hostname):
        # Signed path comes only from authenticated Core WS, never input or a
        # configured/returned host. Only our exact escaped path and a single
        # short-lived authSig query are accepted. No app bearer credential.
        if not isinstance(signed,str) or len(signed) > 8192:
            raise HAError('Home Assistant did not provide a valid signed media path')
        try:
            value = urlsplit(signed)
            params = parse_qsl(value.query,keep_blank_values=True,strict_parsing=True,max_num_fields=1)
        except ValueError:
            raise HAError('Home Assistant did not provide a valid signed media path') from None
        if (value.scheme or value.netloc or value.fragment or value.path != quote(expected_path,safe='/') or
                len(params) != 1 or params[0][0] != 'authSig' or
                not re.fullmatch(r'[A-Za-z0-9._~-]{1,4096}',params[0][1])):
            raise HAError('Home Assistant signed media identity mismatch')
        # HTTPX INFO logs URLs including the short-lived signature. Suppress
        # transport logging at INFO/DEBUG rather than revealing this credential.
        for name in ('httpx','httpcore'):
            logging.getLogger(name).setLevel(logging.WARNING)
        # Keep the socket destination inside Supervisor's network. Use the
        # configured name only for SNI and normal certificate verification.
        scheme = 'https' if tls_hostname else 'http'
        extensions = {'sni_hostname': tls_hostname} if tls_hostname else None
        size = 0
        digest = hashlib.sha256()
        try:
            async with asyncio.timeout(PROOF_TIMEOUT):
                async with httpx.AsyncClient(transport=self._transport,trust_env=False,
                                             follow_redirects=False,timeout=10) as client:
                    async with client.stream('GET',f'{scheme}://{CORE_MEDIA_HOST}:{core_port}{value.path}',
                                             params={'authSig':params[0][1]},
                                             headers={'Accept-Encoding':'identity'},
                                             extensions=extensions) as response:
                        length = response.headers.get('content-length')
                        if (response.status_code != 200 or response.headers.get('content-type','').split(';',1)[0].strip() != media_type or
                                response.headers.get('content-encoding','identity').lower() != 'identity' or
                                'content-range' in response.headers or
                                (length is not None and (not length.isdecimal() or int(length) != content.size))):
                            raise HAError('Home Assistant cannot read the exact managed video')
                        async for chunk in response.aiter_bytes(chunk_size=PROOF_CHUNK):
                            size += len(chunk)
                            if size > content.size:
                                raise HAError('Home Assistant managed file content mismatch')
                            digest.update(chunk)
        except httpx.ConnectError:
            if tls_hostname:
                raise HAError('Could not verify the Home Assistant Core HTTPS connection. Check its certificate and Family Cinema Core TLS hostname.') from None
            raise HAError('Home Assistant managed media read verification unavailable') from None
        except (httpx.HTTPError,TimeoutError,ValueError):
            raise HAError('Home Assistant managed media read verification unavailable') from None
        if size != content.size or digest.hexdigest() != content.sha256:
            raise HAError('Home Assistant managed file content mismatch')

    async def verify_media(self, receiver_id, media_id, media_type, *, content=None):
        current_time = time.monotonic()
        self._verified_media = {key:value for key,value in self._verified_media.items()
                                if key != receiver_id and current_time-value.issued_at <= 30}
        expected_path, expected_mime = local_path(media_id)
        if media_type != expected_mime:
            raise HAError('Unsupported managed video format')
        self._require_content(content)
        receiver = await self.receiver_state(receiver_id)
        if receiver.state not in ('idle','off','on'):
            raise HAError('Cast receiver is already in use')
        config = await self._rest('GET','config')
        if not isinstance(config,dict):
            raise HAError('Home Assistant configuration unavailable')
        origins = tuple(sorted({value for key in ('internal_url','external_url') if (value:=origin(config.get(key)))}))
        if not origins:
            raise HAError('Configure a receiver-reachable Home Assistant URL before casting')
        # Receiver-specific browse filters audio-only Cast devices and proves
        # Core sees the exact file; resolve alone may simply guess MIME from path.
        async with self._socket() as socket:
            result = await self._command(socket, 1, 'media_player/browse_media', entity_id=receiver_id,
                                         media_content_id=media_id.rsplit('/',1)[0],media_content_type='directory')
            children = result.get('children') if isinstance(result,dict) else None
            if not isinstance(children,list) or not any(isinstance(child,dict) and
                    child.get('media_content_id') == media_id and child.get('media_content_type') == media_type
                    and child.get('can_play') is True for child in children):
                raise HAError('Managed file not accessible to the Cast receiver')
            resolved = await self._command(socket, 2, 'media_source/resolve_media', media_content_id=media_id)
            if not isinstance(resolved,dict) or resolved.get('mime_type') != media_type:
                raise HAError('Home Assistant media MIME mismatch')
            url = urlsplit(resolved.get('url',''))
            if ((url.scheme or url.netloc) and origin(resolved.get('url')) not in origins) or unquote(url.path) != expected_path or url.fragment:
                raise HAError('Home Assistant media identity mismatch')
            core_port, core_tls = await self._core_media_listener(socket)
            tls_hostname = self._tls_hostname(config) if core_tls else None
            # Use the documented signed-path API for the exact already-resolved
            # local file. Auth is checked when the GET begins; no long-lived token.
            signed = await self._command(socket,4,'auth/sign_path',path=quote(expected_path,safe='/'),expires=30)
        await self._verify_core_content(signed.get('path') if isinstance(signed,dict) else None,
                                        expected_path,media_type,content,core_port,tls_hostname)
        grant = VerifiedMedia(receiver_id,receiver.registry_id,media_id,media_type,content,origins,time.monotonic())
        self._verified_media[receiver_id] = grant
        return grant

    def validate_verification(self,receiver_id,media_id,media_type,content,verification,*,expected_registry):
        if (verification is None or verification is not self._verified_media.get(receiver_id) or
                verification.receiver_id != receiver_id or verification.registry_id != expected_registry or
                verification.media_id != media_id or verification.media_type != media_type or
                verification.content != content or time.monotonic()-verification.issued_at > 30):
            raise HAError('Managed media verification must be renewed')

    async def play_media(self, receiver_id, media_id, media_type, *, expected_registry=None, verification=None, content=None):
        # Recheck receiver eligibility immediately before the narrow service call.
        current = await self.receiver_state(receiver_id)
        if expected_registry is not None and current.registry_id != expected_registry:
            raise HAError('Cast receiver identity changed')
        original_registry = current.registry_id
        if current.state not in ('idle','off','on'):
            raise HAError('Cast receiver is already in use')
        _, mime = local_path(media_id)
        if mime != media_type:
            raise HAError('Unsupported managed video format')
        self._require_content(content)
        if verification is None:
            verification = await self.verify_media(receiver_id,media_id,media_type,content=content)
            # Direct calls may have spent minutes verifying full content. The
            # original registry identity and idle eligibility must still hold.
            current = await self.receiver_state(receiver_id)
            if current.registry_id != original_registry:
                raise HAError('Cast receiver identity changed')
            if current.state not in ('idle','off','on'):
                raise HAError('Cast receiver is already in use')
        # Recheck the live registry after the state GET and before consuming the grant.
        await self._confirm_registry(receiver_id, original_registry)
        self.validate_verification(receiver_id,media_id,media_type,content,verification,
                                   expected_registry=original_registry)
        # Consume the exact receiver-specific grant before dispatch.
        del self._verified_media[receiver_id]
        await self._rest('POST','services/media_player/play_media',
                         {'entity_id':receiver_id,'media_content_id':media_id,'media_content_type':media_type})

    async def control(self, receiver_id, action, position=None, *, expected_registry=None,
                      expected_media=None, expected_origins=()):
        if action not in ('pause','play','stop','seek','volume'):
            raise HAError('Unsupported playback control')
        if action == 'volume' and (expected_registry is None or expected_media is None):
            raise HAError('Volume requires a verified playback session')
        current = await self.receiver_state(receiver_id, feature=FEATURES[action])
        if expected_registry is not None and current.registry_id != expected_registry:
            raise HAError('Cast receiver identity changed')
        if expected_media is not None and not matches_media(current.media_id,expected_media,expected_origins):
            raise HAError('Cast media identity unknown')
        await self._send_control(current, action, position)

    async def control_remote(self, receiver_id: str, identity: RemoteCastIdentity,
                             action: str, position: float | None, *, observed_at: datetime | None,
                             expected_duration: float | None = None) -> datetime:
        feature_action = {
            'skip_back': 'seek', 'skip_forward': 'seek', 'volume_down': 'volume', 'volume_up': 'volume',
        }.get(action, action)
        current = await self.receiver_state(receiver_id, feature=FEATURES[feature_action])
        if not identity.matches(current.registry_id, current.media_id, current.updated_at):
            raise HAError('The TV is no longer confirmed to be playing this movie')
        if observed_at is not None and (current.updated_at is None or current.updated_at < observed_at):
            raise HAError('The TV sent an older playback update')
        from .progress import same_duration  # progress imports ha, so import lazily
        if expected_duration is not None and not same_duration(current.duration, expected_duration):
            raise HAError('The TV reported a different media duration')
        await self._confirm_registry(receiver_id, identity.registry_id)
        value: float | bool | None = position
        if action in ('skip_back', 'skip_forward'):
            current_position = current.current_position(datetime.now(UTC))
            if current_position is None or current.duration is None:
                raise HAError('The TV has not reported a playback position')
            offset = -10 if action == 'skip_back' else 30
            value = min(current.duration, max(0, current_position + offset))
        elif action in ('volume_down', 'volume_up'):
            if current.volume is None:
                raise HAError('The TV has not reported its volume')
            step = -0.05 if action == 'volume_down' else 0.05
            value = round(min(1, max(0, current.volume + step)), 2)
        elif action == 'mute':
            if current.muted is None:
                raise HAError('The TV has not reported its mute state')
            value = not current.muted
        sent_at = datetime.now(UTC)
        await self._send_control(current, feature_action, value)
        return sent_at

    async def _send_control(self, current: PlayerState, action: str, value: float | bool | None) -> None:
        if current.state not in ACTIVE_STATES or (action == 'pause' and current.state != 'playing') or (
                action == 'play' and current.state != 'paused'):
            raise HAError('Playback control unavailable in current state')
        payload = {'entity_id':current.entity_id}
        if action == 'seek':
            position = number(value)
            if position is None or current.duration is None or current.duration <= 0 or position > current.duration:
                raise HAError('Seek position outside known media duration')
            payload['seek_position'] = position
        elif action == 'volume':
            level = number(value)
            if level is None or level > 1:
                raise HAError('Volume must be between 0 and 1')
            payload['volume_level'] = level
        elif action == 'mute':
            payload['is_volume_muted'] = value
        elif value is not None:
            raise HAError('Position only supported for seek')
        service = {'volume': 'volume_set', 'mute': 'volume_mute'}.get(action, 'media_' + action)
        await self._rest('POST', 'services/media_player/' + service, payload)

    async def events(self):
        """Only Cast state changes, with a loss marker before bounded reconnect."""
        self._configured()
        delay = self._reconnect_delay
        while True:
            try:
                async with self._socket() as socket:
                    registry = await self._registry(socket)
                    await self._command(socket,2,'subscribe_events',event_type='state_changed')
                    while True:
                        message = await self._receive(socket, timeout=None)
                        if message.get('type') != 'event' or message.get('id') != 2:
                            continue
                        event = message.get('event')
                        data = event.get('data') if isinstance(event,dict) and event.get('event_type')=='state_changed' else None
                        entity = data.get('entity_id') if isinstance(data,dict) else None
                        if not isinstance(entity,str) or not ENTITY.fullmatch(entity):
                            continue
                        # A registry rename/recreation must not inherit an older session.
                        async with self._socket() as check:
                            fresh = await self._registry(check)
                        previous_registry = registry
                        registry = fresh
                        if entity not in registry:
                            if entity in previous_registry:
                                yield PlayerState(entity,previous_registry[entity])
                            continue
                        raw = data.get('new_state')
                        if isinstance(raw,dict) and raw.get('entity_id') == entity:
                            current = PlayerState.from_ha(raw,registry[entity])
                            old = data.get('old_state')
                            if isinstance(old,dict) and old.get('entity_id') == entity:
                                previous = PlayerState.from_ha(old,registry[entity])
                                current = replace(current,previous_state=previous.state,previous_media_id=previous.media_id)
                            yield current
                            delay = self._reconnect_delay
                        else:
                            yield PlayerState(entity,registry[entity])
            except HAError:
                yield PlayerState(None)
                await asyncio.sleep(delay)
                delay = min(30,max(self._reconnect_delay, delay*2))


def matches_media(value, media_id, origins):
    if value == media_id:
        return True
    if not isinstance(value,str):
        return False
    try:
        url = urlsplit(value)
        path, _ = local_path(media_id)
        return bool(origin(value) in origins and unquote(url.path) == path and not url.fragment)
    except (ValueError, HAError):
        return False
