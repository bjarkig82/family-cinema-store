import { useEffect, useState } from "react";
import { apiFetch } from "../api/client";
import { useResource } from "../api/useResource";
import { dateTime, Loading, Notice } from "./ui";

const labels = {
  disabled: "Disabled", scheduled: "Scheduled", refreshing: "Refreshing", ready: "Ready", error: "Refresh failed",
};
const reasons = {
  unavailable: "IMDb's dataset is unavailable.",
  invalid_dataset: "The downloaded dataset failed validation.",
  insufficient_space: "There is too little free space to refresh the cache.",
  interrupted: "The last refresh was interrupted.",
  busy: "Another refresh is already running.",
};
interface CacheStatus {
  enabled: boolean;
  status: keyof typeof labels;
  rows: number;
  updated_at: string | null;
  last_checked_at: string | null;
  next_refresh_at: string | null;
  error: keyof typeof reasons | null;
  can_manage: boolean;
}

export default function ImdbRatingsCache() {
  const cache = useResource<CacheStatus>("settings/imdb-cache");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const state = cache.data;
  const refreshStatus = cache.reload;
  useEffect(() => {
    if (!state?.enabled || cache.error) return;
    const next = state.next_refresh_at ? Date.parse(state.next_refresh_at) : NaN;
    if (state.status !== "refreshing" && state.status !== "scheduled" && !Number.isFinite(next)) return;
    const delay = state.status === "refreshing" || !Number.isFinite(next)
      ? 3000 : Math.max(3000, Math.min(86400000, next - Date.now()));
    const timer = window.setTimeout(refreshStatus, delay);
    return () => window.clearTimeout(timer);
  }, [state, cache.error, refreshStatus]);

  async function change(action: "enable" | "refresh" | "disable") {
    if (busy || !state?.can_manage) return;
    setBusy(true);
    setError("");
    try {
      await apiFetch("api/settings/imdb-cache/" + action, {
        method: "POST", headers: { "X-Family-Cinema-IMDb": "1" },
      });
    } catch (e) {
      const limited = e instanceof Error && (e.message.includes("429") || e.message === "Wait before requesting another IMDb refresh.");
      setError(limited ? "A refresh was requested recently. Try again later." : "The cache request could not be completed.");
    } finally {
      refreshStatus();
      setBusy(false);
    }
  }

  return (
    <section className="panel" aria-labelledby="imdb-cache-heading">
      <h2 id="imdb-cache-heading">IMDb ratings cache</h2>
      <p>Enable a local copy of IMDb user ratings and vote counts for personal, non-commercial use only. Family Cinema checks for updates nightly at 03:00 UTC.</p>
      <p className="credit">
        <a href="https://data.imdb.com/non-commercial-datasets/" target="_blank" rel="noreferrer">IMDb datasets</a>
        {" · "}<a href="https://help.imdb.com/article/imdb/general-information/can-i-use-imdb-data-in-my-software/G5JTRESSHJBBHTGX" target="_blank" rel="noreferrer">Non-commercial licensing</a>
        {" · "}<a href="https://www.imdb.com/conditions" target="_blank" rel="noreferrer">Conditions of use</a>
      </p>
      {cache.loading && <Loading label="Loading IMDb cache status." />}
      <Notice message={cache.error ? "IMDb cache status is unavailable." : undefined} retry={refreshStatus} />
      {state && !cache.error && Object.hasOwn(labels, state.status) && (
        <>
          <p role="status">{labels[state.status]}</p>
          {state.enabled && (
            <div className="hint">
              <p>{state.rows.toLocaleString()} cached ratings</p>
              {state.updated_at && <p>Dataset updated <time dateTime={state.updated_at}>{dateTime(state.updated_at)}</time></p>}
              {state.last_checked_at && <p>Last checked <time dateTime={state.last_checked_at}>{dateTime(state.last_checked_at)}</time></p>}
              {state.next_refresh_at && <p>Next check <time dateTime={state.next_refresh_at}>{dateTime(state.next_refresh_at)}</time></p>}
              {state.error && <p>{reasons[state.error] ?? "The last refresh did not complete."}</p>}
            </div>
          )}
          {state.can_manage && <div className="button-row">
            {state.enabled ? <>
              <button disabled={busy || state.status === "refreshing"} onClick={() => void change("refresh")}>Refresh IMDb cache</button>
              <button disabled={busy} onClick={() => void change("disable")}>Disable IMDb cache</button>
            </> : <button disabled={busy} onClick={() => void change("enable")}>Enable IMDb cache</button>}
          </div>}
        </>
      )}
      <Notice message={error} />
    </section>
  );
}
