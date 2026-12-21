import { useState, type ReactNode } from "react";
import { errorText } from "../api/client";
import { streamingAction, type StreamingChoice, type StreamingOptions, type StreamingReceiver } from "../api/streaming";
import { useResource } from "../api/useResource";
import { External, Loading, Notice, safeLink } from "./ui";
import { CastSelector } from "./CastSelector";
import FlixtorDirectCast from "./FlixtorDirectCast";
import JellyfinDirectCast, { jellyfinCopyLabels, type JellyfinMatch, type useJellyfinAvailability } from "./JellyfinDirectCast";
import PlexDirectCast, { type PlexMatch, type usePlexAvailability } from "./PlexDirectCast";
import { refKey, titleOf, titlePath, type FlixtorLookup, type MediaRef, type ReceiverSelection, type TitleRef } from "../types";

type Lookup = { kind: "movie" | "tv"; id: number; season?: number; episode?: number; region: string };
const categories = { flatrate: "Subscription", free: "Free", ads: "Ad-supported", rent: "Rent", buy: "Buy" };
// Offers a household can watch without paying per title.
const included = (choice: StreamingChoice) => choice.offer_types.some(type => type !== "rent" && type !== "buy");

function flixtorWatchUrl(value: string, kind: TitleRef["kind"]) {
  // The lookup has already checked the host against the configured Flixtor origin.
  try {
    const url = new URL(value);
    const watch = /^\/watch\/(movie|tv)\/[1-9][0-9]*\/[^/]+$/.exec(url.pathname);
    if (url.protocol === "https:" && !url.username && !url.password && !url.search && !url.hash && watch?.[1] === kind)
      return url.href;
  } catch {
    // Ignore malformed lookup URLs.
  }
}

function publicNetflixTitle(raw: string) {
  // Send only the public title ID. A shared link can include tracking parameters.
  const match = /^https:\/\/(?:www\.)?netflix\.com\/(?:[a-z]{2}(?:-[a-z]{2})?\/)?title\/([1-9][0-9]{0,15})\/?(?:\?[^#\s\\]*)?$/.exec(raw);
  return match ? "https://www.netflix.com/title/" + match[1] : null;
}

function ReceiverAction({ receiver, choice, lookup }: {
  receiver: StreamingReceiver; choice: StreamingChoice; lookup: Lookup;
}) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  if (receiver.platform === "cast") return (
    <p>Open {choice.name} on your phone or tablet. If the provider supports Cast for this title and device, use its Cast button to choose {receiver.name} there. You must select the device again in the provider app.</p>
  );
  if (receiver.platform !== "androidtv_remote" || !receiver.can_launch)
    return <p>This device cannot receive an app launch in its current state ({receiver.state}).</p>;
  if (!choice.launch_kind)
    return <p>Open {choice.name} on the TV and search for the title.</p>;
  const titleLaunch = choice.launch_kind === "title";
  if (titleLaunch && !choice.title_version)
    return <p>Check availability again to confirm the saved title link.</p>;
  async function launch(again = false) {
    if (busy || (message && !again)) return;
    setBusy(true);
    setError("");
    try {
      const result = await streamingAction<{ status: string; launch_kind: string }>("streaming/launch", "POST", {
        ...lookup, provider_id: choice.provider_id, receiver_id: receiver.entity_id,
        registry_id: receiver.registry_id, launch_kind: choice.launch_kind,
        ...(titleLaunch ? {title_version: choice.title_version} : {}),
      });
      if (result.status !== "requested" || result.launch_kind !== choice.launch_kind)
        throw new Error("Unexpected launch response.");
      setMessage(titleLaunch ? "Title launch requested." : "App launch requested.");
    } catch (e) {
      setError(errorText(e) + " Check the TV before trying again.");
    } finally { setBusy(false); }
  }
  return (
    <>
      <p>{titleLaunch
        ? <>Open the household-supplied Netflix title link on {receiver.name}. Family Cinema cannot verify its title match or your account access.</>
        : <>Open {choice.app_name || choice.name} on {receiver.name}, then choose your title in the app.</>}</p>
      <button className="primary" type="button" disabled={busy || !!message} onClick={() => void launch()}>
        {titleLaunch ? "Open title on TV" : "Open app on TV"}
      </button>
      {message && <p role="status">{message} Check the TV for playback.</p>}
      {message && <button type="button" disabled={busy} onClick={() => void launch(true)}>Send again</button>}
      <Notice message={error} />
    </>
  );
}

function PlaybackTargets({ receivers, value, onChange, preferred }: {
  receivers: ReturnType<typeof useResource<StreamingReceiver[]>>; value: string; onChange: (id: string) => void;
  preferred?: ReceiverSelection | null;
}) {
  const devices = receivers.data ?? [];
  const preferredId = devices.find(r => r.entity_id === preferred?.entity_id && r.registry_id === preferred.registry_id)?.registry_id;
  return <CastSelector label="Playback target" devices={devices.map(r => ({
    ...r, detail: r.platform === "cast" ? "Cast in provider app" : "Android TV",
  }))} value={value} onChange={onChange} preferredId={preferredId} loading={receivers.loading}
    error={receivers.error} reload={receivers.reload}
    emptyMessage="No playback targets found. Open the streaming service on your device." />;
}

function OfferDetails({ choice, lookup, admin, canUseReceiver, receiver, reload }: {
  choice: StreamingChoice; lookup: Lookup; admin: boolean; canUseReceiver: boolean;
  receiver?: StreamingReceiver; reload: () => void;
}) {
  const [url, setUrl] = useState(choice.title_url ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const savedLink = choice.accepts_title_link && choice.service === "netflix" && choice.title_url && publicNetflixTitle(choice.title_url);
  async function saveLink(value: string | null) {
    if (busy) return;
    const canonical = value === null ? null : publicNetflixTitle(value);
    if (value !== null && !canonical) {
      setError("Enter a public Netflix title URL.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      await streamingAction("streaming/netflix-link", "PUT", { ...lookup, provider_id: choice.provider_id, url: canonical });
      reload();
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  }
  return (
    <>
      <p className="hint">Check access and any price with {choice.name}.</p>
      {savedLink && <p><a href={savedLink} target="_blank" rel="noopener noreferrer">Open household-supplied Netflix title link</a></p>}
      {safeLink(choice.listing_url) && <p><External href={choice.listing_url}>View regional watch listing on TMDB</External></p>}
      {lookup.episode !== undefined && choice.scope !== "episode" && <p>This {choice.scope} listing does not confirm availability of the selected episode.</p>}
      {!busy && receiver && <ReceiverAction key={receiver.registry_id} receiver={receiver} choice={choice} lookup={lookup} />}
      {!canUseReceiver && <p>Open {choice.name} in the provider app. An administrator can choose a playback target here.</p>}
      {choice.accepts_title_link && choice.service === "netflix" && admin && lookup.episode === undefined && (
        <details>
          <summary>Netflix title link</summary>
        <form onSubmit={event => { event.preventDefault(); void saveLink(url.trim()); }}>
          <label>Netflix title URL
            <input type="url" maxLength={256} value={url} autoComplete="off" disabled={busy} placeholder="https://www.netflix.com/title/…" onChange={event => setUrl(event.target.value)} />
          </label>
          <div className="button-row">
            <button disabled={busy || !url.trim() || url.trim() === choice.title_url}>Save Netflix title link</button>
            {choice.title_url && <button type="button" disabled={busy} onClick={() => void saveLink(null)}>Remove Netflix title link</button>}
          </div>
          <Notice message={error} />
        </form>
        </details>
      )}
    </>
  );
}

function Listings({ lookup, fallback, flixtor, plex, plexLoading, jellyfin, jellyfinLoading, media, title, selected, select, target, selectTarget, reload, preferred }: {
  lookup: Lookup | null; fallback: ReactNode; flixtor?: string; plex: PlexMatch[]; plexLoading: boolean;
  jellyfin: JellyfinMatch[]; jellyfinLoading: boolean; media: MediaRef; title: TitleRef;
  selected: string; select: (value: string) => void; target: string; selectTarget: (id: string) => void; reload: () => void;
  preferred?: ReceiverSelection | null;
}) {
  const query = lookup && new URLSearchParams(Object.entries(lookup).map(([key, value]) => [key, String(value)]));
  const options = useResource<StreamingOptions>(query && "streaming/options?" + query);
  const regional = !options.error && options.data?.region === lookup?.region ? options.data : undefined;
  const choices = regional?.choices ?? [];
  const flixtorSelected = !!flixtor && selected === "flixtor";
  const plexSelected = plex.length > 0 && selected === "plex";
  const canUseReceiver = regional?.can_use_receiver ?? regional?.can_manage ?? false;
  const jellyfinSelected = jellyfin.length > 0 && selected === "jellyfin";
  const jellyfinLabels = jellyfinCopyLabels(jellyfin);
  const eligible = canUseReceiver && choices.length > 0 && !flixtorSelected && !plexSelected && !jellyfinSelected;
  const receivers = useResource<StreamingReceiver[]>(eligible ? "streaming/receivers" : null, 30000);
  const empty = !flixtor && plex.length === 0 && jellyfin.length === 0 && choices.length === 0;
  const optionsError = options.error && <Notice message={options.error} retry={options.reload} />;
  const emptyMessage = !lookup ? fallback : options.loading ? <Loading />
    : optionsError || <p>No current service choices for this selection in {lookup.region}.</p>;
  if (empty && !plexLoading && !jellyfinLoading) return emptyMessage;
  const choice = choices.find(c => String(c.provider_id) === selected);
  // Start from the household TV when it is free; any choice the viewer makes wins.
  const preferredTarget = receivers.data?.find(r => r.entity_id === preferred?.entity_id &&
    r.registry_id === preferred.registry_id && ["idle", "on", "off"].includes(r.state))?.registry_id;
  // "none" records that the viewer cleared the choice, so the household TV doesn't come back.
  const effectiveTarget = target === "none" ? "" : target || preferredTarget || "";
  const receiver = !receivers.error ? receivers.data?.find(r => r.registry_id === effectiveTarget && !["unknown", "unavailable", "disconnected", "standby"].includes(r.state)) : undefined;
  const sorted = [...choices].sort((a, b) => Number(b.configured) - Number(a.configured) || a.name.localeCompare(b.name));
  return (
    <>
      <div className="watch-tv-selectors"><label>Streaming service
        <span className="streaming-service-select" data-plex-loading={plexLoading || jellyfinLoading || undefined}>
          <select value={choice || flixtorSelected || plexSelected || jellyfinSelected ? selected : ""} onChange={event => select(event.target.value)}>
            <option value="">Choose a service</option>
            {(flixtor || plex.length > 0 || plexLoading || jellyfin.length > 0 || jellyfinLoading) && <optgroup label="Play on a TV from here">
              {flixtor && <option value="flixtor">Flixtor</option>}
              {(plex.length > 0 || plexLoading) && <option value="plex" disabled={plexLoading}>
                {plexLoading ? "Plex · Checking…" : "Plex"}
              </option>}
              {(jellyfin.length > 0 || jellyfinLoading) && <option value="jellyfin" disabled={jellyfinLoading}>
                {jellyfinLoading ? "Jellyfin · Checking…" : "Jellyfin"}
              </option>}
            </optgroup>}
            {([["Streaming apps", sorted.filter(included)], ["Rent or buy", sorted.filter(c => !included(c))]] as const)
              .filter(([, group]) => group.length > 0).map(([label, group]) => (
              <optgroup key={label} label={label}>
                {group.map(c => <option key={c.provider_id} value={c.provider_id}>
                  {c.name} · {c.offer_types.map(type => categories[type]).join(" / ")}{c.configured && " · Household service"}
                </option>)}
              </optgroup>
            ))}
          </select>
        </span>
      </label>
      {eligible && <PlaybackTargets receivers={receivers} value={receiver?.registry_id ?? ""}
        onChange={id => selectTarget(id || "none")} preferred={preferred} />}
      {flixtor && (title.kind === "movie" || "series" in media) && (
        <FlixtorDirectCast key={refKey(media)} active={flixtorSelected} media={media} preferred={preferred} />
      )}
      </div>
      {lookup && options.loading && !empty && <p className="hint" role="status">Checking streaming services…</p>}
      {flixtorSelected && <p className="hint"><span className="state sentence">Beta</span>{" "}
        Family Cinema finds the stream and sends it to a Cast device. It works best on receivers running mpv or VLC.
        If nothing plays within a minute, open it on Flixtor instead.</p>}
      {plexSelected && <p className="hint">Plays from a Plex library on a Cast device on your network.</p>}
      {jellyfinSelected && <p className="hint">Plays from your Jellyfin server on a Cast device on your network.</p>}
      {flixtorSelected && <p><a href={flixtor} target="_blank" rel="noopener noreferrer">
        {title.kind === "tv" ? "Open series on Flixtor" : "Open on Flixtor"}
      </a></p>}
      {flixtorSelected && title.kind === "tv" && !("series" in media) && (
        <p className="hint">Choose a season and episode to cast it from Flixtor.</p>
      )}
      {plexSelected && <PlexDirectCast key={refKey(media)} media={media} matches={plex} preferred={preferred} />}
      {plexSelected && plex.map(match => <p key={match.url}>
        <a href={match.url} target="_blank" rel="noopener noreferrer">
          Open in Plex{plex.length > 1 && " · " + match.server}
        </a>
      </p>)}
      {jellyfinSelected && <JellyfinDirectCast key={refKey(media)} media={media} matches={jellyfin} preferred={preferred} />}
      {jellyfinSelected && jellyfin.map((match, index) => <p key={match.url}>
        <a href={match.url} target="_blank" rel="noopener noreferrer">
          Open in Jellyfin{jellyfin.length > 1 && " · " + jellyfinLabels[index]}
        </a>
      </p>)}
      {choice && lookup && regional && <OfferDetails key={lookup.region + ":" + choice.provider_id} choice={choice} lookup={lookup}
        admin={regional.can_manage} canUseReceiver={canUseReceiver} receiver={receiver} reload={reload} />}
      {empty ? emptyMessage : optionsError}
    </>
  );
}

export type SourceSelection = {
  selected: string; select: (value: string) => void; target: string; selectTarget: (id: string) => void;
};

export default function StreamingChoices({ media, lookup, fallback, preferred, plexAvailability, jellyfinAvailability, sources }: {
  media: MediaRef; lookup: Lookup | null; fallback: ReactNode; preferred?: ReceiverSelection | null;
  plexAvailability: ReturnType<typeof usePlexAvailability>;
  jellyfinAvailability: ReturnType<typeof useJellyfinAvailability>;
  /** Lifted by the title page so a source survives an episode change. */
  sources?: SourceSelection;
}) {
  const title = titleOf(media);
  const result = useResource<FlixtorLookup>("flixtor/title/" + titlePath(title));
  const url = result.data?.status === "found" ? result.data.url : undefined;
  const flixtor = url ? flixtorWatchUrl(url, title.kind) : undefined;
  const [ownSelected, ownSelect] = useState("");
  const [ownTarget, ownSelectTarget] = useState("");
  const { selected, select, target, selectTarget } = sources ??
    { selected: ownSelected, select: ownSelect, target: ownTarget, selectTarget: ownSelectTarget };
  const [revision, setRevision] = useState(0);
  return (
    <div className="streaming-choices">
      <Listings key={revision} lookup={lookup} fallback={fallback} flixtor={flixtor} media={media} title={title}
        plex={plexAvailability.matches} plexLoading={plexAvailability.loading}
        jellyfin={jellyfinAvailability.matches} jellyfinLoading={jellyfinAvailability.loading}
        preferred={preferred} selected={selected} select={select} target={target} selectTarget={selectTarget}
        reload={() => setRevision(n => n + 1)} />
      {plexAvailability.unavailable && <p className="hint">Plex couldn’t finish checking its libraries.</p>}
      {jellyfinAvailability.unavailable && <p className="hint">Jellyfin couldn’t finish checking its libraries.</p>}
    </div>
  );
}
