import { useState } from "react";
import { Link } from "react-router-dom";
import { useResource } from "../api/useResource";
import { BrowseTitleLink, useBrowseState, useRestoreBrowsePosition } from "../browseHistory";
import { errorText, send } from "../api/client";
import {
  type LibraryItem,
  type ReceiverSelection,
  type Storage,
  refLabel,
  titleOf,
  titlePath,
} from "../types";
import {
  ReceiverPanel,
  useCast,
  type Cast,
} from "../components/ReceiverPicker";
import StorageBanner from "../components/StorageBanner";
import ConfirmDelete from "../components/ConfirmDelete";
import ProgressStatus from "../components/ProgressStatus";
import {
  Heading,
  Icon,
  Loading,
  Notice,
  Empty,
  bytes,
  dateTime,
} from "../components/ui";

function Row({
  item,
  cast,
  checked,
  toggle,
  remove,
  reload,
  deletable,
  isAdmin,
}: {
  item: LibraryItem;
  cast: Cast;
  checked: boolean;
  toggle: () => void;
  remove: () => void;
  reload: () => void;
  deletable: boolean;
  isAdmin: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const legacyPath = "retention/household-protection?ref=" + encodeURIComponent(JSON.stringify(item.ref));
  const legacy = useResource<{ protected: boolean }>(isAdmin && expanded ? legacyPath : null);
  async function protect(archived = false) {
    setBusy(true);
    setError("");
    try {
      if (archived) {
        await send(legacyPath, "DELETE");
        legacy.reload();
      } else {
        await send("library/" + item.id, "PATCH", { protected: !item.protected });
        reload();
      }
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  const playable = cast.canStart && item.state === "ready" && item.cast_candidate;
  return (
    <tr>
      {isAdmin && <td>
        <input
          type="checkbox"
          aria-label={"Select " + item.name}
          checked={checked && deletable}
          disabled={!deletable}
          onChange={toggle}
        />
      </td>}
      <td>
        <div className="file-title">
          <span className="file-icon">
            <Icon name={"series" in item.ref ? "tv" : "film"} />
          </span>
          <div>
            <strong>{item.name}</strong>
            <small>
              <BrowseTitleLink to={"/title/" + titlePath(titleOf(item.ref))} item={item.id}>
                {refLabel(item.ref)}
              </BrowseTitleLink>{" "}
              · {item.state}
            </small>
          </div>
        </div>
        <details
          className="row-details"
          onToggle={(e) => setExpanded(e.currentTarget.open)}
        >
          <summary>{isAdmin ? "Watch status & protection" : "Watch status"}</summary>
          {expanded && (
            <ProgressStatus media={item.ref}>
              {(resume) =>
                resume && (
                  <button
                    disabled={
                      !playable ||
                      !(Number(cast.selected?.supported_features) & 2)
                    }
                    onClick={() => cast.start(item.id, true)}
                  >
                    Resume
                  </button>
                )
              }
            </ProgressStatus>
          )}
          {isAdmin && !item.read_only && <button disabled={busy} onClick={() => protect()}>
            {item.protected ? "Unprotect file" : "Protect file"}
          </button>}
          {expanded && legacy.data?.protected && (
            <button disabled={busy || legacy.loading} onClick={() => protect(true)}>
              Clear archived Household protection
            </button>
          )}
          {expanded && <Notice message={legacy.error} retry={legacy.reload} />}
          <Notice message={error} />
        </details>
        {!item.cast_candidate && <small>{item.cast_reason}</small>}
        {item.read_only ? <small>Read-only reference</small> : item.protected && <small>Protected</small>}
      </td>
      <td className="col-type">{"series" in item.ref ? "Episode" : "Movie"}</td>
      <td>{bytes(item.size)}</td>
      <td className="col-date">
        <time dateTime={item.created_at}>
          {dateTime(item.created_at).split(",")[0]}
        </time>
      </td>
      <td>
        <div className="button-row">
          <button disabled={!playable} onClick={() => cast.start(item.id)}>
            <Icon name="cast" />
            Cast
          </button>
          {isAdmin && <button
            disabled={!deletable}
            aria-label={"Delete " + item.name}
            onClick={remove}
          >
            <Icon name="trash" />
          </button>}
        </div>
      </td>
    </tr>
  );
}
export default function Library({
  preferred,
  publishedVersion,
  isAdmin,
}: {
  preferred?: ReceiverSelection | null;
  publishedVersion: number;
  isAdmin: boolean;
}) {
  const library = useResource<LibraryItem[]>("library", 0, publishedVersion);
  const storage = useResource<Storage>("storage", 0, publishedVersion);
  const cast = useCast(preferred);
  const [selected, setSelected] = useState<string[]>([]);
  const [snapshot, setSnapshot] = useState<LibraryItem[]>();
  const [message, setMessage] = useState("");
  const [{ query, kind, sort }, setBrowse] = useBrowseState({ query: "", kind: "", sort: "date" });
  useRestoreBrowsePosition(!library.loading && !storage.loading);
  const canDelete = (item: LibraryItem) =>
    isAdmin && item.state === "ready" &&
    !item.read_only &&
    !item.protected &&
    cast.sessions.data !== undefined &&
    !cast.sessions.error &&
    !cast.sessions.data.some((s) => s.active && s.item_id === item.id);
  const rows = (library.data ?? [])
    .filter(
      (i) =>
        (!kind || titleOf(i.ref).kind === kind) &&
        (i.name + " " + refLabel(i.ref))
          .toLowerCase()
          .includes(query.toLowerCase()),
    )
    .sort((a, b) =>
      sort === "date"
        ? b.created_at.localeCompare(a.created_at)
        : sort === "size"
          ? b.size - a.size
          : a.name.localeCompare(b.name),
    );
  const available = rows.filter(canDelete);
  const chosen = available.filter((i) => selected.includes(i.id));
  const all = available.length > 0 && chosen.length === available.length;
  return (
    <section>
      <div className="library-heading">
        <Heading
          title="Local library"
          icon="library"
          sub="Your personal media, managed with Home Assistant"
        />
        {storage.data && <StorageBanner storage={storage.data} />}
      </div>
      <Notice message={storage.error} retry={storage.reload} />
      <div className="library-layout">
        <div>
          <div className="library-tools">
            <div className="search-field">
              <Icon name="search" />
              <input
                type="search"
                aria-label="Search library"
                value={query}
                onChange={(e) => setBrowse({ query: e.target.value, kind, sort })}
                placeholder="Search your library…"
              />
            </div>
            <div className="filters">
              <label>
                Type
                <select value={kind} onChange={(e) => setBrowse({ query, kind: e.target.value, sort })}>
                  <option value="">All</option>
                  <option value="movie">Movies</option>
                  <option value="tv">TV</option>
                </select>
              </label>
              <label>
                Sort
                <select value={sort} onChange={(e) => setBrowse({ query, kind, sort: e.target.value })}>
                  <option value="date">Recently added</option>
                  <option value="name">Name</option>
                  <option value="size">Size</option>
                </select>
              </label>
            </div>
            {isAdmin && <button
              disabled={!chosen.length || chosen.length > 100}
              onClick={() => setSnapshot(chosen)}
            >
              <Icon name="trash" />
              Delete selected
            </button>}
          </div>
          {chosen.length > 100 && <p>Select up to 100 files at once.</p>}
          <Notice message={library.error} retry={library.reload} />
          {library.loading && <Loading />}
          {message && <p role="status">{message}</p>}
          {library.data &&
            (!rows.length ? (
              <Empty
                icon="library"
                title={
                  library.data.length
                    ? "No matching files"
                    : "Your library is empty"
                }
              >
                {library.data.length ? (
                  "Adjust your filters."
                ) : (
                  isAdmin ? <Link to="/downloads">Import an authorized file</Link> : "Files added to Family Cinema appear here."
                )}
              </Empty>
            ) : (
              <div
                className="table-wrap"
                tabIndex={0}
                aria-label="Library files"
              >
                <table>
                  <thead>
                    <tr>
                      {isAdmin && <th>
                        <input
                          type="checkbox"
                          aria-label="Select all visible files"
                          checked={all}
                          disabled={!available.length}
                          onChange={() =>
                            setSelected(all ? [] : available.map((i) => i.id))
                          }
                        />
                      </th>}
                      <th>Title</th>
                      <th className="col-type">Type</th>
                      <th>Size</th>
                      <th className="col-date">Date added</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((i) => (
                      <Row
                        key={i.id}
                        item={i}
                        cast={cast}
                        isAdmin={isAdmin}
                        checked={selected.includes(i.id)}
                        deletable={canDelete(i)}
                        toggle={() =>
                          setSelected((old) =>
                            old.includes(i.id)
                              ? old.filter((id) => id !== i.id)
                              : [...old, i.id],
                          )
                        }
                        remove={() => setSnapshot([i])}
                        reload={library.reload}
                      />
                    ))}
                  </tbody>
                </table>
              </div>
            ))}
        </div>
        <ReceiverPanel cast={cast} />
      </div>
      {snapshot && (
        <ConfirmDelete
          items={snapshot}
          close={() => setSnapshot(undefined)}
          complete={(msg) => {
            setSnapshot(undefined);
            setSelected([]);
            setMessage(msg);
            library.reload();
            storage.reload();
          }}
        />
      )}
    </section>
  );
}
