import { useId } from "react";
import { Link } from "react-router-dom";
import { useResource } from "../api/useResource";
import { refKey, refLabel, titleOf, titlePath, type Title, type WatchHistoryEntry } from "../types";
import { RowCard, RowStrip } from "./DiscoverRows";
import { Artwork } from "./PosterCard";
import { Icon, time } from "./ui";

/** The title page for an entry, with its episode preselected so the page can offer Resume on TV. */
function entryPath(entry: WatchHistoryEntry) {
  const path = "/title/" + titlePath(titleOf(entry.ref));
  if (!("series" in entry.ref)) return path;
  return path + "?" + new URLSearchParams({ season: String(entry.ref.season), episode: String(entry.ref.episode) });
}

function ContinueCard({ entry }: { entry: WatchHistoryEntry }) {
  const detail = useResource<Title>("titles/" + titlePath(titleOf(entry.ref)));
  const name = entry.title ?? detail.data?.title ?? refLabel(titleOf(entry.ref));
  const episode = "series" in entry.ref ? `S${entry.ref.season} E${entry.ref.episode}` : "";
  const { position, duration } = entry;
  const known = position !== null && duration !== null && duration > 0;
  const left = known ? time(duration - position) + " left" : "";
  const meta = [episode, left].filter(Boolean).join(" · ");
  // Like the other rows, the card shows the poster and name; the episode and time left show on hover.
  return (
    <RowCard className="continue-card" to={entryPath(entry)} item={"continue:" + refKey(entry.ref)}
      name={name} label={[name, meta].filter(Boolean).join(" · ")}
      preview={meta && <span className="row-card-preview-meta">{meta}</span>}
      art={
        <span className="continue-card-art">
          {detail.data ? <Artwork title={detail.data} portrait />
            : <span className={"artwork" + (detail.loading ? " loading" : "")}>
              {!detail.loading && <span className="missing-art"><Icon name="film" /><span>Artwork unavailable</span></span>}
            </span>}
          {known && (
            <span className="continue-card-progress">
              <span style={{ width: Math.min(100, (position / duration) * 100) + "%" }} />
            </span>
          )}
        </span>
      } />
  );
}

/** One card per title, newest first: a series shows only its most recent unfinished episode. */
export function continueEntries(entries: WatchHistoryEntry[]) {
  const seen = new Set<string>();
  return entries.filter(entry => {
    const key = titlePath(titleOf(entry.ref));
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function ContinueWatching({ entries }: { entries: WatchHistoryEntry[] }) {
  const heading = useId();
  const cards = continueEntries(entries);
  return (
    <section className="discover-row continue-watching" aria-labelledby={heading}>
      <div className="discover-row-head">
        <h2 id={heading}>Continue watching</h2>
        <Link to="/history" className="row-see-all" aria-label="See all watch history">See all</Link>
      </div>
      <RowStrip label="Continue watching" count={cards.length}>
        {cards.map(entry => <ContinueCard key={refKey(entry.ref)} entry={entry} />)}
      </RowStrip>
    </section>
  );
}
