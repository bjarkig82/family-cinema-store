import { useState } from "react";
import { errorText, send } from "../api/client";
import type { useResource } from "../api/useResource";
import type { ProviderConnection } from "../types";
import { Loading, Notice } from "./ui";

const statusLabel = {
  disconnected: "Disconnected",
  connected: "Connected",
  reauthorization_required: "Reauthorization required",
};

function ConnectionCard({ connection, reload }: {
  connection: ProviderConnection;
  reload: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function update(action: "connect" | "disconnect") {
    setBusy(true);
    setError("");
    try {
      await send("settings/providers/" + encodeURIComponent(connection.id) + "/" + action, "POST");
    } catch (e) {
      setError(errorText(e));
    } finally {
      reload();
      setBusy(false);
    }
  }
  return (
    <section className="provider-card" aria-labelledby={"connection-" + connection.id}>
      <div className="provider-heading">
        <h3 id={"connection-" + connection.id}>{connection.name}</h3>
        <span role="status" className={"provider-status" + (connection.status === "connected" ? " configured" : "")}>
          {statusLabel[connection.status]}
        </span>
      </div>
      {connection.id === "mock" && (
        <p className="hint">Connect for 24 hours to try a synthetic clip. In Discover, open Big Buck Bunny (2008) and check availability. No account is required.</p>
      )}
      {connection.can_manage ? (
        <div className="button-row">
          {connection.status !== "connected" && (
            <button disabled={busy} onClick={() => void update("connect")}>
              {connection.status === "reauthorization_required" ? "Reauthorize" : "Connect"}
            </button>
          )}
          {connection.status !== "disconnected" && (
            <button disabled={busy} onClick={() => void update("disconnect")}>Disconnect</button>
          )}
        </div>
      ) : <p className="hint">A Home Assistant administrator can manage this connection.</p>}
      <Notice message={error} />
    </section>
  );
}

export default function ProviderConnections({ providers }: {
  providers: ReturnType<typeof useResource<ProviderConnection[]>>;
}) {
  return (
    <section className="panel provider-panel">
      <h2>Media providers</h2>
      {providers.loading && <Loading />}
      <Notice message={providers.error} retry={providers.reload} />
      <div className="provider-grid">
        {providers.data?.map(connection => (
          <ConnectionCard key={connection.id} connection={connection} reload={providers.reload} />
        ))}
      </div>
      <p className="credit">Flixtor account integration is unsupported.</p>
    </section>
  );
}
