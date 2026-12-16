import { useState } from "react";
import { Link } from "react-router-dom";
import { errorText } from "../api/client";
import { streamingAction } from "../api/streaming";
import { useResource } from "../api/useResource";
import type { Receiver, ReceiverSelection } from "../types";
import { CastSelector } from "./CastSelector";
import { Loading, Notice } from "./ui";

type Account = { enabled: boolean; can_manage: boolean };
const stopFeature = 4096;

export default function FlixtorDirectCast({ active, movieId, preferred }: {
  active: boolean;
  movieId: number;
  preferred?: ReceiverSelection | null;
}) {
  const account = useResource<Account>(active ? "settings/flixtor" : null);
  const eligible = active && !account.error && account.data?.can_manage === true && account.data.enabled;
  const receivers = useResource<Receiver[]>(eligible ? "receivers" : null, 30000);
  const [choice, setChoice] = useState<ReceiverSelection | null>();
  const identity = choice === undefined ? preferred : choice;
  const selected = receivers.data?.find(receiver => receiver.entity_id === identity?.entity_id
    && receiver.registry_id === identity.registry_id);
  const [nativeReceiver, setNativeReceiver] = useState<ReceiverSelection | null>(null);
  const nativePlayer = !!selected && selected.entity_id === nativeReceiver?.entity_id
    && selected.registry_id === nativeReceiver.registry_id;
  const [busy, setBusy] = useState(false);
  const [requested, setRequested] = useState(false);
  const [error, setError] = useState("");
  const ready = !!selected && ["idle", "off", "on"].includes(selected.state);
  const playing = !!selected && ["playing", "paused", "buffering"].includes(selected.state);
  const canReplace = playing && !!(selected.supported_features & stopFeature);
  const canCast = eligible && (ready || canReplace) && !receivers.error && !busy && !requested;

  async function cast() {
    if (!canCast || !selected) return;
    setBusy(true);
    setError("");
    try {
      const result = await streamingAction<{ status: string }>("flixtor/cast", "POST", {
        kind: "movie", id: movieId,
        receiver_id: selected.entity_id, registry_id: selected.registry_id,
        ...(nativePlayer ? { native_player: true } : {}),
        ...(canReplace ? { replace_playback: true } : {}),
      });
      if (result.status !== "requested") throw new Error("Unexpected Cast response.");
      setRequested(true);
      receivers.reload();
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setBusy(false);
    }
  }

  if (!active) return null;

  return (
    <div className="flixtor-direct-cast">
      {account.loading && <Loading label="Checking Flixtor account…" />}
      <Notice message={account.error} retry={account.reload} />
      {account.data?.can_manage === false && (
        <p className="hint">A Home Assistant administrator can request direct Cast.</p>
      )}
      {account.data?.can_manage === true && !account.data.enabled && (
        <p className="hint">Save and enable a Flixtor account in Settings before casting.</p>
      )}
      {eligible && (
        <>
          <CastSelector label="Playback target" devices={receivers.data ?? []}
            value={selected?.registry_id ?? ""}
            preferredId={receivers.data?.find(receiver => receiver.entity_id === preferred?.entity_id
              && receiver.registry_id === preferred.registry_id)?.registry_id}
            onChange={id => {
              setNativeReceiver(null);
              setChoice(receivers.data?.find(receiver => receiver.registry_id === id) ?? null);
            }}
            loading={receivers.loading} error={receivers.error} reload={receivers.reload}
            emptyMessage="No eligible Cast devices found." />
          {selected && (
            <label className="inline">
              <input type="checkbox" checked={nativePlayer} disabled={busy || requested}
                onChange={event => setNativeReceiver(event.target.checked ? selected : null)} />
              Receiver uses a native player (mpv or VLC)
            </label>
          )}
          {selected && !ready && !canReplace && (
            <p className="hint">Stop playback on the receiver before casting.</p>
          )}
          <div className="button-row">
            <button type="button" className="primary" disabled={!canCast} onClick={() => void cast()}>
              {busy ? "Preparing Cast…" : canReplace ? "Stop playback and cast" : "Cast movie (experimental)"}
            </button>
          </div>
        </>
      )}
      {requested && <>
        <p role="status">Cast requested. Check the TV for playback.</p>
        <Link to="/now-playing">Open Now Playing</Link>
      </>}
      <Notice message={error} />
    </div>
  );
}
