import { useState } from "react";
import { errorText } from "../api/client";
import { streamingAction } from "../api/streaming";
import { useResource } from "../api/useResource";
import { BrowseTitleLink, useBrowseState, useRestoreBrowsePosition } from "../browseHistory";
import { Icon, Loading, Notice } from "../components/ui";
import { refLabel, titleOf, titlePath, type Detail, type MediaRef } from "../types";
import "./now-playing.css";

type Action = "play" | "pause" | "stop" | "seek" | "skip_back" | "skip_forward" |
  "volume_down" | "volume_up" | "mute";
type Status = "requested" | "playing" | "paused" | "buffering" | "unavailable" | "ended";

interface Cast {
  id: string;
  ref: MediaRef;
  receiver_name: string;
  status: Status;
  position: number | null;
  duration: number | null;
  volume: number | null;
  muted: boolean | null;
  controls: Action[];
  message: string | null;
}
type ProviderCast = Cast & { provider: "flixtor" | "plex" };

const stateLabel: Record<Status, string> = {
  requested: "Connecting",
  playing: "Playing",
  paused: "Paused",
  buffering: "Buffering",
  unavailable: "Playback unconfirmed",
  ended: "Ended",
};

const seekKeys = new Set(["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"]);

function formatTime(seconds: number | null) {
  if (seconds === null) return "—";
  const total = Math.floor(seconds);
  const minutes = Math.floor(total / 60);
  const sec = String(total % 60).padStart(2, "0");
  return minutes < 60 ? minutes + ":" + sec :
    Math.floor(minutes / 60) + ":" + String(minutes % 60).padStart(2, "0") + ":" + sec;
}

export default function NowPlaying() {
  const sessions = useResource<Cast[]>("flixtor/now-playing", 2000);
  const plex = useResource<Cast[]>("plex/now-playing", 2000);
  const [selected, setSelected] = useBrowseState("");
  const all: ProviderCast[] = [
    ...(sessions.data ?? []).map(cast => ({ ...cast, provider: "flixtor" as const })),
    ...(plex.data ?? []).map(cast => ({ ...cast, provider: "plex" as const })),
  ];
  const session = all.find(cast => cast.id === selected) ??
    all.find(cast => cast.status !== "ended") ?? all[0];
  const loading = sessions.loading || plex.loading;
  useRestoreBrowsePosition(!loading);
  const providerResource = session?.provider === "plex" ? plex : sessions;

  return (
    <section className="now-playing" aria-labelledby="now-playing-heading">
      <h1 id="now-playing-heading">Now Playing</h1>
      <Notice message={sessions.error} retry={sessions.reload} />
      <Notice message={plex.error} retry={plex.reload} />
      {loading && !session && <Loading label="Checking for a cast…" />}
      {!loading && !session && (
        <p>Start a Flixtor or Plex cast with Watch on TV to use the remote here.</p>
      )}
      {session && (
        <>
          {all.length > 1 && (
            <label className="now-playing-receiver">
              Playback target
              <select value={session.id} onChange={event => setSelected(event.target.value)}>
                {all.map(cast => <option key={cast.id} value={cast.id}>{cast.receiver_name}</option>)}
              </select>
            </label>
          )}
          <Remote key={session.id} session={session} offline={!!providerResource.error} reload={providerResource.reload} />
        </>
      )}
    </section>
  );
}

function Remote({ session, offline, reload }: { session: ProviderCast; offline: boolean; reload: () => void }) {
  const path = titlePath(titleOf(session.ref));
  const episode = "series" in session.ref ? session.ref : null;
  const title = useResource<Detail>("titles/" + path);
  const [draft, setDraft] = useState<number | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const position = draft ?? session.position;
  const playAction = session.status === "playing" ? "pause" : "play";
  const can = (action: Action) => !offline && !pending && session.controls.includes(action);
  const canSeek = can("seek") && session.position !== null && session.duration !== null;

  async function send(action: Action, seek?: number) {
    if (!can(action)) return;
    setPending(true);
    setError("");
    try {
      await streamingAction<void>(session.provider + "/now-playing/" + session.id + "/control", "POST", {
        action, ...(seek === undefined ? {} : { position: seek }),
      });
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      reload();
      setPending(false);
    }
  }

  function seek(value: number) {
    setDraft(null);
    if (canSeek && draft !== null) void send("seek", value);
  }

  return (
    <>
      <div className="now-playing-movie">
        {title.data?.poster_url ? <img src={title.data.poster_url} alt="" /> : (
          <div className="now-playing-poster" aria-hidden="true"><Icon name="film" /></div>
        )}
        <div>
          <BrowseTitleLink to={"/title/" + path} item={session.id}>
            {title.data?.title ?? refLabel(session.ref)}
            {title.data?.year && " (" + title.data.year + ")"}
            {episode && title.data && ` · S${episode.season} E${episode.episode}`} <Icon name="external" />
          </BrowseTitleLink>
          <p role="status">{session.receiver_name} · {offline ? "Connection lost" : stateLabel[session.status]}</p>
        </div>
      </div>
      <div className="now-playing-transport" aria-label="Playback controls">
        <input type="range" aria-label="Playback position"
          aria-valuetext={formatTime(position)}
          min={0} max={session.duration ?? 1} step="any" value={position ?? 0}
          disabled={!canSeek}
          onChange={event => setDraft(Number(event.target.value))}
          onPointerDown={event => event.currentTarget.setPointerCapture(event.pointerId)}
          onPointerUp={event => seek(Number(event.currentTarget.value))}
          onPointerCancel={() => setDraft(null)}
          onKeyUp={event => {
            if (seekKeys.has(event.key)) seek(Number(event.currentTarget.value));
          }}
          onBlur={() => setDraft(null)}
        />
        <div className="now-playing-times">
          <span aria-label="Elapsed time">{formatTime(position)}</span>
          <span aria-label="Total time">{formatTime(session.duration)}</span>
        </div>
        <div className="now-playing-keys">
          <button type="button" disabled={!can("skip_back")} onClick={() => void send("skip_back")}>
            <span aria-hidden="true">↶</span> Back 10s
          </button>
          <button type="button" className="primary" disabled={!can(playAction)} onClick={() => void send(playAction)}>
            <span aria-hidden="true">{playAction === "pause" ? "Ⅱ" : "▶"}</span>
            {playAction === "pause" ? "Pause" : "Play"}
          </button>
          <button type="button" disabled={!can("skip_forward")} onClick={() => void send("skip_forward")}>
            <span aria-hidden="true">↷</span> Forward 30s
          </button>
          <button type="button" disabled={!can("stop")} onClick={() => void send("stop")}>
            <span aria-hidden="true">■</span> Stop
          </button>
        </div>
        {session.message && <p className="hint" role="status">{session.message}</p>}
        <Notice message={error} />
      </div>
      <div className="now-playing-volume" aria-label="Volume controls">
        <div>Volume <span>{session.volume === null ? "—" : Math.round(session.volume * 100) + "%"}</span></div>
        <button type="button" aria-label="Volume down" disabled={!can("volume_down") || session.volume === 0}
          onClick={() => void send("volume_down")}>−</button>
        <button type="button" aria-pressed={session.muted ?? undefined} disabled={!can("mute")}
          onClick={() => void send("mute")}>{session.muted ? "Unmute" : "Mute"}</button>
        <button type="button" aria-label="Volume up" disabled={!can("volume_up") || session.volume === 1}
          onClick={() => void send("volume_up")}>+</button>
      </div>
      <dl className="now-playing-tracks">
        <div><dt>Subtitles</dt><dd>Unavailable on this Cast connection</dd></div>
        <div><dt>Audio track</dt><dd>Unavailable on this Cast connection</dd></div>
      </dl>
    </>
  );
}
