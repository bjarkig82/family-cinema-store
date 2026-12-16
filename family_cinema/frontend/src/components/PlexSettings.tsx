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
