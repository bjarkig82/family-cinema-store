import { useState } from "react";
import { Link, Navigate } from "react-router-dom";
import { errorText, send } from "../api/client";
import type { MediaRef } from "../types";
import { Notice } from "./ui";

const intents = {
  watch_now: "Download to watch once",
  watch_and_save: "Download and keep",
  save_for_later: "Save for later",
};

export default function QueueSource({ media, source }: { media: MediaRef; source: string }) {
  const [queued, setQueued] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function enqueue(intent: keyof typeof intents) {
    setBusy(true);
    setError("");
    try {
      await send("jobs", "POST", { ref: media, source_id: source, intent });
      setQueued(true);
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  }
  if (queued) return <Navigate to="/downloads" />;
  return (
    <>
      {source === "mock" && <p>This transfer contains a synthetic demo clip.</p>}
      <p className="hint">Choose a receiver in Downloads when the transfer finishes.</p>
      <div className="button-row">
        {(Object.keys(intents) as (keyof typeof intents)[]).map(intent => (
          <button key={intent} disabled={busy} onClick={() => void enqueue(intent)}>
            {intents[intent]}
          </button>
        ))}
      </div>
      <Notice message={error} />
      {error && <Link to="/downloads">Check Downloads</Link>}
    </>
  );
}
