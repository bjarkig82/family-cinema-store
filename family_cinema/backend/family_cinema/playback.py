"""Durable complete-file Cast sessions; unknown is not playback completion."""
import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import math
import time
from contextlib import contextmanager
from threading import Event
import json
import os
import stat
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError

from .ha import (HAAdapter, HAError, HACommandUncertain, PlayerState, ACTIVE_STATES,
                 FEATURES, ContentProof, MAX_PROOF_BYTES, PROOF_CHUNK, PROOF_TIMEOUT, local_path, matches_media)
from .library import REF
from .media_reference import MediaBinding
from .progress import HOUSEHOLD, ProgressService, position_stamp, same_duration, valid_sample
from .models import CastSession, CastSessionRecord, DownloadJobRecord, EpisodeRef, LibraryRecord, TitleRef
from .remote_cast import (PlaybackSample, RemoteAction, RemoteCast, RemoteCastView, RemoteProvider, RestartPoint,
                          SubtitleState)
from .remote_media import (PlexRelayMedia, RelayHlsMedia, RelayPlaylistMedia, RemoteCastIdentity, RemoteMedia,
                           media_digest)
from .settings import load_public_settings
from .storage import STORAGE_LOCK, StorageError

WAITING = ('queued','running','cancelling','finalizing','uncertain')
# Remote seek messages (refused, requested, unconfirmed) for a saved resume and a subtitle restart.
SEEK_MESSAGES = {
    False: ("The TV could not resume this stream. Your saved position is still available.",
            "Resume requested. Waiting for the TV to report the saved position.",
            "The TV could not confirm the resume seek. Your saved position is still available."),
    True: ("The TV could not return to the previous spot. Your saved position is still available.",
           "Returning to the previous spot. Waiting for the TV to report it.",
           "The TV could not confirm the seek to the previous spot. Your saved position is still available."),
}
# The media each streaming provider may send to a receiver.
REMOTE_MEDIA = {
    "flixtor": (RemoteMedia, RelayPlaylistMedia),
    "plex": PlexRelayMedia,
    "jellyfin": (PlexRelayMedia, RelayHlsMedia),
}


class PlaybackError(RuntimeError):
    pass


def now():
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class RemoteRestart:
    """What a replacing cast needs from the cast it restarts. Held in memory only."""
    receiver_id: str
    registry_id: str
    ref: TitleRef | EpisodeRef
    native_player: bool
    point: RestartPoint | None
    # Without a point, start where the original cast was going to: its pending
    # saved checkpoint (None looks it up again) or the beginning (False).
    resume: bool | None = None
    # The claimed cast. Only this exact cast may be replaced by the change.
    cast: RemoteCast | None = field(default=None, repr=False, compare=False)


class PlaybackService:
    def __init__(self, session_factory, library_factory, ha: HAAdapter):
        self.session_factory = session_factory
        self.library_factory = library_factory
        self.ha = ha
        # Never hold the thread RLock across awaits. All mutation of active
        # pins is under STORAGE_LOCK. The shared async lock covers short
        # activation/command/observation sections, NOT long content proofs.
        self._commands = asyncio.Lock()
        self._starting_receivers: set[str] = set()
        self._remote_casts: dict[str, RemoteCast] = {}
        self._resume = {}  # one-shot requests; never automatically replay across restart
        self._resume_confirmation = {}  # no optimistic checkpoint after seek acknowledgement
        self._sync_cursor = ""
        self._sync_lost = False
        # Called, never awaited, when an episode cast plays to its end and the TV goes idle.
        self.on_episode_finished: Callable[[RemoteCast], None] | None = None

    @contextmanager
    def _reserve_start(self,receiver_id):
        # A single event loop owns this set: no awaits between check/reserve.
        # Fail promptly instead of queuing a rival request that might auto-cast.
        if receiver_id in self._starting_receivers:
            raise PlaybackError('Receiver playback verification already in progress')
        self._starting_receivers.add(receiver_id)
        try:
            yield
        finally:
            self._starting_receivers.discard(receiver_id)

    @staticmethod
    def _public(row):
        return CastSession(id=row.id,item_id=row.item_id,job_id=row.job_id,receiver_id=row.receiver_id,
                           registry_id=row.registry_id,
                           ref=REF.validate_json(row.ref_json),status=row.status,active=row.active,observed_at=row.observed_at,position=row.position,
                           duration=row.duration,reason=row.reason,created_at=row.created_at,updated_at=row.updated_at)

    @staticmethod
    def _unknown(row, reason, *, observed=None):
        row.status, row.reason = 'unknown', reason
        row.position = row.duration = None
        row.updated_at = now()
        # A lost stream/undated state has no remote timestamp: use local
        # receipt time as conservative boundary, never regress a dated one.
        stamp = observed or row.updated_at
        row.loss_at = max(row.loss_at or stamp,stamp)

    def is_active(self, item_id: str) -> bool:
        # Called by LibraryService inside its storage lock; fail closed on an
        # inaccessible DB rather than treating uncertainty as no playback.
        try:
            with STORAGE_LOCK, self.session_factory() as session:
                return session.scalar(select(CastSessionRecord.id).where(
                    CastSessionRecord.item_id==item_id,CastSessionRecord.active.is_(True)).limit(1)) is not None
        except SQLAlchemyError:
            return True

    def get(self, session_id: str, *, viewer: str | None = None) -> CastSession:
        with STORAGE_LOCK,self.session_factory() as session:
            row = session.get(CastSessionRecord,session_id)
            if row is None or (viewer is not None and not row.active and row.profile_id != viewer):
                raise PlaybackError('Playback session not found')
            if row.status == 'waiting':
                job = session.get(DownloadJobRecord,row.job_id)
                if job is None or job.status not in (*WAITING,'completed'):
                    row.status,row.reason,row.updated_at = 'failed','Acquisition no longer eligible for playback',now()
                    session.commit()
                elif job.status == 'completed':
                    row.reason = 'Acquisition complete; select play again to start the verified file'
            return self._public(row)

    def list_sessions(self, *, viewer: str | None = None):
        with STORAGE_LOCK,self.session_factory() as session:
            waiting = CastSessionRecord.status == 'waiting'
            if viewer is not None:
                waiting = waiting & (CastSessionRecord.profile_id == viewer)
            ids = session.scalars(select(CastSessionRecord.id).where(or_(CastSessionRecord.active.is_(True),
                waiting)).order_by(CastSessionRecord.created_at)).all()
        visible = []
        for session_id in ids:
            try:
                value = self.get(session_id, viewer=viewer)
            except PlaybackError:
                continue
            if value.active or value.status == 'waiting':
                visible.append(value)
        return visible

    def recover(self):
        """Do not replay commands or assume a restarted service has continuity."""
        self._resume.clear()
        self._resume_confirmation.clear()
        with STORAGE_LOCK,self.session_factory() as session:
            for row in session.scalars(select(CastSessionRecord).where(CastSessionRecord.active.is_(True))):
                self._unknown(row,'Playback continuity unknown after restart')
            session.commit()

    def _selected(self, receiver_id, registry_id):
        if receiver_id or registry_id:
            if not receiver_id or not registry_id:
                raise PlaybackError('Select a Cast receiver with its registry identity')
            return receiver_id, registry_id
        with self.session_factory() as session:
            preferred = load_public_settings(session).preferred_receiver
        if not preferred:
            raise PlaybackError('Select a Cast receiver')
        return preferred.entity_id, preferred.registry_id

    @staticmethod
    def _ready(library, item_id):
        item = library.get_item(item_id)
        if item is None or item.state != 'ready' or not item.size:
            raise PlaybackError('Completed managed file unavailable')
        if item.relative_path.rsplit('.',1)[0] != item.id:
            raise PlaybackError('Managed file identity mismatch')
        row = library.session.get(LibraryRecord, item.id)
        media_id = f'media-source://media_source/local/{library.media_root(row).selection}/{item.relative_path}'
        try:
            _, mime = local_path(media_id)
        except HAError:
            raise PlaybackError('Managed container or media location unsupported by Cast') from None
        fingerprint = PlaybackService._check_header(library,item,mime)
        return item,media_id,mime,fingerprint

    @staticmethod
    def _check_header(library,item,mime):
        # Read only a bounded signature from the same private indexed inode.
        # This is container validation, not a codec or decoder guarantee.
        row = library.session.get(LibraryRecord,item.id,populate_existing=True)
        try:
            if row is None:
                raise PlaybackError('Managed file identity changed')
            with library.media_root(row).open_root() as (root_fd,root_id):
                if root_id != item.root_id:
                    raise PlaybackError('Managed file identity changed')
                fd = os.open(item.relative_path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK,dir_fd=root_fd)
                try:
                    info = os.fstat(fd)
                    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or
                            info.st_uid != os.geteuid() or info.st_nlink != 1 or info.st_size != item.size or
                            info.st_dev != row.file_device or info.st_ino != row.file_inode):
                        raise PlaybackError('Managed file identity changed')
                    header = os.read(fd,4096)
                    fingerprint = PlaybackService._fingerprint(info)
                finally:
                    os.close(fd)
        except (OSError,StorageError):
            raise PlaybackError('Completed managed file unavailable') from None
        if mime == 'video/mp4':
            brands = {b'isom',b'iso2',b'iso3',b'iso4',b'iso5',b'iso6',b'iso7',b'iso8',b'iso9',
                      b'mp41',b'mp42',b'avc1',b'dash',b'M4V ',b'MSNV'}
            valid = (len(header) >= 16 and header[4:8] == b'ftyp' and
                     16 <= int.from_bytes(header[:4],'big') <= item.size and header[8:12] in brands)
        else:
            valid = header.startswith(b'\x1a\x45\xdf\xa3') and b'\x42\x82\x84webm' in header
        if not valid:
            raise PlaybackError('Unsupported or invalid video container format')
        return fingerprint

    @staticmethod
    def _fingerprint(info):
        return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)

    def _hash_file(self,item_id,expected,cancelled):
        # Open the same current indexed file with the storage lock and pinned
        # root descriptor, then release the lock while hashing in a worker.
        # Deletion may win before activation: final _ready rechecks identity.
        if not 0 < expected[2] <= MAX_PROOF_BYTES:
            raise PlaybackError('Managed video exceeds content verification bounds')
        fd = None
        try:
            with STORAGE_LOCK,self.session_factory() as session:
                library = self.library_factory(session)
                item,_,_,fingerprint = self._ready(library,item_id)
                if fingerprint != expected:
                    raise PlaybackError('Managed file identity changed')
                row = session.get(LibraryRecord, item.id)
                expected_digest = MediaBinding.model_validate_json(row.reference_json).sha256 if row.reference_json else None
                with library.media_root(row).open_root() as (root_fd,root_id):
                    if root_id != item.root_id:
                        raise PlaybackError('Managed file identity changed')
                    fd = os.open(item.relative_path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK,dir_fd=root_fd)
                    if self._fingerprint(os.fstat(fd)) != expected:
                        raise PlaybackError('Managed file identity changed')
            remaining = expected[2]
            digest = hashlib.sha256()
            deadline = time.monotonic()+PROOF_TIMEOUT
            while remaining:
                if cancelled.is_set() or time.monotonic() >= deadline:
                    raise PlaybackError('Managed file content verification timed out')
                chunk = os.read(fd,min(PROOF_CHUNK,remaining))
                if not chunk:
                    raise PlaybackError('Managed file content changed during verification')
                remaining -= len(chunk)
                digest.update(chunk)
            if os.read(fd,1) or self._fingerprint(os.fstat(fd)) != expected:
                raise PlaybackError('Managed file content changed during verification')
            checksum = digest.hexdigest()
            if expected_digest is not None and expected_digest != checksum:
                raise PlaybackError('Referenced media content changed')
            return ContentProof(expected[2],checksum)
        except (StorageError,OSError):
            raise PlaybackError('Managed file content verification unavailable') from None
        finally:
            if fd is not None:
                os.close(fd)

    async def start(self,item_id: str,receiver_id: str | None = None, *, registry_id: str | None = None,
                    resume: bool = False, profile_id: str = HOUSEHOLD, authorize=None) -> CastSession:
        receiver_id, registry_id = self._selected(receiver_id, registry_id)
        with self._reserve_start(receiver_id):
            return await self._start(item_id,receiver_id,registry_id,resume=resume,profile_id=profile_id,
                                     authorize=authorize)

    async def start_job(self,job_id: str,receiver_id: str | None = None, *, registry_id: str | None = None,
                        resume: bool = False, profile_id: str = HOUSEHOLD, authorize=None) -> CastSession:
        receiver_id, registry_id = self._selected(receiver_id, registry_id)
        with self._reserve_start(receiver_id):
            with STORAGE_LOCK,self.session_factory() as session:
                job = session.get(DownloadJobRecord,job_id)
                if job is None or job.status not in (*WAITING,'completed'):
                    raise PlaybackError('Acquisition job unavailable or aborted')
                if job.status == 'completed':
                    if not job.library_item_id:
                        raise PlaybackError('Completed acquisition has no verified managed file')
                    item_id,ref_json,root_id = job.library_item_id,job.ref_json,job.root_id
                else:
                    item_id = None
            if item_id:
                return await self._start(item_id,receiver_id,registry_id,job_id=job_id,job_ref=ref_json,
                                         job_root=root_id,resume=resume,profile_id=profile_id,authorize=authorize)
            try:
                receiver = await self.ha.receiver_state(receiver_id)
                if receiver.registry_id != registry_id:
                    raise HAError('Cast receiver identity changed; select again')
            except HAError as error:
                raise PlaybackError(str(error)) from None
            with STORAGE_LOCK,self.session_factory() as session:
                job = session.get(DownloadJobRecord,job_id)
                if job is None or job.status not in (*WAITING,'completed'):
                    raise PlaybackError('Acquisition job unavailable or aborted')
                if authorize is not None:
                    authorize(REF.validate_json(job.ref_json))
                existing = session.scalar(select(CastSessionRecord).where(CastSessionRecord.job_id==job_id,
                    CastSessionRecord.receiver_id==receiver_id,CastSessionRecord.status=='waiting',
                    CastSessionRecord.profile_id==profile_id).limit(1))
                if existing is not None:
                    if existing.registry_id != receiver.registry_id:
                        existing.status,existing.reason,existing.updated_at = 'failed','Cast receiver identity changed; select again',now()
                        session.commit()
                        raise PlaybackError('Cast receiver identity changed; select again')
                    return self._public(existing)
                row = CastSessionRecord(id=uuid4().hex,item_id=None,job_id=job_id,receiver_id=receiver_id,profile_id=profile_id,
                    registry_id=receiver.registry_id,ref_json=job.ref_json,media_id=None,origins_json='[]',status='waiting',active=False,
                    reason='Progressive playback is not supported; wait for verified completion, then select play again',
                    created_at=now(),updated_at=now())
                session.add(row);session.commit()
                return self._public(row)

    def _validate_remote_session(self, receiver_id, replacement_registry=None):
        with STORAGE_LOCK, self.session_factory() as session:
            active_registry = session.scalar(select(CastSessionRecord.registry_id).where(
                    CastSessionRecord.receiver_id == receiver_id,
                    CastSessionRecord.active.is_(True)).limit(1))
            if active_registry is not None and active_registry != replacement_registry:
                raise PlaybackError('Receiver has an active or unresolved playback session')

    def _finish_replaced_session(self, receiver: PlayerState):
        with STORAGE_LOCK, self.session_factory() as session:
            row = session.scalar(select(CastSessionRecord).where(
                CastSessionRecord.receiver_id == receiver.entity_id, CastSessionRecord.active.is_(True)))
            if row is None:
                return
            observed = receiver.updated_at.astimezone(UTC).replace(tzinfo=None) if receiver.updated_at else None
            if (receiver.registry_id != row.registry_id or receiver.state != 'idle' or not receiver.media_id_clear or
                    observed is None or any(observed <= stamp for stamp in
                                            (row.started_at, row.observed_at, row.loss_at) if stamp is not None)):
                raise PlaybackError('Home Assistant could not verify that the managed playback session ended')
            row.active = False
            if row.status != 'unknown':
                row.status = 'ended'
            row.reason = 'Receiver stopped for replacement playback'
            row.position = row.duration = None
            row.observed_at, row.updated_at = observed, now()
            self._resume.pop(row.id, None)
            self._resume_confirmation.pop(row.id, None)
            session.commit()

    async def request_remote(self, receiver_id: str, registry_id: str,
                             media: RemoteMedia | PlexRelayMedia | RelayPlaylistMedia | RelayHlsMedia, *,
                             owner: str, ref: TitleRef | EpisodeRef, provider: RemoteProvider = "flixtor",
                             replace_playback: bool = False, resume: bool | None = False,
                             before_send: Callable[[], None] | None = None,
                             revoke: Callable[[], None] | None = None,
                             subtitles: SubtitleState | None = None,
                             session_id: str | None = None,
                             restart_at: RestartPoint | None = None,
                             replaces: RemoteCast | None = None,
                             source_id: str | None = None,
                             previous_id: str | None = None) -> str:
        """Serialize a provider start with managed starts and keep the claim in memory.

        With session_id, replace exactly the cast claimed by remote_restart
        (replaces) on the same receiver and keep its id. restart_at is a one-shot
        seek target that is never saved as progress.
        """
        with self._reserve_start(receiver_id):
            async with self._commands:
                restarted = replaces if session_id is not None else None
                if session_id is not None and (
                        restarted is None or self._remote_casts.get(receiver_id) is not restarted or
                        not restarted.restarting or restarted.view.id != session_id or
                        restarted.owner != owner or restarted.provider != provider or restarted.ended):
                    raise PlaybackError("Cast session not found")
                try:
                    return await self._request_remote(
                        receiver_id, registry_id, media, owner=owner, ref=ref, provider=provider,
                        replace_playback=replace_playback, resume=resume, before_send=before_send,
                        revoke=revoke, subtitles=subtitles, session_id=session_id, restart_at=restart_at,
                        source_id=source_id, previous_id=previous_id)
                except BaseException:
                    if restarted is not None and self._remote_casts.get(receiver_id) is restarted:
                        restarted.cancel_restart()
                    raise

    async def _request_remote(self, receiver_id, registry_id, media, *, owner, ref, provider, replace_playback,
                              resume, before_send, revoke, subtitles, session_id, restart_at,
                              source_id=None, previous_id=None) -> str:
        if not isinstance(media, REMOTE_MEDIA.get(provider, ())):
            raise PlaybackError('Unsupported remote media target')
        try:
            media.validate()
        except ValueError:
            raise PlaybackError('Unsupported remote media target') from None
        checkpoint = None
        if resume is not False and restart_at is None:
            checkpoint = await self._ordered_write(self._resume_remote_checkpoint, owner, ref, provider)
            if resume is True and checkpoint is None:
                raise PlaybackError("No saved position is available for this streaming service. Reopen Watch history.")
        allow_active = False
        if replace_playback:
            self._validate_remote_session(receiver_id, registry_id)
            current = await self.ha.stop_for_remote_cast(receiver_id, registry_id, before_send=before_send)
            if current is not None:
                allow_active = current.state in ACTIVE_STATES
                if not allow_active:
                    await self._ordered_write(self._finish_replaced_session, current)
        self._validate_remote_session(receiver_id)
        def revalidate():
            self._validate_remote_session(receiver_id)
            if before_send is not None:
                before_send()

        requested_at = await self.ha.play_remote_media(receiver_id, registry_id, media,
                                                       allow_active=allow_active, before_send=revalidate)
        identity = RemoteCastIdentity(registry_id, media_digest(media.url), requested_at)
        previous = self._remote_casts.get(receiver_id)
        if previous is not None:
            previous.release_media()
        cast = RemoteCast(owner, ref, receiver_id, identity, provider, revoke, checkpoint, subtitles,
                          native_player=media.native_player, restart=restart_at, session_id=session_id,
                          source_id=source_id, previous_id=previous_id)
        self._remote_casts[receiver_id] = cast
        return cast.view.id

    def _remote_checkpoint(self, owner, ref):
        with self.session_factory() as session:
            return ProgressService(session).get(owner, ref)

    def _resume_remote_checkpoint(self, owner, ref, provider):
        with self.session_factory() as session:
            return ProgressService(session).resume_checkpoint(owner, ref, provider)

    def _save_remote_checkpoint(self, owner, ref, event, provider):
        with self.session_factory() as session:
            ProgressService(session).observe_remote(owner, ref, event, provider)

    async def _observe_remote(self, event: PlayerState) -> None:
        cast = self._remote_casts.get(event.entity_id)
        stamp = event.updated_at
        if (cast is None or cast.progress_ended or stamp is None or
                stamp <= cast.identity.requested_at or
                (cast.progress_observed_at is not None and stamp <= cast.progress_observed_at)):
            return
        if event.state == "idle" and event.registry_id == cast.identity.registry_id and (
                event.media_id is None or cast.identity.matches(event.registry_id, event.media_id, stamp)):
            self._episode_finished(cast, stamp)
        if not cast.identity.matches(event.registry_id, event.media_id, stamp):
            if cast.progress_observed_at is not None and (
                    event.registry_id != cast.identity.registry_id or event.media_id is not None or
                    event.state in ("idle", "off")):
                cast.progress_ended = True
            return
        cast.progress_observed_at = stamp
        if event.state not in ("playing", "paused"):
            return
        if event.position_updated_at is not None and valid_sample(event.position, event.duration):
            cast.last_sample = PlaybackSample(event.position, event.duration, event.position_updated_at,
                                              event.state == "playing")
        # A restart point (a subtitle change) and a saved checkpoint are both
        # one-shot seek targets; only the checkpoint is compared with the database.
        saved = cast.restart or cast.checkpoint
        if saved is not None and not cast.resume_attempted:
            if event.duration is None or event.duration <= 0:
                return
            restart = cast.restart is not None
            if not restart:
                current = await self._ordered_write(self._remote_checkpoint, cast.owner, cast.view.ref)
                if current != saved:
                    cast.checkpoint = None
                    cast.resume_message = "The saved position changed. Playback continued on the TV."
                    return
            cast.resume_attempted = True
            refused, requested, unconfirmed = SEEK_MESSAGES[restart]
            if not same_duration(event.duration, saved.duration) or not event.supported_features & FEATURES["seek"]:
                cast.resume_message = refused
                return
            try:
                cast.seek_sent_at = await self.ha.control_remote(
                    cast.receiver_id, cast.identity, "seek", saved.position,
                    observed_at=stamp, expected_duration=saved.duration)
                cast.resume_message = requested
            except HAError:
                cast.resume_message = unconfirmed
            return

        sample = event.position_updated_at
        if (sample is None or not cast.identity.requested_at <= sample <= stamp or
                (cast.seek_sent_at is not None and sample < cast.seek_sent_at) or
                not valid_sample(event.position, event.duration)):
            return
        if saved is not None:
            # Keep the checkpoint through startup or a failed seek. A manual
            # seek can override it, and naturally reaching it can advance it.
            if not same_duration(event.duration, saved.duration) or event.position < saved.position - 1:
                return
            cast.checkpoint = cast.restart = None
            cast.resume_message = None
        await self._ordered_write(self._save_remote_checkpoint, cast.owner, cast.view.ref, event, cast.provider)

    def _episode_finished(self, cast: RemoteCast, stamp: datetime) -> None:
        """Hand an episode that played to its end to auto-play, unless the viewer stopped or moved on."""
        sample = cast.last_sample
        if (self.on_episode_finished is None or sample is None or not isinstance(cast.view.ref, EpisodeRef) or
                cast.stopped_by_user or cast.advanced or cast.restarting or
                cast.finish_handled or cast.receiver_id in self._starting_receivers or
                not sample.finished_by(stamp)):
            return
        cast.finish_handled = True
        self.on_episode_finished(cast)

    def is_current(self, cast: RemoteCast) -> bool:
        """Whether cast is still the one Family Cinema follows on its receiver."""
        return self._remote_casts.get(cast.receiver_id) is cast and not cast.expired()

    def claim_next(self, owner: str, session_id: str, provider: RemoteProvider) -> RemoteCast:
        """Claim an episode cast so exactly one next episode follows it."""
        cast = self._remote_session(owner, session_id, provider)
        if not isinstance(cast.view.ref, EpisodeRef):
            raise PlaybackError("Only an episode has a next episode.")
        if cast.receiver_id in self._starting_receivers or not cast.claim_next():
            raise PlaybackError("The next episode is already starting.")
        return cast

    async def remote_casts(self, owner: str, provider: RemoteProvider = "flixtor") -> list[RemoteCastView]:
        casts = []
        for receiver, cast in list(self._remote_casts.items()):
            if cast.expired():
                del self._remote_casts[receiver]
            elif cast.owner == owner and cast.provider == provider:
                casts.append(cast)
        await asyncio.gather(*(cast.refresh(self.ha) for cast in casts))
        return [cast.public_view() for cast in casts if self._remote_casts.get(cast.receiver_id) is cast]

    async def observe_relay_casts(self) -> None:
        """Refresh casts that hold a Cast media relay lease, so one is revoked when its cast ends unwatched."""
        for receiver, cast in list(self._remote_casts.items()):
            if cast.provider not in ("plex", "jellyfin") and cast.revoke is None:
                continue
            if cast.expired():
                del self._remote_casts[receiver]
            else:
                await cast.refresh(self.ha)

    def _remote_session(self, owner: str, session_id: str, provider: RemoteProvider) -> RemoteCast:
        cast = next((cast for cast in self._remote_casts.values()
                     if cast.owner == owner and cast.provider == provider and cast.view.id == session_id
                     and not cast.expired()), None)
        if cast is None:
            raise PlaybackError("Cast session not found")
        return cast

    async def remote_restart(self, owner: str, session_id: str) -> RemoteRestart:
        """Describe how to replace a Flixtor cast on its receiver at the spot the viewer has reached."""
        cast = self._remote_session(owner, session_id, "flixtor")
        if cast.receiver_id in self._starting_receivers or cast.restarting:
            raise PlaybackError('Receiver playback verification already in progress')
        if cast.ended:
            raise PlaybackError("This cast has ended. Cast the title again.")
        # Claim the cast before any await, so a second change is refused until
        # this one is dispatched or released with release_restart.
        cast.begin_restart()
        try:
            return await self._restart_plan(cast)
        except BaseException:
            cast.cancel_restart()
            raise

    @staticmethod
    def release_restart(restart: RemoteRestart) -> None:
        """Release a claim from remote_restart after a change failed before replacing the cast."""
        if restart.cast is not None and restart.cast.restarting:
            restart.cast.cancel_restart()

    async def _restart_plan(self, cast: RemoteCast) -> RemoteRestart:
        try:
            state = await self.ha.receiver_state(cast.receiver_id, feature=0)
        except HAError:
            raise PlaybackError("Connection to the TV is unavailable. Check the TV.") from None
        ours = (state.state in ACTIVE_STATES and
                cast.identity.matches(state.registry_id, state.media_id, state.updated_at))
        if cast.observed_at is not None and not ours:
            raise PlaybackError("The TV is no longer confirmed to be playing this cast. Check the TV.")
        sample = state.position_updated_at
        pending = (cast.restart is not None or cast.checkpoint is not None) and (
            not cast.resume_attempted or
            (cast.seek_sent_at is not None and (sample is None or sample < cast.seek_sent_at)))
        point = None
        if pending:
            # The TV has not reached its resume or restart spot yet: aim for that spot again.
            point = cast.restart
        elif ours:
            position = state.current_position(datetime.now(UTC))
            if position is not None:
                point = RestartPoint(position, state.duration)
        # Without a point, start where this cast was going to: a pending saved
        # checkpoint (looked up again) or the beginning.
        resume = False if point is None and cast.checkpoint is None else None
        return RemoteRestart(cast.receiver_id, cast.identity.registry_id, cast.view.ref, cast.native_player,
                             point, resume, cast)

    def remote_ref(self, owner: str, session_id: str, *, provider: RemoteProvider = "flixtor"):
        return self._remote_session(owner, session_id, provider).view.ref

    async def control_remote(self, owner: str, session_id: str, action: RemoteAction,
                             position: float | None, *, provider: RemoteProvider = "flixtor") -> None:
        async with self._commands:
            cast = self._remote_session(owner, session_id, provider)
            view = await cast.refresh(self.ha)
            if action not in view.controls:
                raise PlaybackError("This control is unavailable for the current Cast session")
            if action == "stop":
                # The viewer ended this episode: never follow it with the next one.
                cast.stopped_by_user = True
            try:
                sent_at = await self.ha.control_remote(cast.receiver_id, cast.identity, action, position,
                                                       observed_at=cast.observed_at)
            except HACommandUncertain:
                message = "The TV did not confirm the command. Check playback before trying again."
                await cast.command_result(message)
                raise PlaybackError(message) from None
            except HAError as error:
                await cast.command_result(str(error))
                raise PlaybackError(str(error)) from None
            if action in ("seek", "skip_back", "skip_forward") and (cast.checkpoint or cast.restart) is not None:
                cast.checkpoint = cast.restart = None
                cast.seek_sent_at = sent_at
                cast.resume_message = None
            await cast.command_result("Waiting for the TV to report the updated state.", sent_at=sent_at)

    async def _start(self,item_id,receiver_id,registry_id,*,profile_id,job_id=None,job_ref=None,job_root=None,
                     resume=False,authorize=None):
        # Check the local identity first, before any HA traffic, then prove Core
        # sees this precise media source. Recheck and pin immediately before the
        # only side-effecting command. If deletion won the lock, never cast.
        with STORAGE_LOCK,self.session_factory() as session:
            item,media_id,mime,fingerprint = self._ready(self.library_factory(session),item_id)
            checkpoint = ProgressService(session).resume_checkpoint(profile_id, item.ref, "local") if resume else None
            if resume and checkpoint is None:
                raise PlaybackError("No valid partial checkpoint to resume")
            if job_id and (item.ref != REF.validate_json(job_ref) or item.root_id != job_root):
                raise PlaybackError('Acquisition item identity mismatch')
            if session.scalar(select(CastSessionRecord.id).where(CastSessionRecord.receiver_id==receiver_id,
                        CastSessionRecord.active.is_(True)).limit(1)) is not None:
                raise PlaybackError('Receiver has an active or unresolved playback session')
        try:
            receiver = await self.ha.receiver_state(receiver_id)
            if receiver.state not in ('idle','off','on'):
                raise HAError('Cast receiver is already in use')
            if resume and not receiver.supported_features & FEATURES['seek']:
                raise HAError('Cast receiver does not support resume seek')
            if job_id:
                with STORAGE_LOCK,self.session_factory() as session:
                    waiting = session.scalar(select(CastSessionRecord).where(CastSessionRecord.job_id==job_id,
                        CastSessionRecord.receiver_id==receiver_id,CastSessionRecord.status=='waiting').limit(1))
                    if waiting is not None and waiting.registry_id != receiver.registry_id:
                        waiting.status,waiting.reason,waiting.updated_at = 'failed','Cast receiver identity changed; select again',now()
                        session.commit()
                        raise PlaybackError('Cast receiver identity changed; select again')
            if receiver.registry_id != registry_id:
                raise HAError('Cast receiver identity changed; select again')
            cancelled = Event()
            try:
                async with asyncio.timeout(PROOF_TIMEOUT):
                    content = await asyncio.to_thread(self._hash_file,item_id,fingerprint,cancelled)
            except TimeoutError:
                raise PlaybackError('Managed file content verification timed out') from None
            finally:
                # Native disk reads cannot be force-interrupted, but a cancelled
                # worker stops at its next bounded chunk and never dispatches.
                cancelled.set()
            verification = await self.ha.verify_media(receiver_id,media_id,mime,content=content)
            origins = verification.origins
        except HAError as error:
            raise PlaybackError(str(error)) from None
        async with self._commands:
            try:
                latest = await self.ha.receiver_state(receiver_id)
                if latest.registry_id != receiver.registry_id:
                    if job_id:
                        with STORAGE_LOCK,self.session_factory() as session:
                            waiting = session.scalar(select(CastSessionRecord).where(CastSessionRecord.job_id==job_id,
                                CastSessionRecord.receiver_id==receiver_id,CastSessionRecord.status=='waiting').limit(1))
                            if waiting is not None:
                                waiting.status,waiting.reason,waiting.updated_at = 'failed','Cast receiver identity changed; select again',now()
                                session.commit()
                    raise HAError('Cast receiver identity changed; select again')
                if latest.state not in ('idle','off','on'):
                    raise HAError('Cast receiver is already in use')
                if resume and not latest.supported_features & FEATURES['seek']:
                    raise HAError('Cast receiver does not support resume seek')
                self.ha.validate_verification(receiver_id,media_id,mime,content,verification,
                                              expected_registry=receiver.registry_id)
            except HAError as error:
                raise PlaybackError(str(error)) from None
            with STORAGE_LOCK,self.session_factory() as session:
                if session.scalar(select(CastSessionRecord.id).where(CastSessionRecord.receiver_id==receiver_id,
                            CastSessionRecord.active.is_(True)).limit(1)) is not None:
                    raise PlaybackError('Receiver has an active or unresolved playback session')
                actual,actual_media,actual_mime,actual_fingerprint = self._ready(self.library_factory(session),item_id)
                if actual != item or actual_media != media_id or actual_mime != mime or actual_fingerprint != fingerprint:
                    raise PlaybackError('Managed file identity changed')
                if authorize is not None:
                    authorize(actual.ref)
                if job_id:
                    job = session.get(DownloadJobRecord,job_id)
                    if (job is None or job.status != 'completed' or job.library_item_id != item_id or
                        job.ref_json != job_ref or job.root_id != job_root):
                        raise PlaybackError('Acquisition item identity changed')
                if resume and ProgressService(session).get(profile_id,item.ref) != checkpoint:
                    raise PlaybackError("Saved resume checkpoint changed; select resume again")
                stamp = now()
                row = None
                if job_id:
                    row = session.scalar(select(CastSessionRecord).where(CastSessionRecord.job_id==job_id,
                        CastSessionRecord.receiver_id==receiver_id,CastSessionRecord.status=='waiting').limit(1))
                    if row is not None and row.registry_id != receiver.registry_id:
                        row.status,row.reason,row.updated_at = 'failed','Cast receiver identity changed; select again',stamp
                        session.commit()
                        raise PlaybackError('Cast receiver identity changed; select again')
                if row is None:
                    row = CastSessionRecord(id=uuid4().hex,job_id=job_id,receiver_id=receiver_id,profile_id=profile_id,
                        registry_id=receiver.registry_id,ref_json=item.ref.model_dump_json(),created_at=stamp)
                    session.add(row)
                row.item_id,row.media_id,row.origins_json = item.id,media_id,json.dumps(origins)
                row.status,row.active,row.reason = 'starting',True,'Waiting for matching receiver state'
                row.started_at,row.updated_at = stamp,stamp
                session.commit()
                session_id = row.id
            # No storage lock across network await; the committed pin is visible
            # to all delete paths and even survives a process crash.
            try:
                await self.ha.play_media(receiver_id,media_id,mime,expected_registry=receiver.registry_id,verification=verification,content=content)
            except (HACommandUncertain, asyncio.CancelledError) as error:
                with STORAGE_LOCK,self.session_factory() as session:
                    row = session.get(CastSessionRecord,session_id)
                    self._unknown(row,'Playback command outcome unknown; no automatic retry')
                    session.commit()
                if isinstance(error,asyncio.CancelledError):
                    raise
            except HAError as error:
                with STORAGE_LOCK,self.session_factory() as session:
                    row = session.get(CastSessionRecord,session_id)
                    row.status,row.active,row.reason,row.updated_at = 'failed',False,str(error),now()
                    session.commit()
                raise PlaybackError(str(error)) from None
            result = self.get(session_id)
            if result.status == "starting" and checkpoint and checkpoint.status == "partial" and checkpoint.position and checkpoint.duration:
                self._resume[session_id] = checkpoint
            return result

    async def release_idle(self, session_id: str):
        """Explicit owner action after continuity loss. Never send a command or update watch evidence."""
        async with self._commands:
            with STORAGE_LOCK, self.session_factory() as session:
                row = session.get(CastSessionRecord, session_id)
                if row is None or row.status != "unknown" or not row.active:
                    raise PlaybackError("No unresolved active session")
                receiver, registry = row.receiver_id, row.registry_id
                started, observed = row.started_at, row.observed_at
            try:
                current = await self.ha.verified_idle(receiver, registry)
                stamp = current.updated_at.astimezone(UTC).replace(tzinfo=None)
                if started is None or stamp <= started or (observed is not None and stamp < observed):
                    raise HAError("Original receiver has no verified idle state after playback")
            except HAError as error:
                raise PlaybackError(str(error)) from None
            with STORAGE_LOCK, self.session_factory() as session:
                row = session.get(CastSessionRecord, session_id)
                if row is None or row.status != "unknown" or not row.active or row.registry_id != registry:
                    raise PlaybackError("Playback session changed; check again")
                row.active, row.updated_at = False, now()
                row.reason = "Original receiver verified idle; prior watch status unknown"
                self._resume.pop(session_id, None)
                self._resume_confirmation.pop(session_id, None)
                session.commit()
                return self._public(row)

    async def control(self,session_id: str,action: str,position=None,*,authorize=None):
        async with self._commands:
            with STORAGE_LOCK,self.session_factory() as session:
                row = session.get(CastSessionRecord,session_id)
                if row is None or not row.active or (row.status not in ACTIVE_STATES and
                        not (row.status == 'unknown' and action == 'stop')):
                    raise PlaybackError('Playback session is not verified active')
                if authorize is not None:
                    authorize(REF.validate_json(row.ref_json))
                receiver,registry_id,media_id,origins = row.receiver_id,row.registry_id,row.media_id,json.loads(row.origins_json)
            try:
                await self.ha.control(receiver,action,position,expected_registry=registry_id,
                                      expected_media=media_id,expected_origins=origins)
            except HACommandUncertain:
                self._resume.pop(session_id,None)
                self._resume_confirmation.pop(session_id,None)
                with STORAGE_LOCK,self.session_factory() as session:
                    row = session.get(CastSessionRecord,session_id)
                    self._unknown(row,'Playback control outcome unknown')
                    session.commit()
            except HAError as error:
                raise PlaybackError(str(error)) from None
            else:
                if action != 'volume':
                    pending = self._resume.pop(session_id, None)
                    confirmation = self._resume_confirmation.pop(session_id, None)
                    if pending is not None or confirmation is not None:
                        with STORAGE_LOCK, self.session_factory.begin() as session:
                            row = session.get(CastSessionRecord, session_id)
                            row.reason = "Resume was interrupted by a playback control"
            return self.get(session_id)

    @staticmethod
    async def _ordered_write(operation, *args):
        # The caller holds _commands. Finish the database step before releasing
        # that ordering constraint, including during monitor shutdown.
        task = asyncio.create_task(asyncio.to_thread(operation, *args))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    def _record_event(self, event):
        with STORAGE_LOCK,self.session_factory() as session:
            query = select(CastSessionRecord).where(CastSessionRecord.active.is_(True))
            if event.entity_id is None or self._sync_lost:
                self._resume.clear()
                self._resume_confirmation.clear()
                for row in session.scalars(query):
                    self._unknown(row,'Receiver event stream disconnected or checkpoint unavailable')
                session.commit()
                self._sync_lost = False
                return None
            row = session.scalar(query.where(CastSessionRecord.receiver_id==event.entity_id))
            if row is None:
                return None
            observed = event.updated_at.astimezone(UTC).replace(tzinfo=None) if event.updated_at and event.updated_at.tzinfo else None
            if observed is not None and (observed <= row.started_at or
                    (row.observed_at is not None and observed <= row.observed_at) or
                    (row.loss_at is not None and observed <= row.loss_at)):
                return None
            origins = json.loads(row.origins_json)
            departure = (event.registry_id == row.registry_id and observed is not None and
                event.state == 'idle' and event.previous_state in ACTIVE_STATES and
                matches_media(event.previous_media_id,row.media_id,origins) and
                (event.media_id is None or matches_media(event.media_id,row.media_id,origins)))
            if row.status == 'unknown':
                self._resume.pop(row.id,None)
                self._resume_confirmation.pop(row.id,None)
                # Never rewrite unknown history as confirmed playback. A
                # later exact departure may only release the deletion pin.
                if departure:
                    row.active,row.reason,row.updated_at = False,'Receiver left exact media; earlier continuity unknown',now()
                else:
                    if observed is not None:
                        row.observed_at = observed
                    else:
                        self._unknown(row,"Receiver observation undated")
                    session.commit()
                    return None
            elif (event.registry_id != row.registry_id or observed is None or
                    event.state in ('unknown','unavailable','off','standby')):
                self._unknown(row,'Receiver identity or playback state unknown',observed=observed)
            elif (row.status == 'starting' and event.state in ('idle','on') and event.media_id is None):
                # Cast may report idle while the receiver app launches.
                # There is still no evidence of playing or completion.
                row.updated_at = now()
            elif event.state in ACTIVE_STATES and matches_media(event.media_id,row.media_id,origins):
                if row.status == 'starting':
                    row.reason = None
                row.status = event.state
                sample = position_stamp(row,event,observed)
                previous = row.position_observed_at
                valid = sample is not None and valid_sample(event.position,event.duration)
                # A repeated identical sample may be displayed but never
                # counted as a new watch observation. Conflicts are unknown.
                current = valid and (previous is None or sample > previous or
                    (sample == previous and row.position == event.position and row.duration == event.duration))
                row.duration = event.duration if event.duration and math.isfinite(event.duration) and event.duration > 0 else None
                row.position = event.position if current else None
                row.updated_at = now()
            elif departure and row.status in ACTIVE_STATES:
                row.status,row.active,row.reason = 'ended',False,'Receiver left verified playback; completion not established'
                row.position=row.duration=None
                row.updated_at=now()
            else:
                self._unknown(row,'Receiver media identity or playback continuity unknown',observed=observed)
            if observed is not None:
                row.observed_at=observed
            seek = None
            if row.active and row.status in ACTIVE_STATES:
                progress = ProgressService(session)
                checkpoint = self._resume.get(row.id)
                confirmation = self._resume_confirmation.get(row.id)
                if checkpoint is not None:
                    row.reason = "Waiting for verified resume position"
                    if (row.status in ("playing","paused") and row.duration is not None and row.position is not None):
                        self._resume.pop(row.id,None)
                        current = progress.get(row.profile_id,self._public(row).ref)
                        if (current == checkpoint and row.duration == checkpoint.duration and
                                event.supported_features & FEATURES["seek"]):
                            seek = (row.receiver_id,checkpoint.position,row.registry_id,row.media_id,origins,checkpoint)
                        else:
                            row.reason = "Resume unavailable: checkpoint or receiver duration/seek support changed"
                    # Buffering and initial play never overwrite the saved
                    # checkpoint; retain independent per-cast evidence.
                    progress.observe(self._public(row),event,commit=False,update_checkpoint=False)
                elif confirmation is not None:
                    checkpoint, sent_at = confirmation
                    current_checkpoint = progress.get(row.profile_id, self._public(row).ref)
                    confirmed = (current_checkpoint == checkpoint and row.status in ("playing", "paused") and
                                 row.duration == checkpoint.duration and
                                 row.position is not None and sample is not None and sample >= sent_at and
                                 (previous is None or sample > previous) and
                                 checkpoint.position - 1 <= row.position <=
                                 checkpoint.position + 1 + (sample - sent_at).total_seconds())
                    if current_checkpoint != checkpoint or confirmed:
                        self._resume_confirmation.pop(row.id,None)
                        row.reason = ("Resumed from saved position" if confirmed else
                                      "Resume unavailable: saved checkpoint changed")
                        progress.observe(self._public(row),event,commit=False)
                    else:
                        row.reason = "Resume not yet confirmed; saved checkpoint retained"
                        progress.observe(self._public(row),event,commit=False,update_checkpoint=False)
                else:
                    progress.observe(self._public(row),event,commit=False)
            elif row.status != "starting":
                self._resume.pop(row.id,None)
                self._resume_confirmation.pop(row.id,None)
            session.commit()
            return self._public(row), seek

    def _resume_failure(self, session_id, uncertain):
        self._resume_confirmation.pop(session_id, None)
        with STORAGE_LOCK, self.session_factory() as session:
            row = session.get(CastSessionRecord, session_id)
            if uncertain:
                self._unknown(row, "Resume seek outcome unknown; no automatic retry")
            else:
                row.reason = "Resume seek unavailable; saved checkpoint retained"
            session.commit()
            return self._public(row)

    async def observe(self,event: PlayerState) -> CastSession | None:
        """Persist only matching, ordered observations; no completion inference.

        Task 8 can consume the returned exact item/ref/session observation. A
        disconnected, replaced or mismatching stream is unknown and sticky:
        no position or duration can be attributed after continuity is lost.
        """
        async with self._commands:
            await self._observe_remote(event)
            recorded = await self._ordered_write(self._record_event, event)
            if recorded is None:
                return None
            result, seek = recorded
            if seek:
                receiver,position,registry,media_id,origins,checkpoint = seek
                sent_at = now()
                try:
                    await self.ha.control(receiver,"seek",position,expected_registry=registry,
                                          expected_media=media_id,expected_origins=origins)
                except HACommandUncertain:
                    result = await self._ordered_write(self._resume_failure, result.id, True)
                except HAError:
                    result = await self._ordered_write(self._resume_failure, result.id, False)
                else:
                    # Suppress pre-seek samples only after actual dispatch was
                    # acknowledged. A known no-dispatch/refusal preserves the
                    # initial checkpoint but allows subsequent real progress.
                    self._resume_confirmation[result.id] = (checkpoint, sent_at)
            return result

    async def monitor(self):
        continuity_lost = False
        async for event in self.ha.events():
            try:
                if continuity_lost:
                    await self.observe(PlayerState(None))
                    continuity_lost = False
                await self.observe(event)
            except SQLAlchemyError:
                continuity_lost = True
                await asyncio.sleep(1)

    def _sync_snapshots(self, cursor):
        with self.session_factory() as session:
            return session.execute(select(CastSessionRecord.id, CastSessionRecord.receiver_id,
                CastSessionRecord.updated_at).where(CastSessionRecord.active.is_(True),
                CastSessionRecord.status != "unknown").order_by(
                CastSessionRecord.id <= cursor, CastSessionRecord.id).limit(4)).all()

    def _record_sync(self, session_id, version, event):
        with STORAGE_LOCK,self.session_factory() as session:
            row = session.get(CastSessionRecord,session_id)
            if row is None or not row.active or row.updated_at != version or row.status == "unknown":
                return
            stamp = event.updated_at.astimezone(UTC).replace(tzinfo=None) if (
                event and event.updated_at and event.updated_at.tzinfo) else None
            if stamp is not None and (stamp <= row.started_at or
                    (row.observed_at and stamp < row.observed_at)):
                return
            unknown = (event is None or stamp is None or event.registry_id != row.registry_id or
                       event.state in ("unknown","unavailable","off","standby") or
                       (event.state in ACTIVE_STATES and not matches_media(
                           event.media_id,row.media_id,json.loads(row.origins_json))))
            if unknown:
                self._resume.pop(row.id,None)
                self._resume_confirmation.pop(row.id,None)
                self._unknown(row,"Periodic receiver continuity check unavailable or mismatched",observed=stamp)
                boundary = stamp or row.loss_at
                row.observed_at = max(row.observed_at or boundary,boundary)
                session.commit()

    async def sync_once(self):
        """Bounded receiver reconciliation without overtaking ordered WS events.

        The event path already durably checkpoints every verified observation.
        A REST snapshot has no previous-state proof and may be ahead of queued
        WS events, so it can invalidate but never advance watch progress or
        release a pin. Check up to four sessions per tick, rotating fairly.
        """
        snapshots = await asyncio.to_thread(self._sync_snapshots, self._sync_cursor)
        for session_id,receiver,version in snapshots:
            self._sync_cursor = session_id
            try:
                async with asyncio.timeout(10):
                    event = await self.ha.receiver_state(receiver)
            except (TimeoutError,HAError):
                event = None
            async with self._commands:
                await self._ordered_write(self._record_sync, session_id, version, event)

    async def sync_worker(self):
        while True:
            await asyncio.sleep(30)
            try:
                await self.sync_once()
            except SQLAlchemyError:
                # Event monitor persists unknown on its next successful write;
                # an inaccessible database is already fail-closed for deletion.
                self._sync_lost = True
                try:
                    await self.observe(PlayerState(None))
                except SQLAlchemyError:
                    pass
