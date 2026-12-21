import { useEffect, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { errorText, send as sendJson } from "../api/client";
import { streamingAction } from "../api/streaming";
import { useResource } from "../api/useResource";
import { BrowseTitleLink, useBrowseState, useRestoreBrowsePosition } from "../browseHistory";
import { PlaybackStatus, useCast } from "../components/ReceiverPicker";
import SubtitlePicker from "../components/SubtitlePicker";
import { Empty, Heading, Icon, Loading, Notice, time, useTvMemory } from "../components/ui";
import { refLabel, titleOf, titlePath, type Detail, type EpisodeRef, type MediaRef, type SubtitleState } from "../types";
import { useOpenRemote } from "../useOpenRemote";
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
  subtitles?: SubtitleState | null;
  // Set on a cast that followed another one as its next episode.
  previous_id?: string | null;
  // Why the next episode did not start by itself, or that it is starting.
  autoplay_message?: string | null;
}
interface NextEpisode {
  ref: EpisodeRef | null;
  title: string | null;
  reason: string | null;
}
type ProviderCast = Cast & { provider: "flixtor" | "plex" | "jellyfin" };

const stateLabel: Record<Status, string> = {
  requested: "Connecting",
  playing: "Playing",
  paused: "Paused",
  buffering: "Buffering",
  unavailable: "Playback unconfirmed",
  ended: "Ended",
};

const seekKeys = new Set(["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"]);

const formatTime = time;
// The Up next card appears in the last few minutes, or the last 5% of a short episode.
const UP_NEXT_SECONDS = 180;
const UP_NEXT_SHARE = 0.95;

function nearTheEnd(cast: Cast) {
  if (cast.status === "ended") return true;
  if (cast.position === null || cast.duration === null || cast.duration <= 0) return false;
  return cast.duration - cast.position <= UP_NEXT_SECONDS || cast.position / cast.duration >= UP_NEXT_SHARE;
}

// Follow a cast to the episodes that played after it, so an open remote moves on with the TV.
function latestCast(id: string, casts: Cast[]) {
  const seen = new Set<string>();
  let current = id;
  while (!seen.has(current)) {
    seen.add(current);
    const following = casts.find(cast => cast.previous_id === current);
    if (!following) break;
    current = following.id;
  }
  return current;
}

export default function NowPlaying() {
  const sessions = useResource<Cast[]>("flixtor/now-playing", 2000);
  const plex = useResource<Cast[]>("plex/now-playing", 2000);
  const jellyfin = useResource<Cast[]>("jellyfin/now-playing", 2000);
  const [params] = useSearchParams();
  const [selected, setSelected] = useBrowseState(params.get("session") ?? "");
  const localId = selected.startsWith("local:") ? selected.slice(6) : undefined;
  const local = useCast(undefined, true, localId);
  const all: ProviderCast[] = [
    ...(sessions.data ?? []).map(cast => ({ ...cast, provider: "flixtor" as const })),
    ...(plex.data ?? []).map(cast => ({ ...cast, provider: "plex" as const })),
    ...(jellyfin.data ?? []).map(cast => ({ ...cast, provider: "jellyfin" as const })),
  ];
  const localSessions = (local.sessions.data ?? []).filter(session => session.active);
  const snapshot = local.snapshot;
  if (snapshot) {
    const index = localSessions.findIndex(session => session.id === snapshot.id);
    if (index !== -1) localSessions[index] = snapshot;
    else if (snapshot.id === localId) localSessions.push(snapshot);
  }
  const localTargets = localSessions.map(session => ({
    id: "local:" + session.id,
    name: local.receivers.data?.find(receiver => receiver.entity_id === session.receiver_id &&
      (!session.registry_id || receiver.registry_id === session.registry_id))?.name ?? session.receiver_id,
  }));
  const targets = [...all.map(cast => ({ id: cast.id, name: cast.receiver_name })), ...localTargets];
  const followed = selected && !selected.startsWith("local:") ? latestCast(selected, all) : selected;
  useEffect(() => {
    if (followed !== selected) setSelected(followed);
  }, [followed, selected, setSelected]);
  const selectedId = followed || all.find(cast => cast.status !== "ended")?.id || localTargets[0]?.id || all[0]?.id;
  const session = all.find(cast => cast.id === selectedId);
  const localSession = localSessions.find(cast => "local:" + cast.id === selectedId);
  const loading = sessions.loading || plex.loading || jellyfin.loading || local.sessions.loading || local.statusLoading;
  useRestoreBrowsePosition(!loading);
  const providerResource = session?.provider === "plex" ? plex : session?.provider === "jellyfin" ? jellyfin : sessions;
  const missing = !session && !localSession;

  return (
    <section className="now-playing" aria-labelledby="now-playing-heading">
      <Heading id="now-playing-heading" icon="cast" title="Now Playing" sub="Control what's playing on your TVs" />
      <Notice message={sessions.error} retry={sessions.reload} />
      <Notice message={plex.error} retry={plex.reload} />
      <Notice message={jellyfin.error} retry={jellyfin.reload} />
      {!localSession && <Notice message={local.statusError || local.sessions.error}
        retry={local.statusError ? local.checkStatus : local.sessions.reload} />}
      {(targets.length > 1 || (missing && targets.length > 0)) && (
        <label className="now-playing-receiver">
          Playback target
          <select value={missing ? "" : selectedId} onChange={event => setSelected(event.target.value)}>
            {missing && <option value="" disabled>Choose a playback target</option>}
            {targets.map(target => <option key={target.id} value={target.id}>{target.name}</option>)}
          </select>
        </label>
      )}
      {missing && (loading ? <Loading label="Checking for a cast…" /> : selected ? (
        <Empty icon="cast" title="That cast has finished">
          This playback session is no longer available.{" "}
          {targets.length > 0 ? "Choose another playback target above." : <Link to="/history">Continue from Watch history</Link>}
        </Empty>
      ) : (
        <Empty icon="cast" title="Nothing is playing">
          Choose a title, then select Watch on TV. The remote appears here while it plays.{" "}
          <Link to="/">Find something on Discover</Link> or <Link to="/history">continue watching</Link>.
        </Empty>
      ))}
      {session && <Remote key={session.id} session={session} offline={!!providerResource.error} reload={providerResource.reload} />}
      {localSession && (
        <>
          <PlayingTitle key={localSession.id} id={localSession.id} media={localSession.ref} />
          <PlaybackStatus key={"controls:" + localSession.id} cast={local} session={localSession} />
        </>
      )}
    </section>
  );
}

function PlayingTitle({ id, media, children }: { id: string; media: MediaRef; children?: ReactNode }) {
  const path = titlePath(titleOf(media));
  const episode = "series" in media ? media : null;
  const title = useResource<Detail>("titles/" + path);
  return (
    <div className="now-playing-movie">
      {title.data?.poster_url ? <img src={title.data.poster_url} alt="" /> : (
        <div className="now-playing-poster" aria-hidden="true"><Icon name="film" /></div>
      )}
      <div>
        <BrowseTitleLink to={"/title/" + path} item={id}>
          {title.data?.title ?? refLabel(media)}
          {title.data?.year && " (" + title.data.year + ")"}
          {episode && title.data && ` · S${episode.season} E${episode.episode}`} <Icon name="external" />
        </BrowseTitleLink>
        {children}
      </div>
    </div>
  );
}

function Remote({ session, offline, reload }: {
  session: ProviderCast; offline: boolean; reload: () => Promise<void>;
}) {
  const [draft, setDraft] = useState<number | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const { rememberSubtitles } = useTvMemory();
  const episode = "series" in session.ref ? session.ref : null;
  const position = draft ?? session.position;
  const playAction = session.status === "playing" ? "pause" : "play";
  const can = (action: Action) => !offline && !pending && session.controls.includes(action);
  const subtitles = session.provider === "flixtor" ? session.subtitles : null;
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

  async function changeSubtitles(label: string | null) {
    if (pending) return;
    setPending(true);
    setError("");
    try {
      await streamingAction<void>("flixtor/now-playing/" + session.id + "/subtitles", "POST", { subtitles: label });
      rememberSubtitles(label);
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      // Keep the picker disabled until the session shows the restart, so a
      // second change can't start from the old choice.
      await reload();
      setPending(false);
    }
  }

  function seek(value: number) {
    setDraft(null);
    if (canSeek && draft !== null) void send("seek", value);
  }

  return (
    <>
      <PlayingTitle id={session.id} media={session.ref}>
        <p role="status">{session.receiver_name} · {offline ? "Connection lost" : stateLabel[session.status]}</p>
      </PlayingTitle>
      {episode && (nearTheEnd(session) || session.autoplay_message) &&
        <UpNext session={session} episode={episode} offline={offline} />}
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
        {session.status === "ended" && <p className="hint"><Link to="/history">Go to Watch history</Link></p>}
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
        {subtitles ? (
          <>
            <div className="now-playing-subtitles">
              <dt>Subtitles</dt>
              <dd>
                <SubtitlePicker value={subtitles.active} loading={false}
                  options={{ available: subtitles.available, choices: subtitles.choices.map(label => ({ label, default: false })) }}
                  disabled={offline || pending || session.status === "requested" || !subtitles.available}
                  onChange={label => void changeSubtitles(label)} />
                <p className="hint">Changing subtitles restarts playback on the TV at the current spot.</p>
              </dd>
            </div>
            <div><dt>Audio track</dt><dd>Original audio (Flixtor offers one)</dd></div>
          </>
        ) : (
          <>
            <div><dt>Subtitles</dt><dd>Unavailable on this Cast connection</dd></div>
            <div><dt>Audio track</dt><dd>Unavailable on this Cast connection</dd></div>
          </>
        )}
      </dl>
      {episode && <AutoplayToggle />}
    </>
  );
}

function UpNext({ session, episode, offline }: { session: ProviderCast; episode: EpisodeRef; offline: boolean }) {
  const next = useResource<NextEpisode>("next-episode?" + new URLSearchParams({ ref: JSON.stringify(episode) }));
  const openRemote = useOpenRemote();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const following = next.data?.ref;

  async function playNext() {
    setPending(true);
    setError("");
    try {
      const started = await streamingAction<{ session_id: string }>(
        session.provider + "/now-playing/" + session.id + "/next", "POST", {});
      openRemote(started.session_id);
    } catch (cause) {
      setError(errorText(cause));
      setPending(false);
    }
  }

  return (
    <section className="now-playing-next" aria-labelledby={"up-next-" + session.id}>
      <h2 id={"up-next-" + session.id}>Up next</h2>
      {next.loading ? <Loading label="Finding the next episode…" /> : following ? (
        <>
          <p className="now-playing-next-title">
            S{following.season} E{following.episode}{next.data?.title && " · " + next.data.title}
          </p>
          <button type="button" className="primary" disabled={offline || pending} onClick={() => void playNext()}>
            <span aria-hidden="true">▶</span> {pending ? "Starting next episode…" : "Play next episode"}
          </button>
        </>
      ) : next.data ? <p className="hint">{next.data.reason}</p> : null}
      <Notice message={next.error} retry={next.reload} />
      {session.autoplay_message && <p className="hint" role="status">{session.autoplay_message}</p>}
      <Notice message={error} />
    </section>
  );
}

function AutoplayToggle() {
  const setting = useResource<{ enabled: boolean }>("profile/autoplay");
  const [choice, setChoice] = useState<boolean | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const enabled = choice ?? setting.data?.enabled ?? false;

  async function change(value: boolean) {
    setChoice(value);
    setSaving(true);
    setError("");
    try {
      await sendJson<{ enabled: boolean }>("profile/autoplay", "PUT", { enabled: value });
    } catch (cause) {
      setChoice(null);
      setError(errorText(cause));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="now-playing-autoplay">
      <label>
        <input type="checkbox" checked={enabled} disabled={setting.loading || !!setting.error || saving}
          onChange={event => void change(event.target.checked)} />
        Auto-play next episode
      </label>
      <p className="hint">When an episode finishes, the next one starts on this TV. This stays on for your profile.</p>
      <Notice message={setting.error || error} retry={setting.error ? setting.reload : undefined} />
    </div>
  );
}
