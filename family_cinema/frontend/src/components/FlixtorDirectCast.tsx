import { useState } from "react";
import { Link } from "react-router-dom";
import { errorText } from "../api/client";
import { streamingAction } from "../api/streaming";
import { useResource } from "../api/useResource";
import type { Progress, Receiver, ReceiverSelection } from "../types";
import { CastSelector } from "./CastSelector";
import { Notice, time } from "./ui";

const stopFeature = 4096;

export default function FlixtorDirectCast({ active, movieId, preferred }: {
  active: boolean;
  movieId: number;
  preferred?: ReceiverSelection | null;
}) {
  const ref = JSON.stringify({ kind: "movie", tmdb_id: movieId });
  const { data: progress } = useResource<Progress>(active ? "progress?" + new URLSearchParams({ ref }) : null);
  return <ProviderCastControls active={active} provider="flixtor"
    selection={{kind: "movie", id: movieId}} label="Cast movie (experimental)" preferred={preferred}
    savedPosition={progress?.status === "partial" && (progress.source == null || progress.source === "flixtor")
      ? progress.position : null} />;
}

export function ProviderCastControls({
  active, provider, selection, label, preferred, savedPosition, requireResume, onBusyChange,
}: {
  active: boolean;
  provider: "flixtor" | "plex";
  selection: Record<string, unknown>;
  label: string;
  preferred?: ReceiverSelection | null;
  savedPosition?: number | null;
  requireResume?: boolean;
  onBusyChange?: (busy: boolean) => void;
}) {
  const receivers = useResource<Receiver[]>(active ? "receivers" : null, 30000);
  const [choice, setChoice] = useState<ReceiverSelection | null>();
  const identity = choice === undefined ? preferred : choice;
  const selected = receivers.data?.find(receiver => receiver.entity_id === identity?.entity_id
    && receiver.registry_id === identity.registry_id);
  const [busy, setBusy] = useState(false);
  const [requested, setRequested] = useState(false);
  const [error, setError] = useState("");
  const [resume, setResume] = useState(true);
  const ready = !!selected && ["idle", "off", "on"].includes(selected.state);
  const playing = !!selected && ["playing", "paused", "buffering"].includes(selected.state);
  const canReplace = playing && !!(selected.supported_features & stopFeature);
  const canCast = active && (ready || canReplace) && !receivers.error && !busy && !requested;

  async function cast() {
    if (!canCast || !selected) return;
    setBusy(true);
    onBusyChange?.(true);
    setError("");
    try {
      const result = await streamingAction<{ status: string }>(provider + "/cast", "POST", {
        ...selection,
        receiver_id: selected.entity_id, registry_id: selected.registry_id,
        native_player: true,
        ...(canReplace ? { replace_playback: true } : {}),
        ...(requireResume ? { resume: true } : savedPosition != null && !resume ? { resume: false } : {}),
      });
      if (result.status !== "requested") throw new Error("Unexpected Cast response.");
      setRequested(true);
      receivers.reload();
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setBusy(false);
      onBusyChange?.(false);
    }
  }

  if (!active) return null;

  return (
    <div className={provider + "-direct-cast"}>
      <CastSelector label="Playback target" devices={receivers.data ?? []}
        value={selected?.registry_id ?? ""}
        preferredId={receivers.data?.find(receiver => receiver.entity_id === preferred?.entity_id
          && receiver.registry_id === preferred.registry_id)?.registry_id}
        onChange={id => setChoice(receivers.data?.find(receiver => receiver.registry_id === id) ?? null)}
        loading={receivers.loading} error={receivers.error} reload={receivers.reload}
        emptyMessage="No eligible Cast devices found." />
      {selected && !ready && !canReplace && (
        <p className="hint">Stop playback on the receiver before casting.</p>
      )}
      {savedPosition != null && !requested && (
        <label><input type="checkbox" checked={resume} disabled={busy}
          onChange={event => setResume(event.target.checked)} /> Resume from {time(savedPosition)}</label>
      )}
      <div className="button-row">
        <button type="button" className="primary" disabled={!canCast} onClick={() => void cast()}>
          {busy ? "Preparing Cast…" : canReplace ? (requireResume ? "Stop playback and resume" : "Stop playback and cast") : label}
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
