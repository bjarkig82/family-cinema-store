import { useEffect, useRef, useState } from "react";
import { errorText, send } from "../api/client";
import type { LibraryItem } from "../types";
import { Notice } from "./ui";
export default function ConfirmDelete({
  items,
  close,
  complete,
}: {
  items: LibraryItem[];
  close: () => void;
  complete: (message: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    const el = dialog.current;
    if (el?.showModal) el.showModal();
    else el?.setAttribute("open", "");
    return () => el?.close?.();
  }, []);
  async function remove() {
    setBusy(true);
    setError("");
    const snapshot = items.map(({ id, name, size }) => ({ id, name, size }));
    try {
      const result = await send<{
        deleted: string[];
        blocked: Record<string, string>;
      }>("library/delete", "POST", {
        ids: snapshot.map((i) => i.id),
        confirmed: true,
        items: snapshot,
      });
      const blocked = snapshot
        .filter((i) => i.id in result.blocked)
        .map((i) => i.name + " — " + result.blocked[i.id]);
      complete(
        "Deleted " + result.deleted.length + " file(s). " + blocked.join(" · "),
      );
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <dialog
      ref={dialog}
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) close();
      }}
      aria-labelledby="delete-title"
    >
      <h2 id="delete-title">Delete selected files?</h2>
      <p>These files will be permanently removed from your library.</p>
      <ul>
        {items.map((i) => (
          <li key={i.id}>
            {i.name} · {i.size.toLocaleString()} bytes
          </li>
        ))}
      </ul>
      <strong>
        Total · {items.reduce((sum, i) => sum + i.size, 0).toLocaleString()}{" "}
        bytes
      </strong>
      <Notice message={error} />
      <div className="button-row">
        <button autoFocus disabled={busy} onClick={close}>
          Keep files
        </button>
        <button className="danger" disabled={busy} onClick={remove}>
          Confirm deletion
        </button>
      </div>
    </dialog>
  );
}
