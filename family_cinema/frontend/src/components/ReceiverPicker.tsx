import { useState } from "react";
import { useResource } from "../api/useResource";
import { errorText, send } from "../api/client";
import { type Receiver, type ReceiverSelection, type CastSession } from "../types";
import { useOpenRemote } from "../useOpenRemote";
import { Icon, Loading, Notice, human, startingTv, time, useTvMemory } from "./ui";
import { CastSelector, deviceState, isSelectableCastDevice } from "./CastSelector";

export function useCast(preferred?: ReceiverSelection | null, enabled = true, trackedSessionId?: string) {
  const openRemote = useOpenRemote();
  const { lastTv, remember: rememberTv } = useTvMemory();
  const receivers = useResource<Receiver[]>(enabled ? "receivers" : null, 30000);
  const sessions = useResource<CastSession[]>(enabled ? "playback" : null, 5000);
  const [choice, setChoice] = useState<ReceiverSelection | null>();
  // Start from the TV last used here, else the household one, but only while it is free.
  const identity = choice === undefined ? startingTv(receivers.data, [lastTv, preferred]) : choice;
  const selected = receivers.data?.find(
    (r) => !!identity && r.entity_id === identity.entity_id && r.registry_id === identity.registry_id,
  );
  const [command, setCommand] = useState("");
  const [error, setError] = useState("");
  const [last, setLast] = useState<CastSession>();
  const sessionId = trackedSessionId ?? last?.id;
  const active = sessions.data ?? [];
  const pollStatus = trackedSessionId
    ? active.some(session => session.id === trackedSessionId)
    : last && !["ended", "failed"].includes(last.status);
  const status = useResource<CastSession>(
    sessionId ? "playback/" + encodeURIComponent(sessionId) : null,
    pollStatus ? 4000 : 0,
  );
  const snapshot = status.data?.id === sessionId ? status.data : last?.id === sessionId ? last : undefined;
  const unverified = (id: string) =>
    Boolean(
      sessions.error ||
        receivers.error ||
        ((snapshot?.id === id || sessionId === id) && status.error),
    );

  const canStart =
    !!selected &&
    ["idle", "off", "on"].includes(selected.state) &&
    sessions.data !== undefined &&
    !sessions.error &&
    !receivers.error &&
    !(
      snapshot?.receiver_id === selected.entity_id &&
      (snapshot.active || status.error)
    ) &&
    !active.some((s) => s.receiver_id === selected.entity_id && s.active) &&
    !command;
  async function start(id: string, resume = false, job = false) {
    if (!canStart || !selected) return;
    setCommand(
      "Verifying the complete file and receiver. This may take several minutes.",
    );
    setError("");
    try {
      const session = await send<CastSession>(
        job ? "playback/jobs/" + id + "/start" : "playback/start",
        "POST",
        {
          receiver_id: selected.entity_id,
          registry_id: selected.registry_id,
          resume,
          ...(job ? {} : { item_id: id }),
        },
      );
      setLast(session);
      rememberTv(selected);
      if (session.active && ["starting", "playing", "paused", "buffering"].includes(session.status)) {
        openRemote("local:" + session.id);
      }
    } catch (e) {
      setError(errorText(e));
    } finally {
      setCommand("");
      sessions.reload();
      receivers.reload();
    }
  }
  async function control(id: string, action: string, value?: number) {
    if (command || unverified(id)) return;
    setCommand("Waiting for receiver confirmation…");
    setError("");
    try {
      setLast(
        await send<CastSession>("playback/" + id + "/control", "POST", {
          action,
          ...(value === undefined ? {} : action === "volume" ? { volume_level: value } : { position: value }),
        }),
      );
      status.reload();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setCommand("");
      sessions.reload();
    }
  }
  async function releaseIdle(id: string) {
    if (command || unverified(id)) return;
    setCommand("Checking the original receiver…");
    setError("");
    try {
      setLast(await send<CastSession>("playback/" + id + "/release-idle", "POST"));
      status.reload();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setCommand("");
      sessions.reload();
    }
  }
  return {
    receivers,
    sessions,
    selected,
    preferred,
    setChoice,
    releaseIdle,
    command,
    error,
    canStart,
    start,
    control,
    snapshot,
    statusError: status.error,
    statusLoading: status.loading,
    checkStatus: status.reload,
    unverified,
  };
}
export type Cast = ReturnType<typeof useCast>;
export function ReceiverPicker({ cast }: { cast: Cast }) {
  const devices = cast.receivers.data ?? [];
  const preferred = devices.find(r => r.entity_id === cast.preferred?.entity_id && r.registry_id === cast.preferred.registry_id);
  return <CastSelector label="Cast receiver" devices={devices}
    value={cast.selected?.registry_id ?? ""} preferredId={preferred?.registry_id}
    onChange={id => cast.setChoice(devices.find(r => r.registry_id === id) ?? null)}
    loading={cast.receivers.loading} error={cast.receivers.error} reload={cast.receivers.reload}
    emptyMessage="No eligible Cast devices found." />;
}
function Session({ session, cast }: { session: CastSession; cast: Cast }) {
  const [seek, setSeek] = useState("");
  const [volume, setVolume] = useState("");
  const [detached, setDetached] = useState(false);
  const device = cast.receivers.data?.find(
    (r) => r.entity_id === session.receiver_id && (!session.registry_id || r.registry_id === session.registry_id),
  );
  const features = device?.supported_features ?? 0;
  const uncertain = cast.unverified(session.id) || (session.active && !!session.registry_id && !device);
  const disabled = uncertain || !!cast.command;
  const playing = ["playing", "paused", "buffering"].includes(session.status);
  return (
    <div className="session">
      <div className="inline">
        <strong>{device?.name ?? session.receiver_id}</strong>
        <span className="state">
          {uncertain ? "Current playback unknown" : human(session.status)}
        </span>
      </div>
      {uncertain && <p>Last known · {human(session.status)}</p>}
      {session.reason && (
        <p>
          {uncertain ? "Last report · " : ""}
          {session.reason}
        </p>
      )}
      {session.status === "waiting" && (
        <p>Cast again after the complete file is ready.</p>
      )}
      {session.status === "unknown" && (
        <p>Playback could not be verified. Check the receiver.</p>
      )}
      {session.position != null && (
        <p>
          {uncertain ? "Last known position · " : ""}
          {time(session.position)}
          {session.duration != null && " / " + time(session.duration)}
        </p>
      )}
      {session.active && (
        <div className="button-row">
          {session.status === "unknown" && (
            <button disabled={disabled} onClick={() => cast.releaseIdle(session.id)}>
              Verify idle receiver and release session
            </button>
          )}
          {(
            [
              ["pause", 1, session.status === "playing"],
              ["play", 16384, session.status === "paused"],
              ["stop", 4096, playing || session.status === "unknown"],
            ] as const
          ).map(
            ([action, bit, eligible]) =>
              !detached && eligible &&
              !!(features & bit) && (
                <button
                  key={action}
                  disabled={disabled}
                  onClick={() => cast.control(session.id, action)}
                >
                  {action[0].toUpperCase() + action.slice(1)}
                </button>
              ),
          )}
          {!detached && playing && !!(features & 2) && session.duration != null && (
            <form
              className="inline"
              onSubmit={(e) => {
                e.preventDefault();
                if (!disabled)
                  void cast.control(session.id, "seek", Number(seek));
              }}
            >
              <label>
                Seek (seconds)
                <input
                  disabled={disabled}
                  type="number"
                  required
                  min="0"
                  step="any"
                  max={session.duration}
                  value={seek}
                  onChange={(e) => setSeek(e.target.value)}
                />
              </label>
              <button disabled={disabled}>Seek</button>
            </form>
          )}
          {!detached && playing && !!session.registry_id && !!(features & 4) && (
            <form className="inline" onSubmit={e => {
              e.preventDefault();
              if (!disabled && volume !== "" && Number.isFinite(Number(volume)) && Number(volume) >= 0 && Number(volume) <= 100)
                void cast.control(session.id, "volume", Number(volume) / 100);
            }}>
              <label>Volume (%)
                <input disabled={disabled} type="number" required min="0" max="100" step="1"
                  value={volume} onChange={e => setVolume(e.target.value)} />
              </label>
              <button disabled={disabled}>Set volume</button>
            </form>
          )}
          {playing && !!session.registry_id && device && (
            <button type="button" disabled={disabled} onClick={() => setDetached(!detached)}>
              {detached ? "Reconnect controls" : "Disconnect controls"}
            </button>
          )}
          {detached && <p role="status">Controls disconnected in this view. This does not stop playback.</p>}
        </div>
      )}
    </div>
  );
}
export function PlaybackStatus({ cast, session }: { cast: Cast; session?: CastSession }) {
  const sessions = cast.sessions.data ?? [];
  const visible = session ? [session] : cast.snapshot
    ? [cast.snapshot, ...sessions.filter((s) => s.id !== cast.snapshot?.id)]
    : sessions;
  return (
    <>
      <Notice
        message={cast.error || cast.statusError || cast.sessions.error}
        retry={
          cast.statusError
            ? cast.checkStatus
            : cast.sessions.error
              ? cast.sessions.reload
              : undefined
        }
      />
      {cast.command && <Loading label={cast.command} />}
      {visible.map((s) => (
        <Session key={s.id} session={s} cast={cast} />
      ))}
    </>
  );
}
export function ReceiverPanel({ cast }: { cast: Cast }) {
  return (
    <div className="panel">
      <h2>
        <Icon name="cast" />
        Cast devices
      </h2>
      <p className="hint">Receivers on your Home Assistant network</p>
      <ReceiverPicker cast={cast} />
      <div className="device-list">
        {cast.receivers.data?.map((r) => (
          <button
            key={r.registry_id}
            aria-pressed={cast.selected?.entity_id === r.entity_id}
            disabled={cast.receivers.loading || Boolean(cast.receivers.error) || !isSelectableCastDevice(r.state)}
            onClick={() => cast.setChoice(r)}
          >
            <Icon name="tv" />
            <span>
              <strong>{r.name}</strong>
              <small>
                {cast.receivers.error ? "Last known · " : ""}
                {deviceState(r.state)}
              </small>
            </span>
            {cast.selected?.entity_id === r.entity_id && <Icon name="check" />}
          </button>
        ))}
      </div>
      <PlaybackStatus cast={cast} />
    </div>
  );
}
