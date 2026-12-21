import { useResource } from "../api/useResource";
import { useBrowseState, useRestoreBrowsePosition } from "../browseHistory";
import { WatchHistoryEntries } from "../components/WatchHistoryEntries";
import { Empty, Heading, Loading, Notice } from "../components/ui";
import type { ReceiverSelection, WatchHistoryPage } from "../types";

export default function WatchHistory({ preferred }: { preferred?: ReceiverSelection | null }) {
  const [cursors, setCursors] = useBrowseState<string[]>([]);
  const cursor = cursors.at(-1);
  const path = cursor ? `progress/history?${new URLSearchParams({ cursor })}` : "progress/history";
  const { data, loading, error, reload } = useResource<WatchHistoryPage>(path);
  useRestoreBrowsePosition(!loading);
  const next = data?.next_cursor;
  return (
    <section>
      <Heading title="Watch history" icon="history" />
      <Notice message={error} retry={reload} />
      {loading && <Loading label="Loading watch history…" />}
      {data && (data.items.length > 0 ? <WatchHistoryEntries entries={data.items} preferred={preferred} />
        : <Empty icon="history" title={next ? "No entries on this page" : cursor ? "No more entries" : "Your watch history is empty"}>
          {next ? "Check the next page for more activity." : cursor ? "Go back to see your recent activity." : "Titles appear here after you cast from your library, Flixtor, Plex, or Jellyfin, or mark them watched."}
        </Empty>)}
      {(cursor || next) && (
        <div className="pagination" aria-label="Watch history pages">
          <button type="button" disabled={!cursor || loading} onClick={() => setCursors(old => old.slice(0, -1))}>Previous</button>
          <span>Page {cursors.length + 1}</span>
          <button type="button" disabled={!next || loading || !!error} onClick={() => next && setCursors(old => [...old, next])}>Next</button>
        </div>
      )}
    </section>
  );
}
