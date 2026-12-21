import { useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useResource } from "../api/useResource";
import { TitleBackLink } from "../browseHistory";
import { errorText, send } from "../api/client";
import {
  type Detail,
  type Episode,
  type Kind,
  type Progress,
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
  AdminHint,
  Credit,
  Empty,
  External,
  Heading,
  Icon,
  Loading,
  Notice,
  time,
} from "../components/ui";
import AvailabilityPanel from "../components/AvailabilityPanel";
import { ResumeDialog } from "../components/WatchHistoryEntries";
import type { JellyfinCache } from "../components/JellyfinDirectCast";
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
      <RatingBadges ratings={ratingsData} emptyText={ratingsData && !ratings.loading ? "No ratings yet." : undefined} />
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
  configured,
  plexCache,
  jellyfinCache,
  preferred,
}: {
  configured?: boolean;
  plexCache: PlexCache;
  jellyfinCache: JellyfinCache;
  preferred?: ReceiverSelection | null;
}) {
  const { kind, id } = useParams();
  const titlePath = "/title/" + kind + "/" + id;
  const valid = isTitlePath(titlePath);
  // Without a catalogue credential the request can only fail; show the way to fix it instead.
  const path = valid && configured !== false ? "titles/" + kind + "/" + id : null;
  const detail = useResource<Detail>(path);
  const ratings = useResource<Rating[]>(path && path + "/ratings");
  const screenwise = useResource<ScreenwiseGuidance | null>(path && detail.data ? path + "/screenwise" : null);
  const [refreshedSeries, setRefreshedSeries] = useState<Rating[]>();
  const watchlist = useResource<Title[]>(valid ? "watchlist" : null);
  // Watch history links straight to an episode with ?season=&episode=.
  const [params] = useSearchParams();
  const [season, setSeason] = useState(() => kind === "tv" ? /^\d+$/.exec(params.get("season") ?? "")?.[0] ?? "" : "");
  const [episode, setEpisode] = useState(() => season ? /^\d+$/.exec(params.get("episode") ?? "")?.[0] ?? "" : "");
  const episodes = useResource<Episode[]>(
    kind === "tv" && season !== "" && path ? path + "/seasons/" + season : null,
  );
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // Watch on TV keeps its panel and choices while the viewer moves between episodes.
  const [watchOpen, setWatchOpen] = useState(false);
  const [source, setSource] = useState("");
  const [target, setTarget] = useState("");
  const [resuming, setResuming] = useState(false);
  const title = detail.data;
  const onlySeason = kind === "tv" && title?.seasons.length === 1 ? String(title.seasons[0].season) : "";
  useEffect(() => {
    if (onlySeason && season === "") setSeason(onlySeason);
  }, [onlySeason, season]);
  const selected = episodes.data?.find(
    (e) => String(e.ref.episode) === episode,
  );
  const ratingsPath = selected
    ? path + "/seasons/" + selected.ref.season + "/episodes/" + selected.ref.episode + "/ratings"
    : path + "/ratings";
  const episodeRatings = useResource<Rating[]>(selected ? ratingsPath : null);
  const media = selected?.ref ?? { kind: kind as Kind, tmdb_id: Number(id) };
  const progress = useResource<Progress>(title && (kind === "movie" || selected)
    ? "progress?" + new URLSearchParams({ ref: JSON.stringify(media) }) : null);
  const savedPosition = progress.data?.status === "partial" ? progress.data.position : null;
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
      <TitleBackLink />
      {!valid && <Heading title="Invalid title" />}
      {valid && configured === false && (
        <>
          <Heading title="Title details" />
          <Empty icon="film" title="Connect your catalogue">
            <AdminHint viewer="Ask a household admin to add a TMDB credential so you can see title details.">
              Add a TMDB credential in <Link to="/settings">Settings</Link> to see title details.
            </AdminHint>
          </Empty>
        </>
      )}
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
              {savedPosition != null && progress.data && (
                <div className="title-progress">
                  {progress.data.duration ? <progress max={progress.data.duration} value={savedPosition}
                    aria-label="Watched so far" /> : null}
                  <span className="hint">
                    Watched {time(savedPosition)}{progress.data.duration ? " of " + time(progress.data.duration) : ""}
                  </span>
                  <button type="button" onClick={() => setResuming(true)}>
                    <Icon name="history" /> Resume on TV
                  </button>
                </div>
              )}
              {resuming && progress.data && (
                <ResumeDialog preferred={preferred} close={() => setResuming(false)}
                  chooseAnother={() => { setResuming(false); setWatchOpen(true); }} entry={{
                  ...progress.data, ref: media, status: "partial", updated_at: "", manual: false,
                  title: title.title,
                }} />
              )}
              <AvailabilityPanel key={refKey(media)} media={media} plexCache={plexCache} jellyfinCache={jellyfinCache} preferred={preferred}
                open={watchOpen} onOpenChange={setWatchOpen}
                sources={{ selected: source, select: setSource, target, selectTarget: setTarget }}>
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
