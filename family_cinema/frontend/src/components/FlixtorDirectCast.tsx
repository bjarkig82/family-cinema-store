import { useState } from "react";
import { Link } from "react-router-dom";
import { errorText } from "../api/client";
import { streamingAction } from "../api/streaming";
import { useResource } from "../api/useResource";
import type { Receiver, ReceiverSelection } from "../types";
import { CastSelector } from "./CastSelector";
import { Notice } from "./ui";

const stopFeature = 4096;

export default function FlixtorDirectCast({ active, movieId, preferred }: {
  active: boolean;
  movieId: number;
  preferred?: ReceiverSelection | null;
}) {
  return <ProviderCastControls active={active} provider="flixtor"
    selection={{kind: "movie", id: movieId}} label="Cast movie (experimental)" preferred={preferred} />;
}

export function ProviderCastControls({ active, provider, selection, label, preferred }: {
  active: boolean;
  provider: "flixtor" | "plex";
  selection: Record<string, unknown>;
  label: string;
  preferred?: ReceiverSelection | null;
}) {
  const receivers = useResource<Receiver[]>(active ? "receivers" : null, 30000);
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
  const canCast = active && (ready || canReplace) && !receivers.error && !busy && !requested;

  async function cast() {
    if (!canCast || !selected) return;
    setBusy(true);
    setError("");
    try {
      const result = await streamingAction<{ status: string }>(provider + "/cast", "POST", {
        ...selection,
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
    <div className={provider + "-direct-cast"}>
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
          {busy ? "Preparing Cast…" : canReplace ? "Stop playback and cast" : label}
        </button>
      </div>
      {requested && <>
        <p role="status">Cast requested. Check the TV for playback.</p>
        <Link to="/now-playing">Open Now Playing</Link>
      </>}
      <Notice message={error} />
    </div>
  );
}
