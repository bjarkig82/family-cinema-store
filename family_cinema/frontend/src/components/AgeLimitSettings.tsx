import { useState } from "react";
import { errorText, send } from "../api/client";
import { useResource } from "../api/useResource";
import { Icon, Loading, Notice } from "./ui";

type Account = { id: string; name: string; age_limit: number | null };
type AgeLimits = { roster_available: boolean; accounts: Account[] };

function LimitEditor({ account, identifier, reload }: {
  account?: Account;
  identifier: string;
  reload: () => void;
}) {
  const [limit, setLimit] = useState(account?.age_limit?.toString() ?? "");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const savedLimit = account?.age_limit?.toString() ?? "";

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (!/^[a-f0-9]{32}$/.test(identifier)) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await send(`settings/age-limits/${identifier}`, "PUT", { age_limit: limit === "" ? null : Number(limit) });
      setMessage(limit === "" ? "Age limit cleared." : "Age limit saved.");
      reload();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={save}>
      <fieldset disabled={busy}>
        <label>
          Maximum age
          <select value={limit} onChange={(event) => { setLimit(event.target.value); setMessage(""); }}>
            <option value="">No age limit</option>
            {Array.from({ length: 19 }, (_, age) => <option key={age} value={age}>{age}</option>)}
          </select>
        </label>
        <div className="button-row">
          <button type="submit" className="primary" disabled={limit === savedLimit}>Save age limit</button>
          {message && <span role="status">{message}</span>}
        </div>
      </fieldset>
      <Notice message={error} />
    </form>
  );
}

export default function AgeLimitSettings() {
  const { data, loading, error, reload } = useResource<AgeLimits>("settings/age-limits");
  const [selected, setSelected] = useState("");
  const [manualId, setManualId] = useState("");
  const identifier = selected === "manual" ? manualId.trim().toLowerCase() : selected;
  const accounts = data?.accounts ?? [];
  const account = accounts.find((item) => item.id === identifier);
  const validId = /^[a-f0-9]{32}$/.test(identifier);
  return (
    <section className="panel" aria-labelledby="age-limits-heading">
      <h2 id="age-limits-heading"><Icon name="shield" />Age limits</h2>
      <p>Set one limit for movies and TV per Home Assistant account. Restricted accounts only see titles with age guidance within their limit.</p>
      {loading && <Loading label="Loading Home Assistant accounts…" />}
      <Notice message={error} retry={reload} />
      {data && (
        <>
          {!data.roster_available && (
            <p className="hint">The account list is unavailable. You can paste an ID from Home Assistant Settings → People → Users.</p>
          )}
          <label>
            Home Assistant account
            <select value={selected} onChange={(event) => setSelected(event.target.value)}>
              <option value="">Select an account</option>
              {accounts.map(({ id, name }) => (
                <option key={id} value={id}>{name === id ? id : `${name} · ${id.slice(-6)}`}</option>
              ))}
              <option value="manual">Enter a user ID</option>
            </select>
          </label>
          {selected === "manual" && (
            <label>
              Home Assistant user ID
              <input value={manualId} maxLength={32} autoComplete="off" spellCheck={false}
                onChange={(event) => setManualId(event.target.value)} />
            </label>
          )}
          {validId && <LimitEditor key={identifier} account={account} identifier={identifier} reload={reload} />}
        </>
      )}
    </section>
  );
}
