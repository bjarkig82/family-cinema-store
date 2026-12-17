import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useResource } from "../api/useResource";
import { BrowseTitleLink } from "../browseHistory";
import { refKey, refLabel, titleOf, titlePath } from "../types";
import type { LibraryItem, ReceiverSelection, WatchHistoryEntry } from "../types";
import { ReceiverPicker, useCast } from "./ReceiverPicker";
import { dateTime, Icon, Loading, Notice, time } from "./ui";
import "./watch-history.css";

function label(entry: WatchHistoryEntry) {
  if (!entry.title) return refLabel(entry.ref);
  if ("series" in entry.ref) return `${entry.title} · S${entry.ref.season} E${entry.ref.episode}`;
  return entry.title;
}

function ResumeDialog({ entry, preferred, close }: {
  entry: WatchHistoryEntry;
  preferred?: ReceiverSelection | null;
  close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useId();
  const library = useResource<LibraryItem[]>("library");
  const cast = useCast(preferred);
  const [choice, setChoice] = useState("");
  const key = refKey(entry.ref);
  const candidates = library.data?.filter(item =>
    item.state === "ready" && item.cast_candidate && refKey(item.ref) === key,
  ) ?? [];
  const item = candidates.length === 1 ? candidates[0] : candidates.find(item => item.id === choice);
  const seekSupported = !!(Number(cast.selected?.supported_features) & 2);
  const session = cast.snapshot;
  const unavailable = cast.selected && !cast.command && !session && !cast.receivers.error && !cast.sessions.error
    ? !seekSupported
      ? "This receiver cannot seek to a saved position. Choose another receiver."
      : !cast.sessions.loading && !cast.canStart
        ? "This receiver is busy or unavailable. Choose another receiver or wait for it to become available."
        : null
    : null;

  function refreshReceiver() {
    cast.receivers.reload();
    cast.sessions.reload();
  }

  useEffect(() => {
    const element = dialog.current;
    if (element?.showModal) element.showModal();
    else element?.setAttribute("open", "");
    return () => element?.close?.();
  }, []);

  return (
    <dialog ref={dialog} className="resume-dialog" aria-labelledby={heading} onCancel={event => {
      event.preventDefault();
      if (!cast.command) close();
    }}>
      <h2 id={heading}>Resume {label(entry)}</h2>
      {entry.position !== null && <p className="hint">Saved position · {time(entry.position)}</p>}
      {library.loading && <Loading label="Checking local files…" />}
      <Notice message={library.error} retry={library.reload} />
      {library.data && !library.error && candidates.length === 0 && (
        <Notice message="No Cast-compatible local file is available. Your saved position is still in Watch history."
          retry={library.reload} />
      )}
      {candidates.length > 1 && (
        <label>Local file
          <select disabled={!!cast.command} value={item?.id ?? ""} onChange={event => setChoice(event.target.value)}>
            <option value="">Choose a file</option>
            {candidates.map(file => <option key={file.id} value={file.id}>{file.name}</option>)}
          </select>
        </label>
      )}
      {candidates.length > 0 && <ReceiverPicker cast={cast} />}
      {unavailable && candidates.length > 0 && <Notice message={unavailable} retry={refreshReceiver} />}
      <Notice message={cast.sessions.error} retry={cast.sessions.reload} />
      <Notice message={cast.statusError} retry={cast.checkStatus} />
      <Notice message={cast.error} />
      {cast.command && <Loading label={cast.command} />}
      {session && !cast.statusError && (
        <p role="status">{session.reason ?? "Waiting for the receiver to confirm the saved position."}</p>
      )}
      <div className="button-row">
        <button type="button" onClick={close} disabled={!!cast.command}>Close</button>
        {library.data && !library.error && candidates.length === 0 && !("series" in entry.ref) && (
          <BrowseTitleLink to={"/title/" + titlePath(entry.ref)} item={"history:" + key}>
            View streaming options
          </BrowseTitleLink>
        )}
        {session?.active && <Link to="/now-playing">Open Now Playing</Link>}
        {candidates.length > 0 && !session?.active && (
          <button type="button" className="primary"
            disabled={!item || !seekSupported || !cast.canStart || Boolean(library.error)}
            onClick={() => item && void cast.start(item.id, true)}>
            Resume on TV
          </button>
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

export function ContinueWatching({ entries, preferred }: {
  entries: WatchHistoryEntry[];
  preferred?: ReceiverSelection | null;
}) {
  return (
    <section className="continue-watching" aria-labelledby="continue-watching-title">
      <div className="history-heading">
        <h2 id="continue-watching-title"><Icon name="history" /> Continue watching</h2>
        <Link to="/history">View watch history</Link>
      </div>
      <WatchHistoryEntries entries={entries} preferred={preferred} />
    </section>
  );
}
