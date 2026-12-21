"""Receiver-confirmed snapshots for provider casts started in Family Cinema."""
import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from typing import Callable, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .ha import ACTIVE_STATES, FEATURES, HAAdapter, HAError
from .models import EpisodeRef, TitleRef, WatchProgress
from .remote_media import RemoteCastIdentity


RemoteAction = Literal[
    "play", "pause", "stop", "seek", "skip_back", "skip_forward", "volume_down", "volume_up", "mute",
]
RemoteStatus = Literal["requested", "playing", "paused", "buffering", "unavailable", "ended"]
RemoteProvider = Literal["flixtor", "plex", "jellyfin"]
STARTING = "Waiting for the TV to confirm playback."
START_TIMEOUT = 45
END_VISIBLE_SECONDS = 90
OBSERVATION_INTERVAL = 1.5
# An episode counts as finished when the TV goes idle within this many seconds of its end.
FINISH_MARGIN = 60


class RemoteControl(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    action: RemoteAction
    position: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def seek_position(self):
        if (self.position is not None) != (self.action == "seek"):
            raise ValueError("A position is required only for seek")
        return self


class SubtitleState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    available: bool
    active: str | None = None
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class RestartPoint:
    """A one-shot in-memory seek target for a replacing cast. Never saved as progress."""
    position: float
    duration: float


class RemoteCastView(BaseModel):
    id: str
    ref: TitleRef | EpisodeRef
    receiver_name: str
    status: RemoteStatus
    position: float | None = None
    duration: float | None = None
    volume: float | None = None
    muted: bool | None = None
    controls: tuple[RemoteAction, ...] = ()
    message: str | None = None
    subtitles: SubtitleState | None = None
    # The cast this one followed as the next episode, so an open remote can follow along.
    previous_id: str | None = None
    # Why the next episode did not start by itself after this one finished.
    autoplay_message: str | None = None


@dataclass(frozen=True)
class PlaybackSample:
    position: float
    duration: float
    sampled_at: datetime
    playing: bool

    def finished_by(self, stamp: datetime) -> bool:
        """Whether playback had reached the end when the TV reported stamp."""
        elapsed = max(0.0, (stamp - self.sampled_at).total_seconds()) if self.playing else 0.0
        return self.duration - min(self.position + elapsed, self.duration) <= FINISH_MARGIN


class RemoteCast:
    """An in-memory claim. Receiver state and controls carry no temporary media URL."""

    def __init__(self, owner: str, ref: TitleRef | EpisodeRef, receiver_id: str, identity: RemoteCastIdentity,
                 provider: RemoteProvider = "flixtor", revoke: Callable[[], None] | None = None,
                 checkpoint: WatchProgress | None = None, subtitles: SubtitleState | None = None, *,
                 native_player: bool = False, restart: RestartPoint | None = None, session_id: str | None = None,
                 source_id: str | None = None, previous_id: str | None = None):
        self.owner = owner
        self.receiver_id = receiver_id
        self.identity = identity
        self.provider = provider
        self.revoke = revoke
        self.checkpoint = checkpoint
        self.native_player = native_player
        self.restart = restart
        # While a replacing cast is being requested, show the start message instead of the stop.
        self.restarting = False
        self.resume_attempted = False
        self.seek_sent_at: datetime | None = None
        self.resume_message: str | None = None
        self.progress_observed_at: datetime | None = None
        self.progress_ended = False
        # The Plex or Jellyfin server the item came from, so the next episode comes from the same one.
        self.source_id = source_id
        self.previous_id = previous_id
        self.last_sample: PlaybackSample | None = None
        # Stop from the remote, or a next episode already requested, rules out auto-play.
        self.stopped_by_user = False
        self.advanced = False
        self.finish_handled = False
        self.autoplay_message: str | None = None
        self.view = RemoteCastView(id=session_id or uuid4().hex, ref=ref, receiver_name=receiver_id,
                                   status="requested", message=STARTING, subtitles=subtitles)
        self._started = monotonic()
        self._last_read = -OBSERVATION_INTERVAL
        self.observed_at: datetime | None = None
        self._command_at: datetime | None = None
        self._ended: float | None = None
        self._observation = asyncio.Lock()

    def expired(self) -> bool:
        return self._ended is not None and monotonic() - self._ended >= END_VISIBLE_SECONDS

    def _status(self, status: RemoteStatus, message: str) -> None:
        self.view = RemoteCastView(id=self.view.id, ref=self.view.ref, receiver_name=self.view.receiver_name,
                                   status=status, message=message, subtitles=self.view.subtitles)
        if status == "ended":
            self._ended = monotonic()
            self.release_media()

    def begin_restart(self) -> None:
        self.restarting = True
        self.view = RemoteCastView(id=self.view.id, ref=self.view.ref, receiver_name=self.view.receiver_name,
                                   status="requested", message=STARTING, subtitles=self.view.subtitles)

    def cancel_restart(self) -> None:
        self.restarting = False
        self._last_read = -OBSERVATION_INTERVAL

    def public_view(self) -> RemoteCastView:
        return self.view.model_copy(update={"previous_id": self.previous_id,
                                            "autoplay_message": self.autoplay_message})

    def claim_next(self) -> bool:
        """Claim the one move on to the next episode this cast allows."""
        if self.advanced or self.restarting:
            return False
        self.advanced = True
        return True

    def release_next(self) -> None:
        """Allow the next episode to be requested again after a start failed."""
        self.advanced = False

    @property
    def ended(self) -> bool:
        return self._ended is not None

    def release_media(self) -> None:
        if self.revoke is not None:
            self.revoke()
            self.revoke = None

    async def refresh(self, ha: HAAdapter) -> RemoteCastView:
        async with self._observation:
            if (self._ended is not None or self.restarting or
                    monotonic() - self._last_read < OBSERVATION_INTERVAL):
                return self.view
            try:
                state = await ha.receiver_state(self.receiver_id, feature=0)
            except HAError:
                if self.observed_at is not None:
                    self._status("unavailable", "Connection to the TV is unavailable. Check the TV.")
                elif monotonic() - self._started >= START_TIMEOUT:
                    self._status("ended", "The TV did not confirm playback. Check the TV.")
                return self.view
            finally:
                self._last_read = monotonic()

            self.view.receiver_name = state.name or self.receiver_id
            if state.registry_id != self.identity.registry_id:
                self._status("ended", "The Cast receiver changed.")
                return self.view
            stamp = state.updated_at
            if state.state in ACTIVE_STATES and self.identity.matches(state.registry_id, state.media_id, stamp):
                if self.observed_at is not None and (stamp is None or stamp < self.observed_at):
                    self._status("unavailable", "The TV sent an older playback update.")
                    return self.view
                now = datetime.now(UTC)
                if (self._command_at is not None and (now - self._command_at).total_seconds() < 3 and
                        (stamp is None or stamp <= self._command_at)):
                    return self.view
                self._command_at = None
                self.observed_at = stamp
                position = state.current_position(now)
                duration = state.duration if state.duration and state.duration > 0 else None
                controls: list[RemoteAction] = []
                if state.state == "playing" and state.supported_features & FEATURES["pause"]:
                    controls.append("pause")
                if state.state == "paused" and state.supported_features & FEATURES["play"]:
                    controls.append("play")
                if state.supported_features & FEATURES["stop"]:
                    controls.append("stop")
                if duration is not None and state.supported_features & FEATURES["seek"]:
                    controls.append("seek")
                    if position is not None:
                        controls.extend(("skip_back", "skip_forward"))
                if state.volume is not None and state.supported_features & FEATURES["volume"]:
                    controls.extend(("volume_down", "volume_up"))
                if state.muted is not None and state.supported_features & FEATURES["mute"]:
                    controls.append("mute")
                self.view = RemoteCastView(id=self.view.id, ref=self.view.ref, receiver_name=self.view.receiver_name,
                                           status=state.state, position=position, duration=duration,
                                           volume=state.volume, muted=state.muted, controls=tuple(controls),
                                           message=self.resume_message, subtitles=self.view.subtitles)
            elif self.observed_at is not None:
                if stamp is None or stamp < self.observed_at:
                    self._status("unavailable", "Playback on the TV could not be verified.")
                else:
                    self._status("ended", "The TV is no longer playing this cast.")
            elif monotonic() - self._started >= START_TIMEOUT:
                self._status("ended", "The TV did not confirm this cast. Check the TV.")
            return self.view

    async def command_result(self, message: str, *, sent_at: datetime | None = None) -> None:
        async with self._observation:
            if self._ended is None:
                self._status("unavailable", message)
                self._command_at = sent_at
                self._last_read = -OBSERVATION_INTERVAL
