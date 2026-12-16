import { useState } from "react";
import { errorText } from "../api/client";
import { streamingAction } from "../api/streaming";
import { useResource } from "../api/useResource";
import type { Receiver, ReceiverSelection, TitleRef } from "../types";
import { CastSelector } from "./CastSelector";
import { Loading, Notice } from "./ui";

type Account = { enabled: boolean; can_manage: boolean };

export default function FlixtorDirectCast({ title, preferred }: {
  title: TitleRef;
  preferred?: ReceiverSelection | null;
}) {
  const [expanded, setExpanded] = useState(false);
  const account = useResource<Account>(expanded ? "settings/flixtor" : null);
  const eligible = expanded && !account.error && account.data?.can_manage === true && account.data.enabled;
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
  const canCast = !!selected && ["idle", "off", "on"].includes(selected.state)
    && !!receivers.data && !receivers.error && !busy && !requested;

  async function cast() {
    if (!canCast || !selected) return;
    setBusy(true);
    setError("");
    try {
      const result = await streamingAction<{ status: string }>("flixtor/cast", "POST", {
        kind: "movie", id: title.tmdb_id,
        receiver_id: selected.entity_id, registry_id: selected.registry_id,
        ...(nativePlayer ? { native_player: true } : {}),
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

  return (
    <details className="flixtor-direct-cast" onToggle={event => setExpanded(event.currentTarget.open)}>
      <summary>Experimental direct Cast</summary>
      <p className="hint">
        Movies only. Family Cinema asks Flixtor for a Cast-enabled HLS stream and sends its
        short-lived URL to Home Assistant and your receiver. Playback, subtitles and progress
        are not verified or controlled here.
      </p>
      <p className="hint">
        The URL can appear in Home Assistant receiver state or diagnostics. If it expires or
        is restricted to a different network address, use Open in Flixtor instead.
      </p>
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
          <CastSelector label="Cast receiver" devices={receivers.data ?? []}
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
          {selected && !["idle", "off", "on"].includes(selected.state) && (
            <p className="hint">The selected receiver is already in use.</p>
          )}
          <div className="button-row">
            <button type="button" className="primary" disabled={!canCast} onClick={() => void cast()}>
              {busy ? "Resolving stream…" : "Cast movie (experimental)"}
            </button>
          </div>
        </>
      )}
      {requested && <p role="status">Cast requested. Check the TV; playback is not confirmed.</p>}
      <Notice message={error} />
    </details>
  );
}
