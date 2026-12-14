import { useId, useState, useSyncExternalStore } from "react";
import { Link } from "react-router-dom";
import {
  loadProviderHomepage, loadTitleProviderPage, ProviderNavigationError,
  removeProviderHomepage, removeTitleProviderPage, saveProviderHomepage, saveTitleProviderPage,
} from "../api/providerNavigation";
import { titlePath, type TitleRef, refLabel } from "../types";
import { Notice } from "./ui";

const changed = "family-cinema-provider-website-changed";

/**
 * Flixtor attribution type matching the backend Attribution
 */
type FlixtorAttribution = {
  provider: string;
  source_url: string;
  notice: string;
};

/**
 * Flixtor watch URL format for direct streaming
 */
const FLIXTOR_WATCH_URL = (title: string, kind: "movie" | "tv", tmdbId: number) =>
  `https://www.flixtor.com/${kind}/${tmdbId}/`;

function subscribe(refresh: () => void) {
  window.addEventListener("storage", refresh);
  window.addEventListener("pageshow", refresh);
  window.addEventListener(changed, refresh);
  return () => {
    window.removeEventListener("storage", refresh);
    window.removeEventListener("pageshow", refresh);
    window.removeEventListener(changed, refresh);
  };
}

function refresh() {
  window.dispatchEvent(new Event(changed));
}

function useSavedUrl(read: () => string) {
  return useSyncExternalStore(subscribe, () => {
    try {
      return read();
    } catch {
      return null;
    }
  });
}

function WebsiteLink({ url, label }: { url: string; label: string }) {
  const hostId = useId();
  return (
    <p className="button-row">
      <a href={url} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer" aria-describedby={hostId}>
        {label}
      </a>
      <span id={hostId} className="hint provider-host">{new URL(url).host}</span>
    </p>
  );
}

function PageEditor({ saved, save, remove, isTitle = false }: {
  saved: string;
  save: (draft: string) => string;
  remove: () => void;
  isTitle?: boolean;
}) {
  const [draft, setDraft] = useState(saved);
  const [error, setError] = useState("");
  const name = isTitle ? "title page" : "homepage";

  function update(action: () => void) {
    try {
      action();
      setError("");
      refresh();
    } catch (cause) {
      setError(cause instanceof ProviderNavigationError ? cause.message : "Could not update the link in this browser.");
      refresh();
    }
  }

  return (
    <>
      {saved && <WebsiteLink url={saved} label={isTitle ? "Open title page" : "Open homepage"} />}
      <form noValidate onSubmit={event => {
        event.preventDefault();
        update(() => setDraft(save(draft)));
      }}>
        <label>
          {isTitle ? "Title page URL" : "Provider homepage URL"}
          <input type="url" value={draft} autoComplete="off" spellCheck={false}
            onChange={event => { setDraft(event.target.value); setError(""); }} />
        </label>
        <div className="button-row">
          <button type="submit" disabled={!draft.trim() || draft === saved}>Save {name}</button>
          {saved && <button type="button" onClick={() => update(remove)}>Remove {name}</button>}
        </div>
      </form>
      <Notice message={error} />
    </>
  );
}

function StorageUnavailable() {
  return <Notice message="Browser storage is unavailable. Allow local storage to manage provider links." retry={refresh} />;
}

function TitlePage({ title, titleName, homepage }: { title: TitleRef; titleName?: string; homepage: string }) {
  const page = useSavedUrl(() => loadTitleProviderPage(title, homepage));
  
  // Generate Flixtor watch URL for "View on Flixtor" link
  const flixtorWatchUrl = FLIXTOR_WATCH_URL(
    titleName || refLabel(title), 
    title.kind, 
    title.tmdb_id 
  );

  return (
    <>
      <WebsiteLink url={homepage} label="Open homepage" />
      {flixtorWatchUrl && <WebsiteLink url={flixtorWatchUrl} label="View on Flixtor" />}
      <p className="hint">
        Save a public HTTPS page on this site for this {title.kind === "tv" ? "series" : "movie"}. Omit query strings and fragments.
      </p>
      {page === null ? <StorageUnavailable /> : (
        <PageEditor key={page} saved={page} isTitle
          save={draft => saveTitleProviderPage(title, homepage, draft)}
          remove={() => removeTitleProviderPage(title, homepage)} />
      )}
    </>
  );
}

export default function ProviderWebsite({ title, titleName }: { title?: TitleRef; titleName?: string }) {
  const homepage = useSavedUrl(loadProviderHomepage);

  return (
    <section className="panel" aria-labelledby="provider-website-heading">
      <h2 id="provider-website-heading">Provider website</h2>
      <p className="hint">Links open in a new tab. Family Cinema cannot see your sign-in status or whether a title is available there.</p>
      <p className="hint">If the provider offers Cast, start and control playback in its own player. Family Cinema cannot cast this website or confirm playback.</p>
      <p className="hint">
        Some providers generate links based on metadata (e.g., TMDB ID). These may direct to a "watch" page where you can view availability with login.
      </p>
      {homepage === null ? <StorageUnavailable /> : title ? (
        homepage ? <TitlePage key={homepage + "|" + titlePath(title)} title={title} titleName={titleName} homepage={homepage} /> :
          <Link to="/settings">Set a provider homepage in Settings</Link>
      ) : (
        <>
          <p className="hint">Save a public HTTPS homepage in this browser. Replacing or removing it clears its saved title pages.</p>
          <PageEditor key={homepage} saved={homepage} save={saveProviderHomepage} remove={removeProviderHomepage} />
        </>
      )}
    </section>
  );
}

export type { FlixtorAttribution };
