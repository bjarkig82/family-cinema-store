import { useState } from "react";
import { Link } from "react-router-dom";
import { useAvailabilityExpiry } from "../api/useAvailabilityExpiry";
import { useResource } from "../api/useResource";
import { useRestoreBrowsePosition } from "../browseHistory";
import { errorText, send } from "../api/client";
import { availabilityPath } from "../components/AvailabilityPanel";
import PosterCard from "../components/PosterCard";
import { Empty, Heading, Loading, Notice, human } from "../components/ui";
import { type Availability, type Title, titlePath } from "../types";
function Saved({ title, reload }: { title: Title; reload: () => void }) {
  const cached = useResource<Availability[]>(availabilityPath(title.ref));
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function remove() {
    setBusy(true);
    try {
      await send("watchlist/" + titlePath(title.ref), "DELETE");
      reload();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  const info = useAvailabilityExpiry(cached.data)?.find(
    (r) => r.provider === "tmdb",
  );
  return (
    <PosterCard title={title}>
      <div className="poster-extra">
        <small>
          Cached availability ·{" "}
          {cached.loading ? "Loading" : human(info?.status ?? "unknown")}
        </small>
        <button
          onClick={remove}
          disabled={busy}
          aria-label={"Remove " + title.title}
        >
          Remove
        </button>
      </div>
      <Notice message={error || cached.error} />
    </PosterCard>
  );
}
export default function Watchlist() {
  const list = useResource<Title[]>("watchlist");
  useRestoreBrowsePosition(!list.loading);
  return (
    <section>
      <Heading
        title="Watchlist"
        sub="Movies and series you’ve saved"
      />
      <Notice message={list.error} retry={list.reload} />
      {list.loading && <Loading />}
      {list.data?.length === 0 && (
        <Empty icon="watchlist" title="Your watchlist is empty">
          Save a title from its details page.{" "}
          <Link to="/">Explore Discover</Link>
        </Empty>
      )}
      {!!list.data?.length && (
        <>
          <div className="poster-grid">
            {list.data.map((t) => (
              <Saved key={titlePath(t.ref)} title={t} reload={list.reload} />
            ))}
          </div>
          <p className="credit">
            This product uses the TMDB API but is not endorsed or certified by
            TMDB.
          </p>
        </>
      )}
    </section>
  );
}
