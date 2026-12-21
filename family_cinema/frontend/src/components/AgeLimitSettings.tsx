import { useRef, useState } from "react";
import { errorText, send } from "../api/client";
import { useResource } from "../api/useResource";
import { Icon, Loading, Notice } from "./ui";

type Account = { id: string; name: string; age_limit: number | null };
type AgeLimits = { roster_available: boolean; accounts: Account[] };

export const accountLabel = ({ id, name }: Account) => name === id ? id : `${name} · ${id.slice(-6)}`;

function LimitRow({ account, reload }: { account: Account; reload: () => void }) {
  const [limit, setLimit] = useState(account.age_limit?.toString() ?? "");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const savedLimit = account.age_limit?.toString() ?? "";
  const label = accountLabel(account);
  const formId = `age-limit-${account.id}`;

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await send(`settings/age-limits/${account.id}`, "PUT", { age_limit: limit === "" ? null : Number(limit) });
      setMessage(limit === "" ? "Age limit cleared." : "Age limit saved.");
      reload();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <tr>
      <th scope="row">
        {account.name === account.id ? <span className="account-id">{account.id}</span> : (
          <><span className="account-name">{account.name}</span><span className="account-id"> · {account.id.slice(-6)}</span></>
        )}
      </th>
      <td>
        <select aria-label={`Maximum age for ${label}`} value={limit} disabled={busy}
          onChange={(event) => { setLimit(event.target.value); setMessage(""); setError(""); }}>
          <option value="">No age limit</option>
          {Array.from({ length: 19 }, (_, age) => <option key={age} value={age}>{age}</option>)}
        </select>
      </td>
      <td>
        <form id={formId} onSubmit={save}>
          <div className="button-row">
            <button type="submit" className="primary" disabled={busy || limit === savedLimit}
              aria-label={`Save age limit for ${label}`}>Save</button>
            {message && <span role="status">{message}</span>}
          </div>
          <Notice message={error} />
        </form>
      </td>
    </tr>
  );
}

export default function AgeLimitSettings() {
  const { data, loading, error, reload } = useResource<AgeLimits>("settings/age-limits");
  const [manualId, setManualId] = useState("");
  const accounts = data?.accounts ?? [];
  const identifier = manualId.trim().toLowerCase();
  // Accounts shown this visit stay listed after a clear, even if the backend stops returning them.
  const seen = useRef(new Map<string, string>());
  accounts.forEach((item) => seen.current.set(item.id, item.name));
  const vanished = [...seen.current]
    .filter(([seenId]) => !accounts.some((item) => item.id === seenId))
    .map(([seenId, name]): Account => ({ id: seenId, name, age_limit: null }));
  const rows = [
    ...accounts.filter((item) => item.age_limit !== null),
    ...accounts.filter((item) => item.age_limit === null),
    ...vanished,
  ];
  const listed = rows.find((item) => item.id === identifier);
  if (/^[a-f0-9]{32}$/.test(identifier) && !listed) {
    rows.push({ id: identifier, name: identifier, age_limit: null });
  }
  return (
    <section className="panel age-limits-panel" aria-labelledby="age-limits-heading">
      <h2 id="age-limits-heading"><Icon name="shield" />Age limits</h2>
      <p>Set one limit for movies and TV per Home Assistant account. Restricted accounts only see titles with age guidance within their limit.</p>
      {loading && <Loading label="Loading Home Assistant accounts…" />}
      <Notice message={error} retry={reload} />
      {data && (
        <>
          {!data.roster_available && (
            <p className="hint">The account list is unavailable. You can paste an ID from Home Assistant Settings → People → Users into the Home Assistant user ID field.</p>
          )}
          {rows.length > 0 && (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr><th scope="col">Account</th><th scope="col">Maximum age</th><th scope="col"><span className="visually-hidden">Save</span></th></tr>
                </thead>
                <tbody>
                  {rows.map((account) => <LimitRow key={account.id} account={account} reload={reload} />)}
                </tbody>
              </table>
            </div>
          )}
          <fieldset>
            <legend>Add by user ID</legend>
            <label>
              Home Assistant user ID
              <input value={manualId} maxLength={32} autoComplete="off" spellCheck={false}
                onChange={(event) => setManualId(event.target.value)} />
            </label>
            {listed && <p className="hint">Already listed as {accountLabel(listed)}.</p>}
          </fieldset>
        </>
      )}
    </section>
  );
}
