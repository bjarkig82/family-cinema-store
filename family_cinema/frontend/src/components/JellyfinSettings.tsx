import { useEffect, useRef, useState } from "react";
import { apiFetch, errorText } from "../api/client";
import { useResource } from "../api/useResource";
import type { JellyfinCheckResult, JellyfinSettingsView } from "../types";
import { Loading, Notice, dateTime } from "./ui";

const path = "settings/jellyfin";
const headers = { "X-Family-Cinema-Jellyfin": "1" };
const POLL_MS = 3000;

const checkMessages: Record<JellyfinCheckResult, string> = {
  ok: "Jellyfin is connected.",
  rejected: "Jellyfin no longer accepts this sign-in. Sign in again.",
  unreachable: "Family Cinema couldn't reach Jellyfin. Check the address and that the server is running.",
  timeout: "Jellyfin took too long to answer. Try again.",
  different_server: "A different Jellyfin server answered at this address. Sign in again.",
  outdated: "This Jellyfin server is too old. Update Jellyfin.",
  address_refused: "Use a secure https address for a Jellyfin server outside your local network.",
};

function call<T>(method: string, suffix = "", body?: unknown) {
  return apiFetch<T>("api/" + path + suffix, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

function Warnings({ view }: { view: JellyfinSettingsView }) {
  return (
    <>
      {view.administrator && <p className="warning-text">
        This is a Jellyfin administrator account. Everyone who uses Family Cinema casts through it, and it can manage your whole Jellyfin server. Sign in with an ordinary Jellyfin user instead.
      </p>}
      {!view.transcoding_allowed && <p className="warning-text">
        This Jellyfin user isn't allowed playback that requires transcoding, so files your TV can't play directly won't cast. Turn it on for this user in Jellyfin.
      </p>}
    </>
  );
}

function Controls({ initial }: { initial: JellyfinSettingsView }) {
  const [view, setView] = useState(initial);
  const [serverUrl, setServerUrl] = useState(initial.server_url ?? "");
  const [browserUrl, setBrowserUrl] = useState(initial.browser_url ?? "");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const code = view.quick_connect_code;

  function show(next: JellyfinSettingsView) {
    setView(next);
    setBrowserUrl(next.browser_url ?? "");
    if (next.status !== "connected" && !next.quick_connect_code && next.server_url)
      setServerUrl(next.server_url);
  }

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setMessage("");
    setError("");
    try {
      await action();
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      setBusy(false);
    }
  }

  const addresses = () => {
    const server = serverUrl.trim();
    const browser = browserUrl.trim();
    return browser ? { server_url: server, browser_url: browser } : { server_url: server };
  };

  function signIn() {
    const credentials = { ...addresses(), username: username.trim(), password };
    setPassword("");
    void run(async () => show(await call<JellyfinSettingsView>("POST", "/sign-in", credentials)));
  }

  function startQuickConnect() {
    if (!serverUrl.trim()) {
      setMessage("");
      setError("Enter the server address first.");
      return;
    }
    void run(async () => show(await call<JellyfinSettingsView>("POST", "/quick-connect", addresses())));
  }

  // Poll only while a code is shown; the cleanup stops it on connect, cancel, expiry and unmount.
  const polling = useRef(false);
  useEffect(() => {
    if (!code) return;
    let active = true;
    const timer = window.setInterval(async () => {
      if (polling.current) return;
      polling.current = true;
      try {
        const next = await call<JellyfinSettingsView>("PUT", "/quick-connect");
        if (active) {
          setError("");
          show(next);
        }
      } catch (failure) {
        if (active) setError(errorText(failure));
      } finally {
        polling.current = false;
      }
    }, POLL_MS);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [code]);

  if (view.status === "connected") {
    return (
      <>
        <p role="status"><strong>{view.server_name ?? "Jellyfin"}</strong></p>
        <p className="hint">
          Signed in as {view.user_name ?? "a Jellyfin user"}
          {view.checked_at && <> · Last checked <time dateTime={view.checked_at}>{dateTime(view.checked_at)}</time></>}
          {view.encrypted === false && <> <span className="provider-status">Not encrypted (local network)</span></>}
        </p>
        <Warnings view={view} />
        <form onSubmit={event => {
          event.preventDefault();
          const value = browserUrl.trim();
          void run(async () => {
            show(await call<JellyfinSettingsView>("PUT", "/browser-url", { browser_url: value || null }));
            setMessage("Address for browsers saved.");
          });
        }}>
          <fieldset disabled={busy}>
            <label>
              Address for browsers
              <input type="url" maxLength={2048} value={browserUrl} onChange={event => setBrowserUrl(event.target.value)} />
            </label>
            <small>Used for links that open Jellyfin in a browser. Leave blank to use the server address.</small>
            <div className="button-row">
              <button type="submit">Save</button>
            </div>
          </fieldset>
        </form>
        <div className="button-row">
          <button type="button" disabled={busy} onClick={() => void run(async () => {
            const { result, view: next } = await call<{ result: JellyfinCheckResult; view: JellyfinSettingsView }>("POST", "/check");
            show(next);
            setMessage(checkMessages[result] ?? "Family Cinema couldn't check Jellyfin.");
          })}>Check Jellyfin connection</button>
          <button type="button" disabled={busy} onClick={() => void run(async () => show(await call<JellyfinSettingsView>("DELETE")))}>
            Disconnect Jellyfin
          </button>
        </div>
        {message && <p role="status">{message}</p>}
        <Notice message={error} />
      </>
    );
  }

  return (
    <>
      {view.status === "reauthorization_required" && <p role="status">Jellyfin needs you to sign in again.</p>}
      {message && <p role="status">{message}</p>}
      {code ? (
        <>
          <p role="status">Enter code <strong>{code}</strong> in Jellyfin under your user's <strong>Quick Connect</strong> page.</p>
          <div className="button-row">
            <button type="button" disabled={busy} onClick={() => void run(async () =>
              show(await call<JellyfinSettingsView>("DELETE", "/quick-connect")))}>Cancel</button>
          </div>
        </>
      ) : (
        <>
          <p className="hint">
            Family Cinema uses one Jellyfin user to find titles and cast for everyone in the household.
          </p>
          <form onSubmit={event => { event.preventDefault(); signIn(); }}>
            <fieldset disabled={busy}>
              <label>
                Server address
                <input type="url" required maxLength={2048} placeholder="http://192.168.1.20:8096"
                  value={serverUrl} onChange={event => setServerUrl(event.target.value)} />
              </label>
              <label>
                Address for browsers (optional)
                <input type="url" maxLength={2048} value={browserUrl} onChange={event => setBrowserUrl(event.target.value)} />
              </label>
              <label>
                Username
                <input type="text" autoComplete="username" required maxLength={256}
                  value={username} onChange={event => setUsername(event.target.value)} />
              </label>
              <label>
                Password
                <input type="password" autoComplete="current-password" maxLength={1024}
                  value={password} onChange={event => setPassword(event.target.value)} />
              </label>
              <div className="button-row">
                <button type="submit" className="primary">Sign in</button>
                <button type="button" onClick={startQuickConnect}>Use Quick Connect</button>
              </div>
            </fieldset>
          </form>
        </>
      )}
      <Notice message={error} />
    </>
  );
}

const statusText = {
  connected: "Connected",
  reauthorization_required: "Needs to be signed in again",
  disconnected: "Not connected",
} as const;

export default function JellyfinSettings() {
  const { data, error, loading, reload } = useResource<JellyfinSettingsView>(path);
  const view = data && typeof data.status === "string" ? data : undefined;
  return (
    <section className="panel" aria-labelledby="jellyfin-server-heading">
      <h2 id="jellyfin-server-heading">Jellyfin server</h2>
      {loading && <Loading />}
      <Notice message={error} retry={reload} />
      {view?.can_manage === true && <Controls initial={view} />}
      {view && view.can_manage !== true && <p role="status">{statusText[view.status]}</p>}
    </section>
  );
}
