import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useResource } from "../api/useResource";
import { appStoragePath } from "../titleLinks";
import { refKey, type MediaRef, type Progress, type ReceiverSelection } from "../types";
import { ProviderCastControls } from "./FlixtorDirectCast";
import { Loading, Notice } from "./ui";

const itemId = /^[0-9a-f]{32}$/;
// The server address is the household's own, so any host, port and path prefix is fine, but the
// link must be a Jellyfin details page for exactly this item.
const detailsTail = /\/web\/#\/details\?id=([0-9a-f]{32})&serverId=[0-9A-Za-z-]{1,64}$/;
export type JellyfinMatch = { item_id: string; library: string; url: string };
type JellyfinLookup = { status: "found" | "not_found" | "disconnected" | "unavailable"; matches: JellyfinMatch[] };
type CastAccess = {
  can_cast: boolean;
  reason?: "relay_unavailable" | "relay_port_disabled" | "jellyfin_connection_required";
};

function isMatch(value: unknown): value is JellyfinMatch {
  if (typeof value !== "object" || value === null) return false;
  const { item_id, library, url } = value as Record<string, unknown>;
  if (typeof item_id !== "string" || !itemId.test(item_id) || typeof library !== "string" || typeof url !== "string")
    return false;
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
    if (parsed.username || parsed.password) return false;
  } catch {
    return false;
  }
  return detailsTail.exec(url)?.[1] === item_id;
}

/** Each copy's library name, with " (2)", " (3)"… added when names repeat. */
export function jellyfinCopyLabels(matches: JellyfinMatch[]): string[] {
  const seen = new Map<string, number>();
  return matches.map(({ library }) => {
    const count = (seen.get(library) ?? 0) + 1;
    seen.set(library, count);
    return count > 1 ? `${library} (${count})` : library;
  });
}

export function createJellyfinCache(profileScope: string) {
  const prefix = "family-cinema.jellyfin.v1." + JSON.stringify([appStoragePath(), profileScope]) + ".";
  const entries = new Map<string, JellyfinMatch[] | undefined>();
  return {
    get(key: string) {
      if (entries.has(key)) return entries.get(key);
      try {
        const stored = window.sessionStorage.getItem(prefix + key);
        const matches: unknown = stored && JSON.parse(stored);
        if (Array.isArray(matches)) return matches.filter(isMatch);
      } catch {
        // This tab can still remember matches in memory if storage is unavailable.
      }
    },
    set(key: string, matches: JellyfinMatch[]) {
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

export type JellyfinCache = ReturnType<typeof createJellyfinCache>;

export function useJellyfinAvailability(media: MediaRef, cache?: JellyfinCache) {
  const key = refKey(media);
  const [cached] = useState(() => cache?.get(key));
  const { data, loading, error, reload } = useResource<JellyfinLookup>("jellyfin/title/" + key);
  const status = data?.status;
  const freshMatches = useMemo(() => data?.status === "found" && Array.isArray(data.matches)
    ? data.matches.filter(isMatch) : undefined, [data]);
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

export default function JellyfinDirectCast({ media, matches, preferred, requireResume, onBusyChange }: {
  media: MediaRef; matches: JellyfinMatch[]; preferred?: ReceiverSelection | null;
  requireResume?: boolean; onBusyChange?: (busy: boolean) => void;
}) {
  const episode = "series" in media;
  const canSelectItem = episode || media.kind === "movie";
  const access = useResource<CastAccess>(canSelectItem ? "jellyfin/cast-access" : null);
  // Offer the same Resume choice as Plex for a position saved from a Jellyfin cast.
  const progress = useResource<Progress>(canSelectItem && !requireResume
    ? "progress?" + new URLSearchParams({ ref: JSON.stringify(media) }) : null);
  const savedPosition = progress.data?.status === "partial" && progress.data.source === "jellyfin"
    ? progress.data.position : null;
  const [selected, setSelected] = useState("");
  const [busy, setBusy] = useState(false);
  const match = matches.find(item => item.url === selected) ?? matches[0];
  const labels = jellyfinCopyLabels(matches);
  if (!match) return null;
  if (!canSelectItem) return <p className="hint">Choose a season and episode to cast from Jellyfin.</p>;
  if (access.loading) return <Loading label="Checking Jellyfin casting access…" />;
  if (access.error)
    return <Notice message={access.error} retry={access.reload} />;
  if (!access.data?.can_cast) {
    switch (access.data?.reason) {
      case "relay_port_disabled":
        return <p className="hint">Turn on the Cast media relay port under Network in the Home Assistant Family Cinema app configuration.</p>;
      case "relay_unavailable":
        return <p className="hint">Family Cinema couldn't find Home Assistant's local network address for the Cast media relay.
          Set <code>plex_cast_url</code> in the Home Assistant Family Cinema app configuration.</p>;
      case "jellyfin_connection_required":
        return <p className="hint">Connect a Jellyfin server in <Link to="/settings">Settings</Link> to cast from it.</p>;
      default:
        return <p className="hint">Casting from Jellyfin isn't available right now. Ask a household admin, or use Open in Jellyfin.</p>;
    }
  }
  return (
    <>
      {matches.length > 1 && <label>
        Jellyfin copy
        <select value={match.url} disabled={busy} onChange={event => setSelected(event.target.value)}>
          {matches.map((copy, index) => (
            <option key={copy.url} value={copy.url}>{labels[index]}</option>
          ))}
        </select>
      </label>}
      <ProviderCastControls key={match.url} active provider="jellyfin" preferred={preferred}
        label={requireResume ? "Resume on Jellyfin" : episode ? "Cast episode" : "Cast movie"}
        requireResume={requireResume} savedPosition={savedPosition}
        onBusyChange={value => { setBusy(value); onBusyChange?.(value); }}
        selection={{ref: media, item_id: match.item_id}} />
    </>
  );
}
