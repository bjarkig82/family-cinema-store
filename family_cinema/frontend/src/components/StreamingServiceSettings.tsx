import { useState } from "react";
import { errorText } from "../api/client";
import { streamingAction, type StreamingServices } from "../api/streaming";
import { useResource } from "../api/useResource";
import { Loading, Notice } from "./ui";

export default function StreamingServiceSettings() {
  const resource = useResource<StreamingServices>("settings/streaming");
  const [draft, setDraft] = useState<string[]>();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const settings = resource.data;
  const selected = draft ?? settings?.enabled_services ?? [];

  async function removeLink({kind, id, region}: StreamingServices["saved_links"][number]) {
    if (!settings?.can_manage || busy) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await streamingAction("streaming/netflix-link", "DELETE", {kind, id, region});
      resource.reload();
      setMessage("Netflix title link removed.");
    } catch (e) {
      setError(errorText(e));
    } finally { setBusy(false); }
  }

  async function save() {
    if (!draft || !settings?.can_manage || busy) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await streamingAction("settings/streaming", "PUT", { enabled_services: draft });
      resource.reload();
      setDraft(undefined);
      setMessage("Streaming services saved.");
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel" aria-labelledby="streaming-services-heading">
      <h2 id="streaming-services-heading">Streaming services</h2>
      <p className="hint">Choose the services your household uses. Sign in on the provider app on your playback device. Family Cinema cannot verify subscriptions or purchases.</p>
      {resource.loading && <Loading />}
      <Notice message={resource.error} retry={resource.reload} />
      {Array.isArray(settings?.services) && !resource.error && (
        <>
          <fieldset disabled={busy || !settings.can_manage}>
            <legend>Household services</legend>
            {settings.services.map(service => (
              <label className="inline" key={service.id}>
                <input type="checkbox" checked={selected.includes(service.id)} onChange={event => {
                  setDraft(event.target.checked ? [...selected, service.id] : selected.filter(id => id !== service.id));
                  setMessage("");
                }} />
                {service.name}
              </label>
            ))}
          </fieldset>
          {settings.can_manage ? <button type="button" disabled={!draft || busy} onClick={() => void save()}>Save streaming services</button>
            : <p className="hint">An administrator can change these household choices.</p>}
          {settings.can_manage && !!settings.saved_links?.length && (
            <section aria-label="Saved Netflix title links">
              <h3>Saved Netflix title links</h3>
              {settings.saved_links.map(link => (
                <p key={[link.kind, link.id, link.region].join("-")}>
                  {link.kind === "movie" ? "Movie" : "Series"} · TMDB {link.id} · {link.region}
                  {" "}<button type="button" disabled={busy} aria-label={`Remove Netflix link for ${link.kind} ${link.id} in ${link.region}`} onClick={() => void removeLink(link)}>Remove</button>
                </p>
              ))}
            </section>
          )}
        </>
      )}
      {message && <p role="status">{message}</p>}
      <Notice message={error} />
    </section>
  );
}
