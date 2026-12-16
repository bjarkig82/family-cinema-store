import { useRef, useState } from "react";
import { errorText } from "../api/client";
import { checkTransferFile, downloadState, transferState, type TransferSummary } from "../api/stateTransfer";
import { Notice } from "./ui";

export default function StateTransfer({ onImported }: { onImported: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File>();
  const [review, setReview] = useState<{ file: File; bytes: Blob; summary: TransferSummary }>();
  const preview = review?.file === file ? review?.summary : undefined;
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  function choose(next?: File) {
    setReview(undefined);
    setFile(undefined);
    setMessage("");
    setError("");
    if (!next) return;
    try {
      checkTransferFile(next);
      setFile(next);
    } catch (e) {
      setError(errorText(e));
    }
  }

  async function perform(action: "export" | "preview" | "import") {
    if (busy || (action !== "export" && !file) ||
        (action === "import" && (!preview || preview.reauthorization.length))) return;
    setBusy(true);
    setError("");
    setMessage("");
    setReview(undefined);
    try {
      if (action === "export") {
        await downloadState();
        setMessage("Transfer file ready to download.");
      } else if (action === "preview" && file) {
        // Hold exactly the bytes the administrator reviews, even if the disk file changes.
        const bytes = new Blob([await file.arrayBuffer()], { type: "application/json" });
        const summary = await transferState("preview", bytes);
        setReview({ file, bytes, summary });
      } else if (action === "import" && review) {
        await transferState("import", review.bytes);
        setMessage("State imported.");
        setFile(undefined);
        if (input.current) input.current.value = "";
        onImported();
      }
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel" aria-labelledby="state-transfer-heading">
      <h2 id="state-transfer-heading">App state transfer</h2>
      <p>Export shared settings, archived Household activity and library references for a fresh Family Cinema installation. Keep the file private. Use an encrypted Home Assistant backup for personal profiles.</p>
      <button type="button" disabled={busy} onClick={() => void perform("export")}>Export state file</button>
      <label>
        Transfer file
        <input type="file" ref={input} disabled={busy} accept=".json,application/json"
          onChange={e => choose(e.target.files?.[0])} />
      </label>
      <div className="button-row">
        <button type="button" disabled={!file || busy} onClick={() => void perform("preview")}>Preview import</button>
      </div>
      {preview && (
        <div aria-live="polite">
          <h3>Import preview</h3>
          <ul>
            <li>Watchlist: {preview.counts.watchlist}</li>
            <li>Progress: {preview.counts.progress}</li>
            <li>Library: {preview.counts.library}</li>
          </ul>
          {preview.reauthorization.length ? (
            <p>Import blocked. Configure {preview.reauthorization.join(", ")} on this destination, then preview the same file again.</p>
          ) : (
            <button type="button" disabled={busy} onClick={() => void perform("import")}>Confirm import</button>
          )}
        </div>
      )}
      {message && <p role="status">{message}</p>}
      <Notice message={error} />
    </section>
  );
}
