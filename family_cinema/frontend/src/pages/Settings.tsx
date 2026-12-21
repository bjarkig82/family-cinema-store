import Credits from "../components/Credits";
import { useState } from "react";
import { apiFetch, errorText, send } from "../api/client";
import { useResource } from "../api/useResource";
import ProviderConnections from "../components/ProviderConnections";
import FlixtorSettings from "../components/FlixtorSettings";
import PlexSettings from "../components/PlexSettings";
import JellyfinSettings from "../components/JellyfinSettings";
import StreamingServiceSettings from "../components/StreamingServiceSettings";
import StateTransfer from "../components/StateTransfer";
import ImdbRatingsCache from "../components/ImdbRatingsCache";
import AgeLimitSettings from "../components/AgeLimitSettings";
import {
  type LibraryItem,
  type PublicSettings,
  type ProviderConnection,
  type Receiver,
  type Storage,
} from "../types";
import { Heading, Icon, Loading, Notice, bytes } from "../components/ui";
const providers = {
  tmdb: {
    name: "TMDB",
    description: "Movie and TV discovery, artwork, classifications and streaming availability.",
    keyUrl: "https://www.themoviedb.org/settings/api",
    keyLink: "Get a TMDB API credential",
  },
  omdb: {
    name: "OMDb",
    description: "IMDb, Rotten Tomatoes critic and Metacritic ratings. Ratings are cached for seven days for personal, non-commercial use.",
    keyUrl: "https://www.omdbapi.com/apikey.aspx",
    keyLink: "Get an OMDb API key",
  },
  common_sense_media: {
    name: "Common Sense Media",
    description: "Movie and TV age recommendations from editors, parents and kids. Requires a v3 partner API key to sync reviews.",
    keyUrl: "https://www.commonsensemedia.org/about-us/partner-with-us",
    keyLink: "Request partner access",
  },
};
type Provider = keyof typeof providers;

function CredentialCard({
  provider,
  settings,
  canTest,
  reload,
}: {
  provider: Provider;
  settings: PublicSettings;
  canTest: boolean;
  reload: () => void;
}) {
  const info = providers[provider];
  const configured = Boolean(settings.provider_keys[provider]);
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  async function checkStoredKey() {
    const result = await apiFetch<{
      status: string;
      message: string;
      sample_title?: string;
      imdb?: number | null;
      rotten_tomatoes?: number | null;
      metacritic?: number | null;
    }>(`api/settings/${provider}/test`, {method: "POST", headers: {"X-Family-Cinema-Check": "1"}});
    if (result.status !== "connected") {
      setError(result.message);
      return;
    }
    const scores = [
      result.imdb != null && `IMDb ${result.imdb}/10`,
      result.rotten_tomatoes != null && `RT critics ${result.rotten_tomatoes}%`,
      result.metacritic != null && `Metacritic ${result.metacritic}/100`,
    ].filter(Boolean);
    const sample = result.sample_title && scores.length
      ? ` Example: ${result.sample_title} — ${scores.join(", ")}.`
      : "";
    setMessage(result.message + sample);
  }
  async function testConnection() {
    setBusy(true);
    setMessage("");
    setError("");
    try {
      await checkStoredKey();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  async function save(remove = false) {
    if (!remove && !key.trim()) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await send("settings/provider-keys/" + provider, "PUT", {
        key: remove ? "" : key,
      });
      setKey("");
      setMessage(remove ? "Credential removed." : "Credential saved.");
      reload();
      if (canTest && provider === "omdb" && !remove) await checkStoredKey();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="provider-card" aria-labelledby={`provider-${provider}`}>
      <div className="provider-heading">
        <h3 id={`provider-${provider}`}>{info.name}</h3>
        <span className={`provider-status${configured ? " configured" : ""}`}>
          {configured ? "Configured" : "Not configured"}
        </span>
      </div>
      <p className="hint">{info.description}</p>
      <a href={info.keyUrl} target="_blank" rel="noreferrer">{info.keyLink}</a>
      {provider === "common_sense_media" && configured && (
        <>
          {settings.common_sense_media?.status === "pending" && (
            <p className="hint" role="status">Preparing Common Sense Media reviews…</p>
          )}
          {settings.common_sense_media?.last_synced_at && (
            <p className="hint">
              Last synced{" "}
              <time dateTime={settings.common_sense_media.last_synced_at}>
                {new Date(settings.common_sense_media.last_synced_at).toLocaleString()}
              </time>
            </p>
          )}
          <Notice message={settings.common_sense_media?.message ?? undefined} />
        </>
      )}
      <form onSubmit={(e) => { e.preventDefault(); void save(); }}>
        <fieldset disabled={busy}>
          <label>
            New provider key
            <input
              autoComplete="new-password"
              type="password"
              value={key}
              onChange={(e) => setKey(e.target.value)}
            />
          </label>
          <div className="button-row">
            <button className="primary" disabled={!key.trim()}>
              {configured ? "Replace key" : "Add key"}
            </button>
            {canTest && configured && (
              <button type="button" onClick={() => void testConnection()}>Test connection</button>
            )}
            {configured && (
              <button type="button" className="danger" onClick={() => void save(true)}>
                Remove stored key
              </button>
            )}
          </div>
        </fieldset>
      </form>
      <Notice message={error} />
      {message && <p role="status">{message}</p>}
    </section>
  );
}

function Credentials({ settings, canTest, reload }: { settings: PublicSettings; canTest: boolean; reload: () => void }) {
  return (
    <section className="panel provider-panel">
      <h2>Provider credentials</h2>
      <p className="hint">Manage your cinema services. Stored API keys are kept private and can be replaced or removed.</p>
      <div className="provider-grid">
        {(Object.keys(providers) as Provider[]).map((provider) => (
          <CredentialCard key={provider} provider={provider} settings={settings} canTest={canTest} reload={reload} />
        ))}
        <section className="provider-card" aria-labelledby="provider-screenwise">
          <div className="provider-heading">
            <h3 id="provider-screenwise">Screenwise</h3>
            <span className="provider-status configured">No key required</span>
          </div>
          <p className="hint">Recommended age ranges and WISE scores from the public API.</p>
        </section>
      </div>
    </section>
  );
}
type Editable = Omit<
  PublicSettings,
  "provider_keys" | "acquisition" | "media_root" | "common_sense_media"
>;
type Numeric =
  | "availability_cache_hours"
  | "availability_warming_interval_minutes"
  | "storage_warning_pct"
  | "storage_reserve_pct"
  | "storage_reserve_bytes"
  | "library_cap_bytes"
  | "completion_threshold"
  | "retention_days"
  | "retention_grace_seconds";
function Editor({
  settings,
  reload,
  canManageAgeLimits,
}: {
  settings: PublicSettings;
  reload: () => void;
  canManageAgeLimits: boolean;
}) {
  const storage = useResource<Storage>("storage");
  const providers = useResource<ProviderConnection[]>("settings/providers");
  const receivers = useResource<Receiver[]>("receivers");
  const [draft, setDraft] = useState<Partial<Editable>>({});
  const current = { ...settings, ...draft };
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [preview, setPreview] = useState<LibraryItem[]>();
  const [previewError, setPreviewError] = useState("");
  const [checking, setChecking] = useState(false);
  const change = <K extends keyof Editable>(k: K, v: Editable[K]) => {
    setDraft((old) => ({ ...old, [k]: v }));
    setMessage("");
  };
  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await send("settings", "PATCH", draft);
      setDraft({});
      setPreview(undefined);
      setMessage("Settings saved.");
      reload();
      storage.reload();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  async function inspect() {
    setChecking(true);
    setPreviewError("");
    try {
      setPreview(await apiFetch<LibraryItem[]>("api/retention/preview"));
    } catch (e) {
      setPreviewError(errorText(e));
    } finally {
      setChecking(false);
    }
  }
  function number(key: Numeric, label: string, min: number, max?: number) {
    return (
      <label>
        {label}
        <input
          type="number"
          min={min}
          max={max ?? Number.MAX_SAFE_INTEGER}
          step="1"
          required={key !== "library_cap_bytes"}
          placeholder={key === "library_cap_bytes" ? "Unlimited" : undefined}
          value={current[key] ?? ""}
          onChange={(e) =>
            change(
              key,
              e.target.value === "" && key === "library_cap_bytes"
                ? null
                : Number(e.target.value),
            )
          }
        />
      </label>
    );
  }
  const preferred = current.preferred_receiver;
  const preferredListed = receivers.data?.some(r => r.entity_id === preferred?.entity_id &&
    r.registry_id === preferred?.registry_id);
  const roots = Array.from(
    new Set([
      settings.storage_selection,
      ...(storage.data?.available_roots ?? []),
    ]),
  );
  return (
    <>
      <form onSubmit={save}>
        <fieldset disabled={busy}>
          <div className="settings-grid">
            <div className="panel">
              <h2>
                <Icon name="settings" />
                Appearance &amp; discovery
              </h2>
              <label>
                Appearance
                <select
                  aria-label="Appearance"
                  value={current.theme}
                  onChange={(e) =>
                    change("theme", e.target.value as Editable["theme"])
                  }
                >
                  <option value="auto">Home Assistant (system fallback)</option>
                  <option value="system">System</option>
                  <option value="dark">Dark</option>
                  <option value="light">Light</option>
                </select>
              </label>
              <div className="form-fields">
                <label>
                  Availability region
                  <input
                    value={current.region}
                    maxLength={2}
                    pattern="[A-Z]{2}"
                    required
                    onChange={(e) =>
                      change("region", e.target.value.toUpperCase())
                    }
                  />
                </label>
                {number(
                  "availability_cache_hours",
                  "Availability cache (hours)",
                  1,
                  720,
                )}
              </div>
              <label>
                <input
                  type="checkbox"
                  checked={current.availability_warming_enabled}
                  onChange={e => change("availability_warming_enabled", e.target.checked)}
                />
                Keep Plex and Flixtor availability up to date
              </label>
              {current.availability_warming_enabled && number(
                "availability_warming_interval_minutes",
                "Plex and Flixtor refresh interval (minutes)",
                5,
                1440,
              )}
              <label>
                Preferred receiver
                <select
                  value={preferred ? (preferredListed ? preferred.registry_id : "unavailable") : ""}
                  onChange={(e) => {
                    const receiver = receivers.data?.find(r => r.registry_id === e.target.value);
                    change("preferred_receiver", receiver ? {entity_id:receiver.entity_id, registry_id:receiver.registry_id} : null);
                  }}
                >
                  <option value="">Choose at playback</option>
                  {preferred && !preferredListed && <option disabled value="unavailable">{preferred.entity_id} · unavailable</option>}
                  {receivers.data?.map((r) => (
                    <option key={r.registry_id} value={r.registry_id}>
                      {r.name}
                    </option>
                  ))}
                </select>
              </label>
              <Notice message={receivers.error} retry={receivers.reload} />
            </div>
            <div className="panel">
              <h2>
                <Icon name="disk" />
                Library storage
              </h2>
              <label>
                Storage root
                <select
                  value={current.storage_selection}
                  onChange={(e) => change("storage_selection", e.target.value)}
                >
                  {roots.map((r) => (
                    <option key={r} value={r}>
                      {r}
                    </option>
                  ))}
                </select>
              </label>
              <small>Current root · {settings.media_root}</small>
              {current.storage_selection !== settings.storage_selection && (
                <p className="warning-text">
                    New imports use the selected root. To use files owned by this installation
                    on its previous root, select that root again. Transferred read-only
                    references stay available while their original media is mounted.
                </p>
              )}
              <Notice message={storage.error} retry={storage.reload} />
              <div className="form-fields">
                {number("storage_warning_pct", "Warn below (% free)", 0, 100)}
                {number("storage_reserve_pct", "Reserve (% free)", 0, 100)}
                {number("storage_reserve_bytes", "Minimum reserve (bytes)", 0)}
                {number("library_cap_bytes", "Library cap (bytes)", 0)}
              </div>
            </div>
            <div className="panel">
              <h2>
                <Icon name="shield" />
                Household retention
              </h2>
              <p className="hint">
                Keep indefinitely is the default. Saving a cleanup policy
                authorizes background removal of eligible files.
              </p>
              <label>
                Retention policy
                <select
                  value={current.retention_kind}
                  onChange={(e) =>
                    change(
                      "retention_kind",
                      e.target.value as Editable["retention_kind"],
                    )
                  }
                >
                  <option value="keep">Keep indefinitely</option>
                  <option value="watched">Remove after watched</option>
                  <option value="age">Remove by file age</option>
                  <option value="low_space">
                    Remove watched files when space is low
                  </option>
                </select>
              </label>
              <div className="form-fields">
                {current.retention_kind === "age" &&
                  number("retention_days", "File age (days)", 1, 3650)}
                {number(
                  "retention_grace_seconds",
                  "Grace period (seconds)",
                  0,
                  31536000,
                )}
                {number(
                  "completion_threshold",
                  "Watched threshold (%)",
                  50,
                  100,
                )}
              </div>
              <small>
                Protected files and active sessions are excluded. Watched
                temporary copies can expire after playback and the grace period.
              </small>
            </div>
          </div>
          <div className="button-row">
            <button
              type="submit"
              className="primary"
              disabled={!Object.keys(draft).length}
            >
              Save settings
            </button>
            {message && <span role="status">{message}</span>}
          </div>
          <Notice message={error} />
        </fieldset>
      </form>
      <div className="settings-grid secondary-settings">
        {canManageAgeLimits && <AgeLimitSettings />}
        <Credentials settings={settings} reload={reload}
          canTest={!providers.error && providers.data?.some(p => p.can_manage) === true} />
        <ProviderConnections providers={providers} />
        <FlixtorSettings />
        <PlexSettings />
        <JellyfinSettings />
        <StreamingServiceSettings />
        {!providers.error && providers.data?.some(p => p.can_manage === true) && (
          <>
            <ImdbRatingsCache />
            <StateTransfer onImported={() => {
              setDraft({});
              setPreview(undefined);
              setMessage("");
              setError("");
              reload();
              storage.reload();
            }} />
          </>
        )}
        <section className="panel">
          <h2>Retention preview</h2>
          <p>Inspect files currently eligible under the saved policy.</p>
          <button onClick={inspect} disabled={checking}>
            Preview eligible files
          </button>
          {checking && <Loading />}
          <Notice message={previewError} />
          {preview &&
            (preview.length ? (
              <ul>
                {preview.map((i) => (
                  <li key={i.id}>
                    {i.name} · {bytes(i.size)}
                  </li>
                ))}
              </ul>
            ) : (
              <p>No eligible files.</p>
            ))}
          {storage.data?.unavailable && (
            <p className="warning-text">Selected storage unavailable.</p>
          )}
        </section>
      </div>
    </>
  );
}
export default function Settings({
  settings,
  loading,
  reload,
  canManageAgeLimits,
}: {
  settings?: PublicSettings;
  loading: boolean;
  reload: () => void;
  canManageAgeLimits: boolean;
}) {
  return (
    <section>
      <Heading
        title="Settings"
        icon="settings"
        sub="Manage your household’s cinema preferences"
      />
      {settings ? (
        <Editor settings={settings} reload={reload} canManageAgeLimits={canManageAgeLimits} />
      ) : loading && (
        <Loading label="Loading settings…" />
      )}
      <div className="secondary-settings">
      </div>
      <Credits usesTmdb={Boolean(settings?.provider_keys.tmdb)} />
    </section>
  );
}
