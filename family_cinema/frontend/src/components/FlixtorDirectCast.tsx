import { useState, type ReactNode } from "react";
import { errorText } from "../api/client";
import { streamingAction } from "../api/streaming";
import { useResource } from "../api/useResource";
import { useOpenRemote } from "../useOpenRemote";
import type { MediaRef, Progress, Receiver, ReceiverSelection, SubtitleOptions } from "../types";
import { CastSelector, deviceState, isSelectableCastDevice } from "./CastSelector";
import SubtitlePicker from "./SubtitlePicker";
import { Notice, startingTv, time, useTvMemory } from "./ui";

const stopFeature = 4096;
const readyStates = ["idle", "off", "on"];

/** The cast request for a movie or one exact episode; the backend resolves the stream. */
export function flixtorSelection(media: MediaRef) {
  return "series" in media
    ? { kind: "tv", id: media.series.tmdb_id, season: media.season, episode: media.episode }
    : { kind: media.kind, id: media.tmdb_id };
}

export default function FlixtorDirectCast({ active, media, preferred }: {
  active: boolean;
  media: MediaRef;
  preferred?: ReceiverSelection | null;
}) {
  const ref = JSON.stringify(media);
  const { data: progress } = useResource<Progress>(active ? "progress?" + new URLSearchParams({ ref }) : null);
  const { lastSubtitles, rememberSubtitles } = useTvMemory();
  const subtitles = useResource<SubtitleOptions>(active ? "flixtor/subtitles/" + subtitlePath(media) : null);
  const options = Array.isArray(subtitles.data?.choices) ? subtitles.data : undefined;
  // undefined until the user picks; then their choice wins over the remembered one.
  const [picked, setPicked] = useState<string | null | undefined>();
  const remembered = lastSubtitles && options?.choices.some(choice => choice.label === lastSubtitles)
    ? lastSubtitles : null;
  const chosen = options?.available ? (picked === undefined ? remembered : picked) : null;
  const sendable = picked !== undefined ? picked : options?.available ? remembered : null;
  return <ProviderCastControls active={active} provider="flixtor"
    selection={{ ...flixtorSelection(media), ...(sendable ? { subtitles: sendable } : {}) }}
    label={"series" in media ? "Cast episode (experimental)" : "Cast movie (experimental)"} preferred={preferred}
    savedPosition={progress?.status === "partial" && (progress.source == null || progress.source === "flixtor")
      ? progress.position : null}
    onCast={() => { if (picked !== undefined) rememberSubtitles(picked); }}
    extra={<SubtitlePicker value={chosen} onChange={setPicked} options={options}
      loading={subtitles.loading} error={subtitles.error} /> } />;
}

function subtitlePath(media: MediaRef) {
  return "series" in media
    ? "tv/" + media.series.tmdb_id + "?" + new URLSearchParams({
      season: String(media.season), episode: String(media.episode) })
    : media.kind + "/" + media.tmdb_id;
}

export function ProviderCastControls({
  active, provider, selection, label, preferred, savedPosition, requireResume, onBusyChange, onCast, extra,
}: {
  active: boolean;
  provider: "flixtor" | "plex" | "jellyfin";
  selection: Record<string, unknown>;
  label: string;
  preferred?: ReceiverSelection | null;
  savedPosition?: number | null;
  requireResume?: boolean;
  onBusyChange?: (busy: boolean) => void;
  /** Called after a cast was accepted. */
  onCast?: () => void;
  /** Extra controls shown above the cast button. */
  extra?: ReactNode;
}) {
  const openRemote = useOpenRemote();
  const { lastTv, remember: rememberTv } = useTvMemory();
  const receivers = useResource<Receiver[]>(active ? "receivers" : null, 30000);
  const [choice, setChoice] = useState<ReceiverSelection | null>();
  const preferredReceiver = receivers.data?.find(receiver => receiver.entity_id === preferred?.entity_id
    && receiver.registry_id === preferred.registry_id);
  // Start from the TV last used here, else the household one, only while it can take a cast:
  // never offline, and never busy with something someone else may be watching.
  const fallback = startingTv(receivers.data, [lastTv, preferred]);
  const selected = choice === undefined ? fallback : receivers.data?.find(receiver =>
    receiver.entity_id === choice?.entity_id && receiver.registry_id === choice.registry_id);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [resume, setResume] = useState(true);
  const ready = !!selected && readyStates.includes(selected.state);
  const playing = !!selected && ["playing", "paused", "buffering"].includes(selected.state);
  const canReplace = playing && !!(selected.supported_features & stopFeature);
  const canCast = active && (ready || canReplace) && !receivers.error && !busy;

  async function cast() {
    if (!canCast || !selected) return;
    setBusy(true);
    onBusyChange?.(true);
    setError("");
    try {
      const result = await streamingAction<{ status: string; session_id: string }>(provider + "/cast", "POST", {
        ...selection,
        receiver_id: selected.entity_id, registry_id: selected.registry_id,
        native_player: true,
        ...(canReplace ? { replace_playback: true } : {}),
        ...(requireResume ? { resume: true } : savedPosition == null ? {}
          // Flixtor resumes by default; Plex and Jellyfin only when asked.
          : provider !== "flixtor" ? (resume ? { resume: true } : {}) : (!resume ? { resume: false } : {})),
      });
      if (result.status !== "requested" || !result.session_id) throw new Error("Unexpected Cast response.");
      rememberTv(selected);
      onCast?.();
      openRemote(result.session_id);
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
        preferredId={preferredReceiver?.registry_id}
        onChange={id => setChoice(receivers.data?.find(receiver => receiver.registry_id === id) ?? null)}
        loading={receivers.loading} error={receivers.error} reload={receivers.reload}
        emptyMessage="No eligible Cast devices found." />
      {selected && !ready && !canReplace && (
        <p className="hint">{playing
          ? selected.name + " is busy and can't be stopped from here. Stop it on the TV, then cast."
          : selected.name + " isn't ready. Check that it's turned on, or choose another device."}</p>
      )}
      {choice === undefined && preferredReceiver && !fallback && (
        <p className="hint">{isSelectableCastDevice(preferredReceiver.state)
          ? preferredReceiver.name + " is " + deviceState(preferredReceiver.state).toLowerCase() + (preferredReceiver.supported_features & stopFeature
            ? ". Choose it to replace what's playing, or choose another device."
            : ". Stop it on the TV, or choose another device.")
          : preferredReceiver.name + " is " + deviceState(preferredReceiver.state).toLowerCase() + ". Turn it on or choose another device."}</p>
      )}
      {canReplace && (
        <p className="hint warning-text" role="status">
          {selected.name} is {deviceState(selected.state).toLowerCase()}. Casting stops what's on that TV now.
        </p>
      )}
      {savedPosition != null && (
        <label><input type="checkbox" checked={resume} disabled={busy}
          onChange={event => setResume(event.target.checked)} /> Resume from {time(savedPosition)}</label>
      )}
      {extra}
      <div className="button-row">
        <button type="button" className="primary" disabled={!canCast} onClick={() => void cast()}>
          {busy ? "Preparing Cast…" : canReplace ? (requireResume ? "Stop playback and resume" : "Stop playback and cast") : label}
        </button>
      </div>
      <Notice message={error} />
    </div>
  );
}
