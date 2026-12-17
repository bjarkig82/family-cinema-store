import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useResource } from "../api/useResource";
import { errorText, send } from "../api/client";
import {
  type Detail,
  type Episode,
  type Kind,
  type Title,
  type ReceiverSelection,
  type Rating,
  type ScreenwiseGuidance,
  refKey,
} from "../types";
import { Artwork } from "../components/PosterCard";
import ContentGuidance from "../components/ContentGuidance";
import RatingBadges from "../components/RatingBadges";
import {
  Credit,
  External,
  Heading,
  Icon,
  Loading,
  Notice,
} from "../components/ui";
import AvailabilityPanel from "../components/AvailabilityPanel";
import type { PlexCache } from "../components/PlexDirectCast";
import { isTitlePath, titleLink } from "../titleLinks";

function CopyTitleLink({ path }: { path: string }) {
  const [copied, setCopied] = useState(false);
  const [manualLink, setManualLink] = useState("");
  const link = titleLink(path);
  if (!link) return null;

  async function copy(url: string) {
    try {
      await navigator.clipboard.writeText(url);
      setCopied(true);
      setManualLink("");
    } catch {
      setCopied(false);
      setManualLink(url);
    }
  }

  return (
    <div className="form-fields">
      <div className="button-row">
        <button type="button" onClick={() => void copy(link)}>Copy title link</button>
        {copied && <span className="hint" role="status">Link copied.</span>}
      </div>
      {manualLink && (
        <label>
          Copy this link manually
          <input readOnly value={manualLink} onFocus={(event) => event.currentTarget.select()} />
        </label>
      )}
    </div>
  );
}

function DetailsRatings({ heading, path, ratings, onUpdated }: {
  heading: string;
  path: string;
  ratings: ReturnType<typeof useResource<Rating[]>>;
  onUpdated?: (updated: Rating[]) => void;
}) {
  const [refreshedRatings, setRefreshedRatings] = useState<Rating[]>();
  const [refreshingRatings, setRefreshingRatings] = useState(false);
  const [ratingsRefreshError, setRatingsRefreshError] = useState("");
  const ratingsData = refreshedRatings ?? ratings.data;
  const lastFetched = ratingsData
    ?.filter((rating) => rating.status === "known" && (rating.kind === "user" || rating.kind === "critic"))
    .flatMap((rating) => rating.fetched_at ? [rating.fetched_at] : [])
    .sort()
    .at(-1);

  async function refreshRatings() {
    if (refreshingRatings) return;
    setRefreshingRatings(true);
    setRatingsRefreshError("");
    try {
      const result = await send<Rating[]>(path + "/refresh", "POST");
      setRefreshedRatings(result);
      onUpdated?.(result);
    } catch (error) {
      setRatingsRefreshError(errorText(error));
    } finally {
      setRefreshingRatings(false);
    }
  }
  return (
    <>
      <h2 className="small-heading">
        {heading}
      </h2>
      <RatingBadges ratings={ratingsData} />
      <div className="button-row">
        <button onClick={() => void refreshRatings()} disabled={refreshingRatings || ratings.loading}>
          {refreshingRatings ? "Refreshing ratings…" : "Refresh ratings"}
        </button>
        {lastFetched && (
          <time className="hint" dateTime={lastFetched}>
            Last fetched {new Date(lastFetched).toLocaleString()}
          </time>
        )}
      </div>
      <Notice message={ratingsRefreshError || (!refreshedRatings && ratings.error) || undefined}
        retry={ratingsRefreshError ? undefined : ratings.reload} />
      {refreshedRatings && !refreshingRatings && !ratingsRefreshError && (
        <p className="hint" role="status">Ratings checked.</p>
      )}
    </>
  );
}

export default function TitleDetails({
  plexCache,
  preferred,
}: {
  plexCache: PlexCache;
  preferred?: ReceiverSelection | null;
}) {
  const { kind, id } = useParams();
  const titlePath = "/title/" + kind + "/" + id;
  const valid = isTitlePath(titlePath);
  const path = valid ? "titles/" + kind + "/" + id : null;
  const detail = useResource<Detail>(path);
  const ratings = useResource<Rating[]>(path && path + "/ratings");
  const screenwise = useResource<ScreenwiseGuidance | null>(path && detail.data ? path + "/screenwise" : null);
  const [refreshedSeries, setRefreshedSeries] = useState<Rating[]>();
  const watchlist = useResource<Title[]>(valid ? "watchlist" : null);
  const [season, setSeason] = useState("");
  const [episode, setEpisode] = useState("");
  const episodes = useResource<Episode[]>(
    kind === "tv" && season !== "" && path ? path + "/seasons/" + season : null,
  );
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const title = detail.data;
  const selected = episodes.data?.find(
    (e) => String(e.ref.episode) === episode,
  );
  const ratingsPath = selected
    ? path + "/seasons/" + selected.ref.season + "/episodes/" + selected.ref.episode + "/ratings"
    : path + "/ratings";
  const episodeRatings = useResource<Rating[]>(selected ? ratingsPath : null);
  const media = selected?.ref ?? { kind: kind as Kind, tmdb_id: Number(id) };
  const saved = watchlist.data?.some(
    (t) => t.ref.kind === kind && t.ref.tmdb_id === Number(id),
  );
  async function toggle() {
    setBusy(true);
    setError("");
    try {
      await send("watchlist/" + kind + "/" + id, saved ? "DELETE" : "PUT");
      watchlist.reload();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  const guidance = (refreshedSeries ?? ratings.data)?.find((r) => r.kind === "age_guidance");
  return (
    <section>
      <Link className="back" to="/">
        <Icon name="back" />
        Back to Discover
      </Link>
      {!valid && <Heading title="Invalid title" />}
      {detail.error && !title && <Heading title="Title details" />}
      <Notice message={detail.error} retry={detail.reload} />
      {detail.loading && <Loading label="Loading title…" />}
      {title && (
        <>
          <div className="details-grid">
            <div className="detail-art">
              <Artwork title={title} large />
            </div>
            <div className="title-copy">
              <h1>{title.title}</h1>
              <p className="metadata">
                {[
                  title.year,
                  title.genres.map((g) => g.name).join(" / "),
                  title.runtime_minutes
                    ? title.runtime_minutes + " min"
                    : title.episode_runtime_minutes?.length
                      ? title.episode_runtime_minutes.join("–") +
                        " min / episode"
                      : null,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
              <p>{title.overview || "Synopsis unavailable."}</p>
              <CopyTitleLink path={titlePath} />
              {kind === "tv" && (
                <div className="form-fields">
                  <label>
                    Season
                    <select
                      value={season}
                      onChange={(e) => {
                        setSeason(e.target.value);
                        setEpisode("");
                      }}
                    >
                      <option value="">Choose a season</option>
                      {title.seasons.map((s) => (
                        <option key={s.season} value={s.season}>
                          {s.name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Episode
                    <select
                      disabled={!episodes.data}
                      value={episode}
                      onChange={(e) => setEpisode(e.target.value)}
                    >
                      <option value="">Choose an episode</option>
                      {episodes.data?.map((e) => (
                        <option key={refKey(e.ref)} value={e.ref.episode}>
                          {e.ref.episode} · {e.title}
                        </option>
                      ))}
                    </select>
                  </label>
                  <Notice message={episodes.error} retry={episodes.reload} />
                  {episodes.loading && <Loading />}
                </div>
              )}
              {selected && (
                <div>
                  <h3>{selected.title}</h3>
                  <p>{selected.overview}</p>
                </div>
              )}
              <AvailabilityPanel key={refKey(media)} media={media} plexCache={plexCache} preferred={preferred}>
                <button onClick={toggle} disabled={busy || !watchlist.data}>
                  <Icon name="watchlist" />
                  {saved ? "Remove from Watchlist" : "Add to Watchlist"}
                </button>
                <External href={title.source_url}>
                  View on TMDB <Icon name="external" />
                </External>
              </AvailabilityPanel>
              <DetailsRatings key={ratingsPath} path={ratingsPath}
                heading={selected ? "Episode ratings" : kind === "tv" ? "Series ratings" : "Ratings"}
                ratings={selected ? episodeRatings : { ...ratings, data: refreshedSeries ?? ratings.data }}
                onUpdated={selected ? undefined : setRefreshedSeries} />
              <Notice
                message={error || watchlist.error}
                retry={watchlist.error ? watchlist.reload : undefined}
              />
              {title.credits.length > 0 && (
                <p className="credit">
                  {title.credits
                    .slice(0, 6)
                    .map((c) => c.name + " (" + c.role + ")")
                    .join(" · ")}
                </p>
              )}
            </div>
            <div className="detail-side">
              <ContentGuidance
                title={title.title}
                kind={kind as Kind}
                screenwise={screenwise.data}
                commonSense={guidance}
              />
            </div>
          </div>
          <Credit source={title.attribution} />
        </>
      )}
    </section>
  );
}
