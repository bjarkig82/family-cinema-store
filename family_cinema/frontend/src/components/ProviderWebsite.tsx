import { useId, useState, useSyncExternalStore } from "react";
import { Link } from "react-router-dom";
import { useResource } from "../api/useResource";
import {
  flixtorSearchUrl, loadFlixtorTitlePage, removeFlixtorTitlePage, saveFlixtorTitlePage,
  loadProviderHomepage, loadTitleProviderPage, ProviderNavigationError,
  removeProviderHomepage, removeTitleProviderPage, saveProviderHomepage, saveTitleProviderPage,
} from "../api/providerNavigation";
import { titlePath, type FlixtorLookup, type ReceiverSelection, type TitleRef } from "../types";
import FlixtorDirectCast from "./FlixtorDirectCast";
import { Notice } from "./ui";

const changed = "family-cinema-provider-website-changed";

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

function PageEditor({ saved, suggested = "", save, remove, isTitle = false, linkLabel }: {
  saved: string;
  suggested?: string;
  save: (draft: string) => string;
  remove: () => void;
  isTitle?: boolean;
  linkLabel?: string;
}) {
  const [draft, setDraft] = useState(saved || suggested);
  const [error, setError] = useState("");
  const name = isTitle ? "title page" : "homepage";
  const shown = saved || suggested;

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
      {shown && <WebsiteLink url={shown} label={linkLabel ?? (isTitle ? "Open title page" : "Open homepage")} />}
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

function TitlePage({ title, homepage }: { title: TitleRef; homepage: string }) {
  const page = useSavedUrl(() => loadTitleProviderPage(title, homepage));
  return (
    <>
      <WebsiteLink url={homepage} label="Open homepage" />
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

export default function ProviderWebsite({ title }: { title?: TitleRef }) {
  const homepage = useSavedUrl(loadProviderHomepage);
  return (
    <section className="panel" aria-labelledby="provider-website-heading">
      <h2 id="provider-website-heading">Provider website</h2>
      <p className="hint">Links open in a new tab. Family Cinema cannot see your sign-in status or whether a title is available there.</p>
      <p className="hint">If the provider offers Cast, start and control playback in its own player. Family Cinema cannot cast this website or confirm playback.</p>
      {homepage === null ? <StorageUnavailable /> : title ? (
        homepage ? <TitlePage key={homepage + "|" + titlePath(title)} title={title} homepage={homepage} /> :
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

export function FlixtorTitleLinks({ title, name, preferred }: {
  title: TitleRef;
  name: string;
  preferred?: ReceiverSelection | null;
}) {
  const page = useSavedUrl(() => loadFlixtorTitlePage(title));
  const lookup = useResource<FlixtorLookup>(
    page === "" ? "flixtor/title/" + titlePath(title) : null,
  );
  const search = flixtorSearchUrl(name);
  const found = lookup.data?.status === "found" ? lookup.data.url ?? "" : "";
  const message = lookup.data?.status === "not_found"
    ? "No matching Flixtor title page was found. Search and save the correct page."
    : lookup.data?.status === "not_configured"
      ? "Add an enabled Flixtor account in Settings to fill this link automatically."
      : lookup.data?.status === "unavailable"
        ? "Automatic Flixtor lookup is unavailable. Search or paste the page address."
        : "";
  return (
    <section className="panel" aria-labelledby="flixtor-title-links-heading">
      <h2 id="flixtor-title-links-heading">Flixtor</h2>
      <p className="hint">
        When an enabled Flixtor account is saved, Family Cinema signs in there to find this
        title's page. It does not verify playback access. Browser playback stays in Flixtor's
        own player; experimental direct Cast is separate and movie-only.
      </p>
      {page === null ? <StorageUnavailable /> : (
        <>
          {!page && !found && search && <WebsiteLink url={search} label="Search on Flixtor" />}
          {!page && !found && (
            <p className="hint">
              Save the exact title page after checking the title and year on Flixtor. This
              shortcut stays in this browser.
            </p>
          )}
          {!page && found && (
            <p className="hint">
              Found automatically with the saved Flixtor account. Save it to keep this
              shortcut in this browser.
            </p>
          )}
          {!page && lookup.loading && <p className="hint" role="status">Searching Flixtor…</p>}
          <PageEditor key={titlePath(title) + "|" + (page || found)} saved={page} suggested={found}
            isTitle linkLabel="Open in Flixtor"
            save={draft => saveFlixtorTitlePage(title, draft)}
            remove={() => removeFlixtorTitlePage(title)} />
        </>
      )}
      {title.kind === "movie" && <FlixtorDirectCast key={titlePath(title)} title={title} preferred={preferred} />}
      {message && <p className="hint" role="status">{message}</p>}
      {lookup.error && (
        <Notice message="Automatic Flixtor lookup is unavailable. Search or paste the page address."
          retry={lookup.reload} />
      )}
    </section>
  );
}
