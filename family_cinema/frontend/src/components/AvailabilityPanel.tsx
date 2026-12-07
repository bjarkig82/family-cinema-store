import { useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import QueueSource from "./QueueSource";
import StreamingChoices from "./StreamingChoices";
import { useAvailabilityExpiry } from "../api/useAvailabilityExpiry";
import { useResource } from "../api/useResource";
import { errorText, send } from "../api/client";
import { type Availability, type MediaRef, titleOf } from "../types";
import {
  Credit,
  External,
  Icon,
  Loading,
  Notice,
  dateTime,
  human,
  safeLink,
} from "./ui";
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
  children,
}: {
  media: MediaRef;
  children?: ReactNode;
}) {
  const disclosure = useRef<HTMLDetailsElement>(null);
  const result = useResource<Availability[]>(availabilityPath(media));
  const [updated, setUpdated] = useState<Availability[]>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const records = useAvailabilityExpiry(updated ?? result.data);
  async function check() {
    if (disclosure.current) disclosure.current.open = true;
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
  return (
    <section className="availability">
      <div className="button-row">
        <button className="primary" onClick={check} disabled={busy}>
          {busy ? "Checking…" : "Check availability"}
        </button>
        {children}
      </div>
      <details ref={disclosure}>
        <summary>Viewing options &amp; download sources</summary>
        <p className="hint">
          Regional availability
          {"series" in media ? " for the selected episode" : ""}.
        </p>
        <Notice
          message={error || result.error}
          retry={result.error ? result.reload : undefined}
        />
        {result.loading && !updated && <Loading />}
        {records?.map((r) => (
          <section className="provider-row" key={r.provider} aria-labelledby={"source-" + r.provider}>
            <div className="inline">
              <strong id={"source-" + r.provider}>
                {r.provider === "flixtor"
                  ? "Flixtor"
                  : r.provider === "mock" ? "Demo provider" : r.provider.toUpperCase()}
              </strong>
              <span className="state">{r.status === "auth_required" ? "Authorization required" : human(r.status)}</span>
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
            {r.status === "auth_required" && <p>Manage the provider connection in <Link to="/settings">Settings</Link>.</p>}
            {r.status === "ambiguous" && <p>Multiple provider listings match this selection.</p>}
            {r.provider === "tmdb" && !busy && !error && !r.last_error && r.scope_status === "available" && (r.status === "available" || r.status === "unknown") && (
              <StreamingChoices key={r.region + r.checked_at} lookup={{...availabilityArgs(media), region: r.region}} />
            )}
            {(r.provider !== "tmdb" || r.status === "stale") && r.offers?.length > 0 && (
              <p>
                {r.offers.map((o) => o.name + " (" + o.type + ")").join(" · ")}
              </p>
            )}
            {r.provider !== "flixtor" && (
              <p>
                {r.qualities?.length
                  ? r.qualities.join(", ")
                  : "Quality unknown"}
              </p>
            )}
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
