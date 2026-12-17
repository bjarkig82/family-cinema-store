import { useState, type ReactNode } from "react";
import { useResource } from "../api/useResource";
import { errorText, send } from "../api/client";
import { type MediaRef, type Progress } from "../types";
import { Notice, time } from "./ui";
export default function ProgressStatus({
  media,
  onChange,
  children,
}: {
  media: MediaRef;
  onChange?: () => void;
  children?: (resume: boolean) => ReactNode;
}) {
  const progress = useResource<Progress>(
    "progress?" + new URLSearchParams({ ref: JSON.stringify(media) }),
    15000,
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function mark(watched: boolean) {
    setBusy(true);
    setError("");
    try {
      await send("progress", "PUT", { ref: media, watched });
      progress.reload();
      onChange?.();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  const p = progress.data;
  return (
    <div className="progress-status">
      <span>
        {progress.loading
          ? "Loading progress…"
          : p?.status === "partial"
            ? "Partially watched"
            : "Watch status · " + (p?.status ?? "unknown")}
        {p?.position != null && " · " + time(p.position)}
      </span>
      <div className="button-row">
        <button
          className="quiet"
          disabled={busy || !p}
          onClick={() => mark(p?.status !== "watched")}
        >
          {p?.status === "watched" ? "Mark unwatched" : "Mark watched"}
        </button>
        {p?.status !== "watched" && p?.status !== "unwatched" && (
          <button
            className="quiet"
            disabled={busy || !p}
            onClick={() => mark(false)}
          >
            Mark unwatched
          </button>
        )}
        {children?.(p?.status === "partial" && p.position != null && (p.source == null || p.source === "local"))}
      </div>
      <Notice
        message={error || progress.error}
        retry={progress.error ? progress.reload : undefined}
      />
    </div>
  );
}
