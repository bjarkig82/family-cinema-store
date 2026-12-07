import { useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import type { ImportOperation } from "../api/useImportOperation";
import { type Kind, type MediaRef, titleOf } from "../types";
import { Icon, Notice } from "./ui";

function initialRef(param: string | null): MediaRef | undefined {
  try {
    const r = JSON.parse(param ?? "null");
    if (r && r.kind === "movie" && Number.isInteger(r.tmdb_id) && r.tmdb_id > 0)
      return r;
    if (
      r?.series?.kind === "tv" &&
      Number.isInteger(r.series.tmdb_id) &&
      r.series.tmdb_id > 0 &&
      Number.isInteger(r.season) &&
      r.season >= 0 &&
      Number.isInteger(r.episode) &&
      r.episode > 0
    )
      return r;
  } catch {
    /* Open an empty form for an invalid deep link. */
  }
}
export default function ImportFile({
  operation,
}: {
  operation: ImportOperation;
}) {
  const [params] = useSearchParams();
  const first = initialRef(params.get("ref"));
  const [kind, setKind] = useState<Kind>(first ? titleOf(first).kind : "movie");
  const [id, setId] = useState(first ? String(titleOf(first).tmdb_id) : "");
  const [season, setSeason] = useState(
    first && "season" in first ? String(first.season) : "",
  );
  const [episode, setEpisode] = useState(
    first && "episode" in first ? String(first.episode) : "",
  );
  const [file, setFile] = useState<File>();
  const [different, setDifferent] = useState(false);
  const [choice, setChoice] = useState<{id:string, attempt:string}>();
  const retryId = choice?.id;
  const [recovery, setRecovery] = useState("");
  const pending = operation.entries.length > 0;
  const retry = operation.entries.find(entry => entry.id === retryId && entry.attempt === choice?.attempt && entry.retryable);
  const blocked = operation.busy || (retryId ? !retry : pending && !different);
  const input = useRef<HTMLInputElement>(null);
  async function upload(e: React.FormEvent) {
    e.preventDefault();
    if (!file || blocked) return;
    const title = { kind, tmdb_id: Number(id) };
    const media: MediaRef =
      kind === "movie"
        ? title
        : { series: title, season: Number(season), episode: Number(episode) };
    if (await operation.upload(file, media, different, retry)) {
      setDifferent(false);
      setChoice(undefined);
      setFile(undefined);
      if (input.current) input.current.value = "";
    }
  }
  return (
    <section className="panel">
      <h2>
        <Icon name="library" />
        Import a local file
      </h2>
      <p className="hint">
        Choose media your household owns or has permission to store. Link it to
        the exact movie or episode.
      </p>
      <Notice message={operation.warning} />
      {pending && (
        <div className="pending-imports">
          <h3>Pending imports</h3>
          {operation.entries.map((entry) => (
            <article key={entry.id}>
              <strong>{entry.name ?? "Original import"}</strong>
              {!entry.name && (
                <p>
                  This record has no file details. Choose a different file only
                  if you know it belongs to a separate import.
                </p>
              )}
              <small>
                Original import ID · <code>{entry.id}</code>
              </small>
              <p>
                {entry.error
                  ? "Current publication status unknown. The original ID is still being checked."
                  : entry.competing ? "Simultaneous submissions are pending. Checking the original ID."
                  : entry.correctable ? "The server rejected these details before admission. Correct them using the original import ID."
                  : entry.retryable ? "The original file was not published. You can retry this import ID."
                  : entry.status === "not_published"
                    ? "Publication did not complete. Waiting for cleanup."
                    : entry.status
                      ? "Publication " +
                        entry.status +
                        ". Checking the original import."
                      : "Checking the original import…"}
              </p>
              {entry.retryable && <button type="button" disabled={operation.busy} onClick={() => {
                setDifferent(false);
                setChoice({id:entry.id, attempt:entry.attempt});
                setFile(undefined);
                if (input.current) input.current.value = "";
              }}>{entry.correctable ? "Correct rejected import" : "Retry this import ID"}</button>}
              <Notice
                message={entry.error}
                retry={
                  entry.error ? () => operation.check(entry.id) : undefined
                }
              />
              {!entry.error && (
                <button type="button" onClick={() => operation.check(entry.id)}>
                  Check status
                </button>
              )}
            </article>
          ))}
          {!different && (
            <button
              type="button"
              disabled={operation.busy}
              onClick={() => {
                setChoice(undefined);
                setDifferent(true);
                setFile(undefined);
                if (input.current) input.current.value = "";
              }}
            >
              Import a different file
            </button>
          )}
          {different && (
            <p>
              Choose a different file. Pending files are checked separately.
            </p>
          )}
        </div>
      )}
      {retryId && !retry && !operation.busy && <button type="button" onClick={() => {
        setChoice(undefined);
        setFile(undefined);
        if (input.current) input.current.value = "";
      }}>Clear previous retry selection</button>}
      <form onSubmit={upload}>
        <fieldset disabled={blocked}>
          <div className="form-fields">
            <label>
              Media type
              <select
                value={kind}
                onChange={(e) => setKind(e.target.value as Kind)}
              >
                <option value="movie">Movie</option>
                <option value="tv">TV episode</option>
              </select>
            </label>
            <label>
              TMDB {kind === "movie" ? "movie" : "series"} ID
              <input
                required
                type="number"
                min="1"
                max="2147483647"
                value={id}
                onChange={(e) => setId(e.target.value)}
              />
            </label>
            {kind === "tv" && (
              <>
                <label>
                  Season number
                  <input
                    required
                    type="number"
                    min="0"
                    max="2147483647"
                    value={season}
                    onChange={(e) => setSeason(e.target.value)}
                  />
                </label>
                <label>
                  Episode number
                  <input
                    required
                    type="number"
                    min="1"
                    max="2147483647"
                    value={episode}
                    onChange={(e) => setEpisode(e.target.value)}
                  />
                </label>
              </>
            )}
          </div>
          <label className="file-input">
            Video file
            <input
              type="file"
              required
              ref={input}
              onChange={(e) => setFile(e.target.files?.[0])}
            />
          </label>
          <button className="primary" disabled={!file}>
            <Icon name="downloads" />
            {retry?.correctable ? "Submit corrected import" : retry ? "Retry original file" : "Import file"}
          </button>
        </fieldset>
      </form>
      {operation.message && <p role="status">{operation.message}</p>}
      <Notice message={operation.error} />
      <details className="recover-import">
        <summary>Recover an import</summary>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            operation.recover(recovery.trim());
          }}
        >
          <label>
            Original import ID
            <input
              required
              pattern="[0-9a-f]{32}"
              maxLength={32}
              value={recovery}
              onChange={(e) => setRecovery(e.target.value)}
            />
          </label>
          <button type="submit">Check original import</button>
        </form>
      </details>
      <Link to="/library">View local library</Link>
    </section>
  );
}
