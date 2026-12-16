import { useState } from "react";
import type { ImportOperation } from "../api/useImportOperation";
import { useResource } from "../api/useResource";
import { errorText, send } from "../api/client";
import { type Job, type ReceiverSelection, refLabel } from "../types";
import {
  Heading,
  Loading,
  Notice,
  Empty,
  Icon,
  bytes,
  human,
} from "../components/ui";
import {
  useCast,
  ReceiverPicker,
  PlaybackStatus,
  type Cast,
} from "../components/ReceiverPicker";
import ImportFile from "../components/ImportFile";

function Transfer({
  job,
  cast,
  reload,
  isAdmin,
}: {
  job: Job;
  cast: Cast;
  reload: () => void;
  isAdmin: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function update(action: string) {
    setBusy(true);
    setError("");
    try {
      await send("jobs/" + job.id + "/" + action, "POST");
      reload();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <article className="transfer">
      <div className="split">
        <h3>{refLabel(job.ref)}</h3>
        <span className="state">{human(job.status)}</span>
      </div>
      <small>
        {job.source_id === "mock" ? "Demo provider · synthetic clip" : job.source_id} · {human(job.intent)}
      </small>
      <progress
        aria-label="Transfer progress"
        max={job.expected_bytes ?? undefined}
        value={job.expected_bytes == null ? undefined : job.received_bytes}
      />
      <p>
        {bytes(job.received_bytes)} received ·{" "}
        {job.expected_bytes == null
          ? "Total unknown"
          : bytes(job.expected_bytes) + " total"}
      </p>
      {job.error && <p>{job.error}</p>}
      <div className="button-row">
        {isAdmin && ["queued", "running"].includes(job.status) && (
          <button disabled={busy} onClick={() => update("cancel")}>
            Cancel transfer
          </button>
        )}
        {isAdmin && ["failed", "cancelled"].includes(job.status) && (
          <button disabled={busy} onClick={() => update("retry")}>
            Retry transfer
          </button>
        )}
        {job.status === "completed" && !job.cast_candidate && <small>{job.cast_reason}</small>}
        {job.status === "completed" && (
          <button
            disabled={!job.cast_candidate || !cast.canStart}
            onClick={() => cast.start(job.id, false, true)}
          >
            <Icon name="cast" />
            Cast complete file
          </button>
        )}
      </div>
      <Notice message={error} />
    </article>
  );
}
export default function Downloads({
  preferred,
  operation,
  isAdmin,
}: {
  preferred?: ReceiverSelection | null;
  operation: ImportOperation;
  isAdmin: boolean;
}) {
  const jobs = useResource<Job[]>("jobs", 4000);
  const cast = useCast(preferred);
  return (
    <section>
      <Heading
        title="Downloads"
        icon="downloads"
        sub="Authorized imports and household transfers"
      />
      <div className="columns">
        <div className="stack">
          <section className="panel">
            <h2>Transfer queue</h2>
            <Notice message={jobs.error} retry={jobs.reload} />
            {jobs.loading && <Loading />}
            {jobs.data?.length === 0 && (
              <Empty icon="downloads" title="No transfers queued">
                Check a title’s viewing options to queue an authorized transfer
                {isAdmin ? ", or import a local file." : "."}
              </Empty>
            )}
            {jobs.data?.map((j) => (
              <Transfer key={j.id} job={j} cast={cast} reload={jobs.reload} isAdmin={isAdmin} />
            ))}
          </section>
          {!!jobs.data?.length && (
            <section className="panel">
              <h2>
                <Icon name="cast" />
                Cast a completed transfer
              </h2>
              <p>
                Playback is available after the entire file is published and
                verified. Select Cast when the transfer is complete.
              </p>
              <ReceiverPicker cast={cast} />
              <PlaybackStatus cast={cast} />
            </section>
          )}
        </div>
        {isAdmin && <ImportFile operation={operation} />}
      </div>
    </section>
  );
}
