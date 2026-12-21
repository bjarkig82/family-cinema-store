import { useState } from "react";
import { apiFetch, errorText } from "../api/client";
import { useResource } from "../api/useResource";
import { Loading, Notice } from "./ui";

type PlexConnection = {
  status: "disconnected" | "connected" | "reauthorization_required";
  can_manage: boolean;
  authorization_url: string | null;
};

const path = "settings/plex";
const castPath = path + "/cast";

type CastSettings = {
  configured: boolean;
  relay_problem?: "relay_port_disabled" | "relay_unavailable" | null;
  enabled: boolean;
  assigned: boolean;
  authorization_url: string | null;
};

function CastSetup() {
  const resource = useResource<CastSettings>(castPath);
  const [updated, setUpdated] = useState<CastSettings>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const settings = updated ?? resource.data;

  async function change(method: "POST" | "PUT" | "DELETE") {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const next = await apiFetch<CastSettings>("api/" + castPath, {
        method, headers: { "X-Family-Cinema-Plex": "1" },
      });
      setUpdated(next);
      if (method === "PUT" && !next.enabled) {
        setMessage(next.authorization_url ? "Complete sign-in on Plex, then check again."
          : "Plex sign-in expired. Enable casting again.");
      }
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      setBusy(false);
    }
  }

  const url = settings?.authorization_url;
  return (
    <div>
      {settings?.configured === false && <div className="hint">
        {settings.relay_problem === "relay_port_disabled" ? <>
          <p>Turn on the Cast media relay to enable casting here:</p>
          <ol>
            <li>In Home Assistant, open the Family Cinema app's <strong>Configuration</strong>.</li>
            <li>Under Network, give the <strong>Cast media relay</strong> a host port, such as 8100.</li>
            <li>Restart Family Cinema and come back here.</li>
          </ol>
        </> : <>
          <p>Family Cinema couldn't find this machine's local network address for the Cast media relay. To set it yourself:</p>
          <ol>
            <li>In Home Assistant, open the Family Cinema app's <strong>Configuration</strong>.</li>
            <li>Set <code>plex_cast_url</code> to this machine's local address and the <strong>Cast media relay</strong> host port, such as http://192.168.1.20:8100.</li>
            <li>Restart Family Cinema and come back here.</li>
          </ol>
        </>}
      </div>}
      {settings?.configured && (
        <>
          {settings.enabled ? <>
            <p role="status">Plex casting is enabled for this profile.</p>
            <button type="button" disabled={busy} onClick={() => void change("DELETE")}>Disable Plex casting</button>
          </> : url?.startsWith("https://app.plex.tv/auth#?") ? <div className="button-row">
            <a href={url} target="_blank" rel="noopener noreferrer">Authorize Plex casting</a>
            <button type="button" disabled={busy} onClick={() => void change("PUT")}>Check Cast authorization</button>
            <button type="button" disabled={busy} onClick={() => void change("DELETE")}>Cancel Cast setup</button>
          </div> : settings.assigned ? <p>Plex casting is assigned to another profile.</p> : (
            <button type="button" disabled={busy} onClick={() => void change("POST")}>
              Enable Plex casting for this profile
            </button>
          )}
        </>
      )}
      {message && <p role="status">{message}</p>}
      <Notice message={resource.error} retry={resource.reload} />
      <Notice message={error} />
    </div>
  );
}

function AccountControls({ initial }: { initial: PlexConnection }) {
  const [connection, setConnection] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const authorization = connection.authorization_url?.startsWith("https://app.plex.tv/auth#?")
    ? connection.authorization_url
    : null;

  async function change(method: "POST" | "PUT" | "DELETE") {
    setBusy(true);
    setMessage("");
    setError("");
    try {
      const next = await apiFetch<PlexConnection>("api/" + path, {
        method, headers: { "X-Family-Cinema-Plex": "1" },
      });
      setConnection(next);
      if (method === "PUT" && next.status !== "connected") {
        setMessage(next.authorization_url
          ? "Complete sign-in on Plex, then check the connection again."
          : "Plex sign-in expired. Connect again.");
      }
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <p role="status">
        {connection.status === "connected" ? "Connected"
          : connection.status === "reauthorization_required" ? "Reconnect to Plex"
          : "Disconnected"}
      </p>
      <p className="hint">
        Family Cinema checks the linked account’s movie and TV libraries for everyone in the household.
        Viewers sign in to Plex on the device they use to watch.
      </p>
      {authorization ? (
        <div className="button-row">
          <a href={authorization} target="_blank" rel="noopener noreferrer">Continue to Plex sign-in</a>
          <button type="button" disabled={busy} onClick={() => void change("PUT")}>Check Plex connection</button>
          <button type="button" disabled={busy} onClick={() => void change("DELETE")}>Cancel Plex sign-in</button>
        </div>
      ) : connection.status === "connected" ? (
        <button type="button" disabled={busy} onClick={() => void change("DELETE")}>Disconnect Plex</button>
      ) : (
        <button type="button" disabled={busy} onClick={() => void change("POST")}>Connect Plex</button>
      )}
      {message && <p role="status">{message}</p>}
      <Notice message={error} />
      {connection.status === "connected" && <CastSetup />}
    </>
  );
}

export default function PlexSettings() {
  const { data, error, loading, reload } = useResource<PlexConnection>(path);
  if (data?.can_manage === false) return null;
  return (
    <section className="panel" aria-labelledby="plex-account-heading">
      <h2 id="plex-account-heading">Plex account</h2>
      {loading && <Loading />}
      <Notice message={error} retry={reload} />
      {data?.can_manage && <AccountControls initial={data} />}
    </section>
  );
}
