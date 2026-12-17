import { useState } from "react";
import { useResource } from "../api/useResource";
import { refKey, type LibraryItem, type MediaRef, type ReceiverSelection } from "../types";
import { ReceiverPicker, useCast } from "./ReceiverPicker";
import { Loading, Notice } from "./ui";

/** The household's own copy, offered first in Watch on TV: it needs no account or provider. */
export default function LibraryCopies({ media, preferred }: {
  media: MediaRef;
  preferred?: ReceiverSelection | null;
}) {
  const library = useResource<LibraryItem[]>("library");
  const key = refKey(media);
  const copies = library.data?.filter(item => item.state === "ready" && refKey(item.ref) === key) ?? [];
  const castable = copies.filter(item => item.cast_candidate);
  if (library.error || copies.length === 0) return null;
  return (
    <section className="library-copies" aria-label="In your library">
      <h3>In your library</h3>
      {castable.length > 0
        ? <LibraryCast copies={castable} preferred={preferred} />
        : <p className="hint">{copies[0].name} can't be cast: {copies[0].cast_reason}.</p>}
    </section>
  );
}

function LibraryCast({ copies, preferred }: { copies: LibraryItem[]; preferred?: ReceiverSelection | null }) {
  const cast = useCast(preferred);
  const [choice, setChoice] = useState("");
  const item = copies.length === 1 ? copies[0] : copies.find(copy => copy.id === choice);
  return (
    <>
      {copies.length > 1 && (
        <label>Library copy
          <select value={item?.id ?? ""} disabled={!!cast.command} onChange={event => setChoice(event.target.value)}>
            <option value="">Choose a file</option>
            {copies.map(copy => <option key={copy.id} value={copy.id}>{copy.name}</option>)}
          </select>
        </label>
      )}
      <ReceiverPicker cast={cast} />
      {cast.command && <Loading label={cast.command} />}
      <Notice message={cast.error} />
      <div className="button-row">
        <button type="button" className="primary" disabled={!item || !cast.canStart}
          onClick={() => item && void cast.start(item.id)}>
          Cast from library
        </button>
      </div>
    </>
  );
}
