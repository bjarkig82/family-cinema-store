import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useResource } from "../api/useResource";
import { appStoragePath } from "../titleLinks";
import { refKey, type MediaRef, type Progress, type ReceiverSelection } from "../types";
import { ProviderCastControls } from "./FlixtorDirectCast";
import { AdminHint, Loading, Notice } from "./ui";

const itemUrl = /^https:\/\/app\.plex\.tv\/desktop\/#!\/server\/([a-zA-Z0-9_-]+)\/details\?key=%2Flibrary%2Fmetadata%2F([1-9][0-9]*)$/;
export type PlexMatch = { url: string; server: string };
type PlexLookup = { status: "found" | "not_found" | "disconnected" | "unavailable"; matches: PlexMatch[] };
type CastAccess = {
  can_cast: boolean;
  reason?: "relay_unavailable" | "relay_port_disabled" | "plex_connection_required" | "authorization_required"
    | "another_profile";
};

function isStoredMatch(value: unknown): value is PlexMatch {
  return typeof value === "object" && value !== null
    && "url" in value && typeof value.url === "string" && itemUrl.test(value.url)
    && "server" in value && typeof value.server === "string";
}

export function createPlexCache(profileScope: string) {
  const prefix = "family-cinema.plex.v1." + JSON.stringify([appStoragePath(), profileScope]) + ".";
  const entries = new Map<string, PlexMatch[] | undefined>();
  return {
    get(key: string) {
      if (entries.has(key)) return entries.get(key);
      try {
        const stored = window.sessionStorage.getItem(prefix + key);
        const matches: unknown = stored && JSON.parse(stored);
        if (Array.isArray(matches)) return matches.filter(isStoredMatch);
      } catch {
        // This tab can still remember matches in memory if storage is unavailable.
      }
    },
    set(key: string, matches: PlexMatch[]) {
      entries.set(key, matches);
      try {
        window.sessionStorage.setItem(prefix + key, JSON.stringify(matches));
      } catch {
        // Keep the in-memory match if storage is unavailable or full.
      }
    },
    delete(key: string) {
      entries.set(key, undefined);
      try {
        window.sessionStorage.removeItem(prefix + key);
      } catch {
        // The in-memory entry takes precedence for the rest of this page load.
      }
    },
  };
}

export type PlexCache = ReturnType<typeof createPlexCache>;

export function usePlexAvailability(media: MediaRef, cache?: PlexCache) {
  const key = refKey(media);
  const [cached] = useState(() => cache?.get(key));
  const { data, loading, error, reload } = useResource<PlexLookup>("plex/title/" + key);
  const status = data?.status;
  const freshMatches = useMemo(() => data?.status === "found"
    ? data.matches.filter(match => itemUrl.test(match.url)) : undefined, [data]);
  useEffect(() => {
    if (freshMatches?.length) {
      cache?.set(key, freshMatches);
    } else if (freshMatches || status === "not_found" || status === "disconnected" || error) {
      cache?.delete(key);
    }
  }, [cache, error, freshMatches, key, status]);
  const unavailable = status === "unavailable";
  const matches = freshMatches ?? ((loading || unavailable) ? cached ?? [] : []);
  return { matches, loading: loading && matches.length === 0, unavailable, error, reload };
}

export default function PlexDirectCast({ media, matches, preferred, requireResume, onBusyChange }: {
  media: MediaRef; matches: PlexMatch[]; preferred?: ReceiverSelection | null;
  requireResume?: boolean; onBusyChange?: (busy: boolean) => void;
}) {
  const episode = "series" in media;
  const canSelectItem = episode || media.kind === "movie";
  const access = useResource<CastAccess>(canSelectItem ? "plex/cast-access" : null);
  // Offer the same Resume choice as Flixtor for a position saved from a Plex cast.
  const progress = useResource<Progress>(canSelectItem && !requireResume
    ? "progress?" + new URLSearchParams({ ref: JSON.stringify(media) }) : null);
  const savedPosition = progress.data?.status === "partial" && progress.data.source === "plex"
    ? progress.data.position : null;
  const [selected, setSelected] = useState("");
  const [busy, setBusy] = useState(false);
  const match = matches.find(item => item.url === selected) ?? matches[0];
  const item = match && itemUrl.exec(match.url);
  if (!item) return null;
  if (!canSelectItem) return <p className="hint">Choose a season and episode to cast from Plex.</p>;
  if (access.loading) return <Loading label="Checking Plex casting access…" />;
  if (access.error)
    return <Notice message={access.error} retry={access.reload} />;
  if (!access.data?.can_cast) {
    switch (access.data?.reason) {
      case "relay_port_disabled":
        return <p className="hint">Turn on the Cast media relay port under Network in the Home Assistant Family Cinema app configuration.</p>;
      case "relay_unavailable":
        return <p className="hint">Family Cinema couldn't find Home Assistant's local network address for the Cast media relay.
          Set <code>plex_cast_url</code> in the Home Assistant Family Cinema app configuration.</p>;
      case "plex_connection_required":
        return <p className="hint"><AdminHint viewer="Plex isn't connected yet. Ask a household admin to connect it.">
          Connect Plex under Plex account in <Link to="/settings">Settings</Link> to cast.</AdminHint></p>;
      case "authorization_required":
        return <p className="hint"><AdminHint viewer="Plex casting is set up from a household admin's Home Assistant profile. Ask them to cast this, or use Open in Plex.">
          Enable Plex casting for this profile under Plex account in <Link to="/settings">Settings</Link> to choose a device.</AdminHint></p>;
      case "another_profile":
        return <p className="hint">Switch to the Home Assistant profile that enabled Plex casting to choose a device.</p>;
      default:
        return <p className="hint">Choose a device from a Home Assistant profile with Plex casting enabled.</p>;
    }
  }
  return (
    <>
      {matches.length > 1 && <label>
        Plex copy
        <select value={match.url} disabled={busy} onChange={event => setSelected(event.target.value)}>
          {matches.map((copy, index) => (
            <option key={copy.url} value={copy.url}>{copy.server} · Copy {index + 1}</option>
          ))}
        </select>
      </label>}
      <ProviderCastControls key={match.url} active provider="plex" preferred={preferred}
        label={requireResume ? "Resume on Plex" : episode ? "Cast episode" : "Cast movie"}
        requireResume={requireResume} savedPosition={savedPosition} onBusyChange={value => { setBusy(value); onBusyChange?.(value); }}
        selection={{ref: media, server_id: item[1], rating_key: item[2]}} />
    </>
  );
}
