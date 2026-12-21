import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import LibraryCopies from "./LibraryCopies";
import QueueSource from "./QueueSource";
import StreamingChoices, { type SourceSelection } from "./StreamingChoices";
import { useJellyfinAvailability, type JellyfinCache } from "./JellyfinDirectCast";
import { usePlexAvailability, type PlexCache } from "./PlexDirectCast";
import { useAvailabilityExpiry } from "../api/useAvailabilityExpiry";
import { useResource } from "../api/useResource";
import { errorText, send } from "../api/client";
import { type Availability, type MediaRef, type ReceiverSelection, titleOf } from "../types";
import {
  AdminHint,
  Credit,
  External,
  Icon,
  Loading,
  Notice,
  dateTime,
  human,
  safeLink,
  useIsAdmin,
} from "./ui";

// Rows a household member can't act on; administrators still see them to finish setup.
const hiddenFromViewers = new Set(["unsupported", "not_configured"]);
/** Provider statuses in household words; the region says where a listing applies. */
function sourceStatus(status: string, region: string) {
  const labels: Record<string, string> = {
    available: "Listed in " + region,
    unavailable: "Not listed in " + region,
    unknown: "Not confirmed",
    ambiguous: "Several matches",
    stale: "Out of date",
    not_checked: "Not checked yet",
    unsupported: "Not supported",
    not_configured: "Not set up",
    auth_required: "Needs sign-in",
  };
  const text = labels[status] ?? human(status);
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function availabilityArgs(ref: MediaRef) {
  const title = titleOf(ref);
  return {
    kind: title.kind,
    id: title.tmdb_id,
    ...("series" in ref ? { season: ref.season, episode: ref.episode } : {}),
  };
}
export function availabilityPath(ref: MediaRef) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(availabilityArgs(ref)))
    query.set(key, String(value));
  return "availability?" + query;
}
export default function AvailabilityPanel({
  media,
  plexCache,
  jellyfinCache,
  children,
  preferred,
  open: watchOpen,
  onOpenChange,
  sources,
}: {
  media: MediaRef;
  plexCache: PlexCache;
  jellyfinCache: JellyfinCache;
  children?: ReactNode;
  preferred?: ReceiverSelection | null;
  /** Owned by the title page so choosing another episode keeps the panel and its choices. */
  open: boolean;
  onOpenChange: (open: boolean) => void;
  sources?: SourceSelection;
}) {
  const watchPanelId = useId();
  const admin = useIsAdmin();
  // Opened for a new episode: check its availability as an opening click would.
  const checkOnOpen = useRef(watchOpen);
  const result = useResource<Availability[]>(availabilityPath(media));
  const plex = usePlexAvailability(media, plexCache);
  const jellyfin = useJellyfinAvailability(media, jellyfinCache);
  const [updated, setUpdated] = useState<Availability[]>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const records = useAvailabilityExpiry(updated ?? result.data);
  const regional = records?.find(record => record.provider === "tmdb");
  const fresh = !!regional?.expires_at && Date.parse(regional.expires_at) > Date.now()
    && !regional.last_error && ["available", "unavailable", "unknown", "ambiguous"].includes(regional.status);
  const canChoose = fresh && regional.scope_status === "available" && ["available", "unknown"].includes(regional.status);
  const cooldown = !!regional?.retry_after && Date.parse(regional.retry_after) > Date.now();
  async function check() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      setUpdated(
        await send<Availability[]>(
          "availability/refresh",
          "POST",
          availabilityArgs(media),
        ),
      );
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  function toggleWatch() {
    checkOnOpen.current = !watchOpen;
    onOpenChange(!watchOpen);
  }
  // An opening click can precede the cached response. Wait for that result
  // and consume the click once, including when effects are replayed.
  useEffect(() => {
    if (!watchOpen || result.loading || !checkOnOpen.current) return;
    checkOnOpen.current = false;
    if (!fresh && !cooldown && !busy && regional?.status !== "not_configured") void check();
  });
  return (
    <section className="availability">
      <div className="button-row">
        <button className="primary" type="button" onClick={toggleWatch}
          aria-expanded={watchOpen} aria-controls={watchPanelId}>
          <Icon name="cast" /> Watch on TV
          <span className="disclosure-mark" aria-hidden="true">{watchOpen ? "▴" : "▾"}</span>
        </button>
        {children}
      </div>
      {watchOpen && (
        <section className="watch-tv-panel" id={watchPanelId} aria-label="Watch on TV">
          {("series" in media || media.kind === "movie") && <LibraryCopies media={media} preferred={preferred} />}
          <StreamingChoices
            media={media}
            sources={sources}
            plexAvailability={plex}
            jellyfinAvailability={jellyfin}
            preferred={preferred}
            lookup={canChoose && !busy && !result.loading && !error
              ? { ...availabilityArgs(media), region: regional.region } : null}
            fallback={busy || result.loading ? <p role="status">Checking streaming availability…</p>
              : error ? <Notice message={error} retry={check} />
              : regional?.status === "not_configured" ? <p><AdminHint viewer="Streaming services aren't set up yet. Ask a household admin to add a TMDB credential.">
                  Set up TMDB in <Link to="/settings">Settings</Link> to find streaming services.</AdminHint></p>
              : <div className="watch-tv-empty" role="status">
                <strong>No streaming options yet</strong>
                <p>{regional?.status === "unavailable" ? "No streaming offers reported" : "No current streaming listing"}{regional?.region ? " in " + regional.region : ""} for this selection.</p>
                {cooldown ? <p>Check again after {dateTime(regional.retry_after!)}.</p>
                  : <button type="button" onClick={check}>Refresh streaming availability</button>}</div>}
          />
          {!busy && regional && <Credit source={regional.attribution} />}
        </section>
      )}
      <details>
        <summary>Viewing options &amp; download sources</summary>
        <button type="button" onClick={check} disabled={busy}>{busy ? "Checking…" : "Check availability"}</button>
        <p className="hint">
          Regional availability
          {"series" in media ? " for the selected episode" : ""}.
        </p>
        <Notice
          message={error || result.error}
          retry={result.error ? result.reload : undefined}
        />
        {result.loading && !updated && <Loading />}
        {records?.filter(r => admin || !hiddenFromViewers.has(r.status)).map((r) => (
          <section className="provider-row" key={r.provider} aria-labelledby={"source-" + r.provider}>
            <div className="inline">
              <strong id={"source-" + r.provider}>
                {r.provider === "flixtor"
                  ? "Flixtor"
                  : r.provider === "mock" ? "Demo provider" : r.provider.toUpperCase()}
              </strong>
              <span className="state sentence">{sourceStatus(r.status, r.region || "your region")}</span>
              <small>{r.region}</small>
            </div>
            {r.scope && (
              <p>
                {r.status === "stale" ? "Last reported " : ""}
                {human(r.scope)} listing · {human(r.scope_status ?? "unknown")}
              </p>
            )}
            {r.status === "stale" && (
              <p>Last observation · {human(r.observed_status ?? "unknown")}</p>
            )}
            {r.status === "auth_required" && r.provider !== "mock" && <p><AdminHint viewer="A household admin needs to reconnect this provider.">
              Manage the provider connection in <Link to="/settings">Settings</Link>.</AdminHint></p>}
            {r.status === "ambiguous" && <p>Multiple provider listings match this selection.</p>}
            {r.offers?.length > 0 && (
              <p>
                {r.offers.map((o) => o.name + " (" + o.type + ")").join(" · ")}
              </p>
            )}
            {r.provider !== "flixtor" && !!r.qualities?.length && <p>{r.qualities.join(", ")}</p>}
            {r.checked_at && <small>Checked {dateTime(r.checked_at)}</small>}
            {r.last_error && <p>{human(r.last_error)}</p>}
            {r.retry_after && (
              <small>Retry after {dateTime(r.retry_after)}</small>
            )}
            {safeLink(r.link) && (
              <p>
                <External href={r.link}>
                  {r.provider === "tmdb" ? "View regional watch listing on TMDB" : "Open provider information"} <Icon name="external" />
                </External>
              </p>
            )}
            <Credit source={r.attribution} />
            {r.status === "available" && r.source_id && ("series" in media || media.kind === "movie") && (
              <QueueSource media={media} source={r.source_id} />
            )}
          </section>
        ))}
      </details>
    </section>
  );
}
