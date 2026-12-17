import { useState } from "react";
import { apiFetch, errorText } from "../api/client";
import { useResource } from "../api/useResource";
import { Loading, MINIMUM_SUPERVISOR, Notice } from "./ui";

type Account = {
  enabled: boolean;
  email: string | null;
  password_saved: boolean;
  status: "disabled" | "unverified";
  last_successful_connection_at: string | null;
  can_manage: boolean;
  credential_revision: string | null;
};

const path = "settings/flixtor";

function AccountForm({ initial }: { initial: Account }) {
  const [account, setAccount] = useState(initial);
  const [enabled, setEnabled] = useState(initial.enabled);
  const [email, setEmail] = useState(initial.email ?? "");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const emailValue = email.trim();
  const emailChanged = emailValue !== (account.email ?? "");
  const needsEmail = enabled || account.password_saved || Boolean(password);
  const needsPassword = emailChanged || (enabled && !account.password_saved);
  const editsCredentials = emailChanged || Boolean(password);
  const changed = enabled !== account.enabled || editsCredentials;
  const lastSuccess = account.last_successful_connection_at;

  async function update(method: "PUT" | "DELETE") {
    setBusy(true);
    setError("");
    setMessage("");
    const headers = new Headers({ "X-Family-Cinema-Flixtor": "1" });
    if ((method === "DELETE" || editsCredentials) && account.credential_revision)
      headers.set("If-Match", account.credential_revision);
    const body = method === "PUT"
      ? JSON.stringify(editsCredentials ? { enabled, email: emailValue, password } : { enabled })
      : undefined;
    setPassword("");
    try {
      const result = await apiFetch<Account>("api/" + path, { method, body, headers });
      setAccount(result);
      setEnabled(result.enabled);
      setEmail(result.email ?? "");
      setMessage(method === "PUT" ? "Flixtor settings saved." : "Flixtor credentials removed.");
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={event => { event.preventDefault(); void update("PUT"); }}>
      <p role="status" className="provider-status">
        {account.status === "unverified" ? "Saved for automatic title lookup" : "Disabled"}
      </p>
      <p className="hint">
        Last successful Flixtor sign-in · {lastSuccess
          ? <time dateTime={lastSuccess}>{new Date(lastSuccess).toLocaleString()}</time> : "Never"}
      </p>
      <p className="hint">
        Family Cinema uses this account to find titles and request experimental movie Cast under Watch on TV.
        Browser playback uses a separate Flixtor sign-in.
      </p>
      <fieldset disabled={busy}>
        <label className="inline">
          <input type="checkbox" checked={enabled} onChange={event => setEnabled(event.target.checked)} />
          Enable Flixtor
        </label>
        <label>
          Email
          <input type="email" autoComplete="username" maxLength={254} required={needsEmail}
            value={email} onChange={event => setEmail(event.target.value)} />
        </label>
        <label>
          Password
          <input type="password" autoComplete="new-password" maxLength={1024} required={needsPassword}
            value={password} onChange={event => setPassword(event.target.value)}
            aria-describedby={account.password_saved ? "flixtor-password-hint" : undefined} />
        </label>
        {account.password_saved && <small id="flixtor-password-hint">{emailChanged
          ? "Enter a password for the new email address."
          : "Leave blank to keep the saved password."}</small>}
        <div className="button-row">
          <button type="submit" className="primary" disabled={!changed}>Save Flixtor settings</button>
          {account.password_saved && (
            <button type="button" onClick={() => void update("DELETE")}>Remove credentials</button>
          )}
        </div>
      </fieldset>
      {message && <p role="status">{message}</p>}
      <Notice message={error} />
    </form>
  );
}

export default function FlixtorSettings() {
  const { data, error, loading, reload } = useResource<Account>(path);
  return (
    <section className="panel" aria-labelledby="flixtor-account-heading">
      <h2 id="flixtor-account-heading">Flixtor account</h2>
      {loading && <Loading />}
      <Notice message={error} retry={reload} />
      {data?.can_manage === true && <AccountForm initial={data} />}
      {data?.can_manage === false && <p className="hint">
        A Home Assistant administrator can manage this account through Ingress when Supervisor {MINIMUM_SUPERVISOR} or later is verified.
      </p>}
    </section>
  );
}
