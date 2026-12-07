import { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch, errorText, RejectedImportDescriptor } from "./client";
import { useResource } from "./useResource";
import type { LibraryItem, MediaRef } from "../types";

type Pending = {
  id: string;
  status: "uploading" | "finalizing" | "uncertain" | "not_published" | "not_received" | "removed";
  cleanup_pending?: boolean;
  same_id_retry?: boolean;
};
type Reply = LibraryItem | Pending;
interface Entry {
  id: string;
  // A retry has its own record, so a late response can only write its own receipt.
  attempt: string;
  shared?: boolean;
  missing?: boolean;
  competing?: boolean;
  name?: string;
  size?: number;
  sample?: string;
  ref?: string;
  manual?: boolean;
  retryable?: boolean;
  rejected?: boolean;
  correctable?: boolean;
  status?: string;
  error?: string;
  revision: number;
}
const prefix = "family-cinema.import.v1.";
const isId = (id: string) => /^[a-f0-9]{32}$/.test(id);
const storageWarning =
  "Browser storage cannot reliably share import attempts across tabs. Use this tab and copy each original import ID for recovery after reopening.";
function readStored(): { entries: Entry[]; warning: string } {
  const entries: Entry[] = [];
  try {
    const store = window.localStorage;
    for (let n = 0; n < store.length; n++) {
      const key = store.key(n);
      if (!key?.startsWith(prefix)) continue;
      const parts = key.slice(prefix.length).split(".");
      const [id, attempt = ""] = parts;
      if (!isId(id) || parts.length > 2 || (parts.length === 2 && !/^[0-9a-f]{8}-[0-9a-f]{32}$/.test(attempt))) continue;
      const entry: Entry = { id, attempt, revision: 0, shared: true };
      entries.push(entry);
      // Older versions stored only the word "pending". Preserve their original IDs.
      const value = store.getItem(key);
      try {
        const file = JSON.parse(value ?? "null");
        if (!attempt && file?.attempt === "00000000-" + id) entry.attempt = file.attempt;
        entry.manual = file?.manual === true;
        entry.rejected = file?.rejected === true;
        if (typeof file?.ref === "string") entry.ref = file.ref;
        if (
          typeof file?.name === "string" &&
          Number.isSafeInteger(file.size) &&
          file.size >= 0
        ) {
          entry.name = file.name;
          entry.size = file.size;
          if (
            typeof file.sample === "string" &&
            /^(?:0|[1-9a-f][0-9a-f]{0,7})$/.test(file.sample)
          )
            entry.sample = file.sample;
        }
      } catch {
        /* An unreadable descriptor still has a usable operation ID. */
      }
    }
    return { entries: mergeEntries([], entries), warning: "" };
  } catch {
    return { entries: mergeEntries([], entries), warning: storageWarning };
  }
}
function mergeEntries(current: Entry[], incoming: Entry[]) {
  let merged = current;
  for (const entry of incoming) {
    const previous = merged.find(e => e.id === entry.id);
    if (!previous) {
      merged = [...merged, entry];
      continue;
    }
    let next = previous;
    if (previous.attempt !== entry.attempt) {
      // Relative generation is fixed-width. Nonces separate simultaneous submissions.
      next = entry.attempt > previous.attempt ? entry : previous;
      if (entry.attempt.slice(0,8) === previous.attempt.slice(0,8) && !next.competing)
        next = {...next, competing:true, retryable:false, correctable:false};
    } else if ((entry.rejected && !previous.rejected) || (entry.competing && !previous.competing)) {
      next = {...previous, rejected:entry.rejected || previous.rejected,
        competing:entry.competing || previous.competing,
        retryable: !entry.competing && !previous.competing && previous.retryable,
        correctable:false, revision:previous.revision+1};
    }
    if (next !== previous) merged = merged.map(e => e === previous ? next : e);
  }
  return merged;
}

function randomId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
}

function nextAttempt(previous: string) {
  const generation = parseInt(previous.slice(0,8) || "0", 16) + 1;
  if (generation > 0xffffffff) throw new Error("Import attempt limit reached.");
  return generation.toString(16).padStart(8,"0") + "-" + randomId();
}
// Ignore filename changes when identifying a possible retry. Read a bounded sample,
// even for multi-GB video. A collision conservatively holds the second submission.
// This local duplicate guard is independent from backend publication/identity proof.
async function fileSample(file: File): Promise<string> {
  const chunk = 4096;
  const sample =
    file.size <= 3 * chunk
      ? file
      : new Blob([
          file.slice(0, chunk),
          file.slice(
            Math.floor(file.size / 2),
            Math.floor(file.size / 2) + chunk,
          ),
          file.slice(-chunk),
        ]);
  const data = await new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as ArrayBuffer);
    reader.onerror = () => reject(new Error("Cannot read the selected file."));
    reader.readAsArrayBuffer(sample);
  });
  let hash = 2166136261;
  for (const byte of new Uint8Array(data))
    hash = Math.imul(hash ^ byte, 16777619);
  return (hash >>> 0).toString(16);
}

// One independently cancellable GET loop per original operation, mounted at shell scope.
export function ImportMonitor({
  id,
  attempt,
  onObservation,
  manual,
  rejected,
}: {
  manual?: boolean;
  rejected?: boolean;
  id: string;
  attempt: string;
  onObservation: (id: string, attempt: string, data?: Reply, error?: string, manual?: boolean, rejected?: boolean) => void;
}) {
  const status = useResource<Reply>("library/" + id + (manual ? "?manual=true" : ""), 3000);
  useEffect(() => {
    if (status.error || status.data)
      onObservation(id, attempt, status.data, status.error, manual, rejected);
  }, [id, attempt, status.data, status.error, onObservation, manual, rejected]);
  return null;
}

export function useImportOperation() {
  const [restored] = useState(readStored);
  const [entries, renderEntries] = useState<Entry[]>(restored.entries);
  const live = useRef(entries);
  const setEntries = useCallback((update: (current: Entry[]) => Entry[]) => {
    const next = update(live.current);
    if (next !== live.current) {
      live.current = next;
      renderEntries(next);
    }
  }, []);
  const [warning, setWarning] = useState(restored.warning);
  const [busy, setBusy] = useState(false);
  const [transferring, setTransferring] = useState<string>();
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [publishedVersion, setPublishedVersion] = useState(0);
  const completed = useRef(new Set<string>());
  const inFlight = useRef(false);
  const remember = useCallback((entry: Entry, requireShared = false) => {
    let shared = false;
    try {
      const store = window.localStorage;
      const baseKey = prefix + entry.id;
      store.setItem(
        entry.attempt && !entry.attempt.startsWith("00000000-") ? baseKey + "." + entry.attempt : baseKey,
        JSON.stringify({
          attempt: entry.attempt,
          name: entry.name,
          size: entry.size,
          sample: entry.sample,
          manual: entry.manual,
          ref: entry.ref,
          rejected: entry.rejected,
        }),
      );
      shared = true;
      // Publish the replacement first, then retire lower generations. Keep any
      // simultaneous attempts visible until the original operation resolves.
      if (entry.attempt && !entry.attempt.startsWith("00000000-") && !entry.rejected) {
        const generation = entry.attempt.slice(0,8);
        for (let i = store.length-1; i >= 0; i--) {
          const key = store.key(i);
          if (key === baseKey || (key?.startsWith(baseKey + ".") &&
              key.slice(baseKey.length+1, baseKey.length+9) < generation)) store.removeItem(key);
        }
      }
    } catch {
      setWarning(storageWarning);
      if (requireShared) throw new Error("Could not save this shared retry. Keep the original ID and check browser storage.");
    }
    setEntries(old => mergeEntries(old, [{...entry, shared}]));
  }, [setEntries]);
  const sync = useCallback(() => {
    const stored = readStored();
    if (stored.warning) setWarning(stored.warning);
    const found = stored.entries.filter((e) => !completed.current.has(e.id));
    setEntries(old => {
      const merged = mergeEntries(old, found);
      // Another tab can remove the shared entry after it observes publication.
      // Losing the receipt never authorizes changing a descriptor.
      return merged.map(entry => {
        const missing = !!entry.shared && (!!stored.warning ||
          !found.some(e => e.id === entry.id && e.attempt === entry.attempt));
        return missing === !!entry.missing ? entry :
          {...entry, missing, correctable:false, retryable:false};
      });
    });
    return live.current;
  }, [setEntries]);
  useEffect(() => {
    const update = () => {
      sync();
    };
    window.addEventListener("storage", update);
    return () => window.removeEventListener("storage", update);
  }, [sync]);
  const onObservation = useCallback(
    (id: string, attempt: string, data?: Reply, problem?: string, manual = false, rejected = false) => {
      if (completed.current.has(id)) return;
      const current = sync().find(e => e.id === id);
      if (!current || current.attempt !== attempt) return;
      if (!problem && data?.id !== id)
        problem = "The status response did not identify this import.";
      if (
        !problem &&
        data &&
        (!("status" in data) ||
          data.status === "removed" ||
          (data.status === "not_published" && !data.cleanup_pending &&
            (!manual || data.same_id_retry === false)))
      ) {
        completed.current.add(id);
        setEntries((old) => old.filter((e) => e.id !== id));
        try {
          const store = window.localStorage;
          for (let i = store.length - 1; i >= 0; i--) {
            const key = store.key(i);
            if (key === prefix + id || key?.startsWith(prefix + id + ".")) store.removeItem(key);
          }
        } catch {
          setWarning(storageWarning);
        }
        if ("status" in data)
          setMessage(
            data.status === "removed" ? "The original import was removed from the library." :
            "The original file was not published. You can explicitly import it again.",
          );
        else {
          setPublishedVersion((n) => n + 1);
          setMessage("Imported " + data.name + ".");
        }
        return;
      }
      const pending = !problem && data && "status" in data ? data : undefined;
      const retryable = !current.competing && (pending?.status === "not_received" ||
        (pending?.status === "not_published" && !pending.cleanup_pending));
      setEntries((old) =>
        old.map((e) =>
          e.id === id
            ? { ...e, status: pending?.status ?? e.status, error: problem, retryable,
                correctable: rejected && e.rejected === true && !e.missing && !e.competing && pending?.status === "not_received" }
            : e,
        ),
      );
    },
    [sync, setEntries],
  );
  const check = (id: string) =>
    setEntries((old) =>
      old.map((e) => (e.id === id ? { ...e, revision: e.revision + 1 } : e)),
    );
  function recover(id: string) {
    if (!isId(id)) {
      setError("Enter the 32-character original import ID.");
      return;
    }
    setError("");
    if (sync().some((e) => e.id === id)) {
      check(id);
      return;
    }
    completed.current.delete(id);
    remember({ id, attempt:"", manual: true, revision: 0 });
  }
  async function upload(file: File, media: MediaRef, distinct = false, selected?: Pick<Entry, "id" | "attempt">) {
    const retryId = selected?.id;
    const pending = sync();
    if (inFlight.current) return false;
    if (retryId && pending.some(e => e.id === retryId && e.competing)) {
      setError("This import has competing attempts. Check its status.");
      return false;
    }
    if (pending.length && !distinct && !retryId) {
      setError("Choose Import a different file to submit an unrelated file.");
      return false;
    }
    inFlight.current = true;
    setBusy(true);
    setError("");
    setMessage("Uploading the selected file…");
    let submission: Entry | undefined;
    try {
      const sample = await fileSample(file);
      const ref = JSON.stringify(media);
      const latest = sync();
      const retry = retryId ? latest.find(e => e.id === retryId) : undefined;
      if (retry?.competing) throw new Error("This import has competing attempts. Check its status.");
      if (selected && retry?.attempt !== selected.attempt)
        throw new Error("This import attempt changed. Check its current status before retrying.");
      if (retryId && (!retry?.retryable || (!retry.correctable && (
          (retry.name && retry.name !== file.name) || (retry.size !== undefined && retry.size !== file.size) ||
          (retry.sample && retry.sample !== sample) || (retry.ref && retry.ref !== ref))))) {
        throw new Error("Select the original file and exact movie or episode for this retry.");
      }
      for (const entry of latest) {
        if (entry.id === retryId) continue;
        if (entry.size !== file.size) continue;
        if (entry.sample === sample) {
          throw new Error(
            "This file already has a pending import. Check its original import ID.",
          );
        }
        if (!entry.sample && entry.name === file.name) {
          throw new Error(
            "A pending import has the same name and size but no usable content sample. Check its original import ID before trying again.",
          );
        }
      }
      const id = retryId ?? randomId();
      const attempt = retry ? nextAttempt(retry.attempt) : "00000000-" + id;
      const entry = {id, attempt, manual:true, name:file.name, size:file.size, sample, ref, revision:0};
      setTransferring(id);
      remember(entry, retry?.shared);
      const owner = sync().find(e => e.id === id);
      if (!owner || owner.attempt !== attempt || owner.competing || (retry?.shared && owner.missing))
        throw new Error("This import attempt changed. Check its current status before retrying.");
      const query = new URLSearchParams({operation_id:id, name:file.name, expected_size:String(file.size), ref});
      if (retryId) query.set("retry","true");
      submission = entry;
      const result = await apiFetch<Reply>("api/library/import?" + query, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: file,
      });
      if (result.id !== id) throw new Error("Unexpected import identity. Check the original import ID.");
      setMessage("");
      onObservation(id, attempt, result, undefined, true);
      return true;
    } catch (e) {
      setMessage("");
      if (submission && e instanceof RejectedImportDescriptor && e.operationId === submission.id) {
        const current = sync().find(entry => entry.id === e.operationId);
        if (!current || current.attempt !== submission.attempt || current.missing)
          return true;
        remember({...submission, rejected:true});
      }
      setError(errorText(e));
      // Once sent, clear this file selection even when its response was lost.
      return !!submission;
    } finally {
      setTransferring(undefined);
      inFlight.current = false;
      setBusy(false);
    }
  }
  return {
    entries,
    busy,
    error,
    message,
    warning,
    publishedVersion,
    transferring,
    upload,
    check,
    recover,
    onObservation,
  };
}
export type ImportOperation = ReturnType<typeof useImportOperation>;
