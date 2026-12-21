import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useResource } from "../api/useResource";
import { BrowseTitleLink } from "../browseHistory";
import { refKey, refLabel, titleOf, titlePath } from "../types";
import type { FlixtorLookup, LibraryItem, ReceiverSelection, WatchHistoryEntry } from "../types";
import { remotePath } from "../useOpenRemote";
import { ProviderCastControls, flixtorSelection } from "./FlixtorDirectCast";
import JellyfinDirectCast, { useJellyfinAvailability } from "./JellyfinDirectCast";
import PlexDirectCast, { usePlexAvailability } from "./PlexDirectCast";
import { ReceiverPicker, useCast, type Cast } from "./ReceiverPicker";
import { dateTime, Icon, Loading, Notice, time, useTvMemory } from "./ui";
import "./watch-history.css";

function label(entry: WatchHistoryEntry) {
  if (!entry.title) return refLabel(entry.ref);
  if ("series" in entry.ref) return `${entry.title} · S${entry.ref.season} E${entry.ref.episode}`;
  return entry.title;
}

function LocalResumeControls({ candidates, cast, libraryError }: {
  candidates: LibraryItem[];
  cast: Cast;
  libraryError?: string;
}) {
  const [choice, setChoice] = useState("");
  const item = candidates.length === 1 ? candidates[0] : candidates.find(item => item.id === choice);
  const seekSupported = !!(Number(cast.selected?.supported_features) & 2);
  const session = cast.snapshot;
  const unavailable = cast.selected && !cast.command && !session && !cast.receivers.error && !cast.sessions.error
    ? !seekSupported
      ? "This receiver cannot seek to a saved position. Choose another receiver, or play from the start."
      : !cast.sessions.loading && !cast.canStart
        ? "This receiver is busy or unavailable. Choose another receiver or wait for it to become available."
        : null
    : null;

  function refreshReceiver() {
    cast.receivers.reload();
    cast.sessions.reload();
  }

  return (
    <>
      {candidates.length > 1 && (
        <label>Local file
          <select disabled={!!cast.command} value={item?.id ?? ""} onChange={event => setChoice(event.target.value)}>
            <option value="">Choose a file</option>
            {candidates.map(file => <option key={file.id} value={file.id}>{file.name}</option>)}
          </select>
        </label>
      )}
      <ReceiverPicker cast={cast} />
      {unavailable && <Notice message={unavailable} retry={refreshReceiver} />}
      <Notice message={cast.sessions.error} retry={cast.sessions.reload} />
      <Notice message={cast.statusError} retry={cast.checkStatus} />
      <Notice message={cast.error} />
      {cast.command && <Loading label={cast.command} />}
      {session && !cast.statusError && (
        <p role="status">{session.reason ?? "Waiting for the receiver to confirm the saved position."}</p>
      )}
      <div className="button-row">
        {session?.active && <Link to={remotePath("local:" + session.id)}>Open Now Playing</Link>}
        {!session?.active && (
          <button type="button" className="primary"
            disabled={!item || !seekSupported || !cast.canStart || Boolean(libraryError)}
            onClick={() => item && void cast.start(item.id, true)}>
            Resume on TV
          </button>
        )}
        {!session?.active && cast.selected && !seekSupported && (
          // A TV that can't seek can still play the file from the beginning.
          <button type="button" disabled={!item || !cast.canStart || Boolean(libraryError)}
            onClick={() => item && void cast.start(item.id, false)}>
            Play from start
          </button>
        )}
      </div>
    </>
  );
}

function PlexResume({ entry, preferred, onBusyChange }: {
  entry: WatchHistoryEntry;
  preferred?: ReceiverSelection | null;
  onBusyChange: (busy: boolean) => void;
}) {
  const plex = usePlexAvailability(entry.ref);
  if (plex.loading) return <Loading label="Checking Plex…" />;
  if (plex.error || plex.unavailable || plex.matches.length === 0) {
    return <Notice message={plex.error ?? "A matching Plex stream is currently unavailable."} retry={plex.reload} />;
  }
  return <PlexDirectCast media={entry.ref} matches={plex.matches} preferred={preferred}
    requireResume onBusyChange={onBusyChange} />;
}

function JellyfinResume({ entry, preferred, onBusyChange }: {
  entry: WatchHistoryEntry;
  preferred?: ReceiverSelection | null;
  onBusyChange: (busy: boolean) => void;
}) {
  const jellyfin = useJellyfinAvailability(entry.ref);
  if (jellyfin.loading) return <Loading label="Checking Jellyfin…" />;
  if (jellyfin.error || jellyfin.unavailable || jellyfin.matches.length === 0) {
    return <Notice message={jellyfin.error ?? "A matching Jellyfin stream is currently unavailable."} retry={jellyfin.reload} />;
  }
  return <JellyfinDirectCast media={entry.ref} matches={jellyfin.matches} preferred={preferred}
    requireResume onBusyChange={onBusyChange} />;
}

export function ResumeDialog({ entry, preferred, close, chooseAnother }: {
  entry: WatchHistoryEntry;
  preferred?: ReceiverSelection | null;
  close: () => void;
  /** On the title page itself, show its own choices instead of linking to it. */
  chooseAnother?: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useId();
  const [choice, setChoice] = useState("");
  const [providerBusy, setProviderBusy] = useState(false);
  const { lastSubtitles } = useTvMemory();
  const key = refKey(entry.ref);
  const title = titleOf(entry.ref);
  const legacyMovie = entry.source == null && title.kind === "movie";
  const checkLocal = entry.source == null || entry.source === "local";
  const library = useResource<LibraryItem[]>(checkLocal ? "library" : null);
  const flixtor = useResource<FlixtorLookup>(legacyMovie ? "flixtor/title/" + titlePath(title) : null);
  const candidates = library.data?.filter(item =>
    item.state === "ready" && item.cast_candidate && refKey(item.ref) === key,
  ) ?? [];
  const flixtorFound = !flixtor.error && flixtor.data?.status === "found";
  const checking = library.loading || flixtor.loading;
  const chooseSource = flixtorFound && candidates.length > 0 && !library.error;
  const source = entry.source ?? (chooseSource ? choice : flixtorFound ? "flixtor" : "local");
  const showLocal = source === "local" && !checking && candidates.length > 0;
  const cast = useCast(preferred, showLocal);
  const busy = !!cast.command || providerBusy;
  const noSource = checkLocal && !checking && !library.error && candidates.length === 0 && !flixtorFound;

  useEffect(() => {
    const element = dialog.current;
    if (element?.showModal) element.showModal();
    else element?.setAttribute("open", "");
    return () => element?.close?.();
  }, []);

  return (
    <dialog ref={dialog} className="resume-dialog" aria-labelledby={heading} onCancel={event => {
      event.preventDefault();
      if (!busy) close();
    }}>
      <h2 id={heading}>Resume {label(entry)}</h2>
      {entry.position !== null && <p className="hint">Saved position · {time(entry.position)}</p>}
      {checking && <Loading label="Checking playback sources…" />}
      <Notice message={library.error} retry={library.reload} />
      <Notice message={flixtor.error} retry={flixtor.reload} />
      {chooseSource && !checking && <label>Playback source
        <select value={choice} disabled={busy} onChange={event => setChoice(event.target.value)}>
          <option value="">Choose the source you watched</option>
          <option value="flixtor">Flixtor</option>
          <option value="local">Local library</option>
        </select>
      </label>}
      {showLocal && <LocalResumeControls candidates={candidates} cast={cast} libraryError={library.error} />}
      {!checking && source === "flixtor" && <ProviderCastControls active provider="flixtor"
        selection={{ ...flixtorSelection(entry.ref), ...(lastSubtitles == null ? {} : { subtitles: lastSubtitles, subtitles_optional: true }) }}
        label="Resume on Flixtor" preferred={preferred}
        requireResume onBusyChange={setProviderBusy} />}
      {source === "plex" && <PlexResume entry={entry} preferred={preferred} onBusyChange={setProviderBusy} />}
      {source === "jellyfin" && <JellyfinResume entry={entry} preferred={preferred} onBusyChange={setProviderBusy} />}
      {noSource && <Notice message={legacyMovie
        ? "No source is currently available for this saved position."
        : "No Cast-compatible local file is available. Your saved position is still in Watch history."}
        retry={() => { library.reload(); flixtor.reload(); }} />}
      <div className="button-row">
        <button type="button" onClick={close} disabled={busy}>Close</button>
        {!busy && chooseAnother && (
          <button type="button" onClick={chooseAnother}>Choose another way to watch</button>
        )}
        {!busy && !chooseAnother && (
          // Always leave a way out: the title page lists every source, with the episode preselected.
          <BrowseTitleLink to={"/title/" + titlePath(title) + ("series" in entry.ref
            ? "?" + new URLSearchParams({ season: String(entry.ref.season), episode: String(entry.ref.episode) }) : "")}
            item={"history:" + key}>
            Choose another way to watch
          </BrowseTitleLink>
        )}
      </div>
    </dialog>
  );
}

export function WatchHistoryEntries({ entries, preferred }: {
  entries: WatchHistoryEntry[];
  preferred?: ReceiverSelection | null;
}) {
  const [resume, setResume] = useState<WatchHistoryEntry>();
  return (
    <>
      <ul className="watch-history-list">
        {entries.map(entry => {
          const { position, duration } = entry;
          const partial = entry.status === "partial";
          const resumable = partial && position !== null && duration !== null && position > 0 && position < duration;
          const status = partial ? "In progress" : entry.manual ? "Marked watched" : "Watched";
          return (
            <li key={refKey(entry.ref)}>
              <span className="file-icon"><Icon name={"series" in entry.ref ? "tv" : "film"} /></span>
              <div className="history-entry">
                <BrowseTitleLink className="history-title" to={"/title/" + titlePath(titleOf(entry.ref))}
                  item={"history:" + refKey(entry.ref)}>{label(entry)}</BrowseTitleLink>
                <small>
                  {status}{resumable && ` · ${time(position)} / ${time(duration)}`} · {" "}
                  <time dateTime={entry.updated_at}>{dateTime(entry.updated_at)}</time>
                </small>
                {resumable && <progress max={duration} value={position} aria-label={`Playback progress for ${label(entry)}`} />}
              </div>
              {resumable && (
                <button type="button" aria-label={`Resume ${label(entry)}`} onClick={() => setResume(entry)}>
                  Resume
                </button>
              )}
            </li>
          );
        })}
      </ul>
      {resume && <ResumeDialog entry={resume} preferred={preferred} close={() => setResume(undefined)} />}
    </>
  );
}
