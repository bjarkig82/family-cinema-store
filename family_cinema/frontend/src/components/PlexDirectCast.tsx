import { useEffect, useMemo, useState } from "react";
import { useResource } from "../api/useResource";
import { appStoragePath } from "../titleLinks";
import { refKey, type MediaRef, type ReceiverSelection } from "../types";
import { ProviderCastControls } from "./FlixtorDirectCast";

const itemUrl = /^https:\/\/app\.plex\.tv\/desktop\/#!\/server\/([a-zA-Z0-9_-]+)\/details\?key=%2Flibrary%2Fmetadata%2F([1-9][0-9]*)$/;
export type PlexMatch = { url: string; server: string };
type PlexLookup = { status: "found" | "not_found" | "disconnected" | "unavailable"; matches: PlexMatch[] };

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

export function usePlexAvailability(media: MediaRef, cache: PlexCache) {
  const key = refKey(media);
  const [cached] = useState(() => cache.get(key));
  const { data, loading, error } = useResource<PlexLookup>("plex/title/" + key);
  const status = data?.status;
  const freshMatches = useMemo(() => data?.status === "found"
    ? data.matches.filter(match => itemUrl.test(match.url)) : undefined, [data]);
  useEffect(() => {
    if (freshMatches?.length) {
      cache.set(key, freshMatches);
    } else if (freshMatches || status === "not_found" || status === "disconnected" || error) {
      cache.delete(key);
    }
  }, [cache, error, freshMatches, key, status]);
  const unavailable = status === "unavailable";
  const matches = freshMatches ?? ((loading || unavailable) ? cached ?? [] : []);
  return { matches, loading: loading && matches.length === 0, unavailable };
}

export default function PlexDirectCast({ media, matches, preferred }: {
  media: MediaRef; matches: PlexMatch[]; preferred?: ReceiverSelection | null;
}) {
  const episode = "series" in media;
  const access = useResource<{can_cast: boolean}>(episode || media.kind === "movie" ? "plex/cast-access" : null);
  const [selected, setSelected] = useState("");
  const match = matches.find(item => item.url === selected) ?? matches[0];
  const item = match && itemUrl.exec(match.url);
  if (!access.data?.can_cast || access.error || !item) return null;
  return (
    <>
      {matches.length > 1 && <label>
        Plex copy
        <select value={match.url} onChange={event => setSelected(event.target.value)}>
          {matches.map((copy, index) => (
            <option key={copy.url} value={copy.url}>{copy.server} · Copy {index + 1}</option>
          ))}
        </select>
      </label>}
      <ProviderCastControls key={match.url} active provider="plex" preferred={preferred}
        label={episode ? "Cast episode" : "Cast movie"}
        selection={{ref: media, server_id: item[1], rating_key: item[2]}} />
    </>
  );
}
