import { useState } from "react";
import { useResource } from "../api/useResource";
import type { MediaRef, ReceiverSelection } from "../types";
import { ProviderCastControls } from "./FlixtorDirectCast";

const itemUrl = /^https:\/\/app\.plex\.tv\/desktop\/#!\/server\/([a-zA-Z0-9_-]+)\/details\?key=%2Flibrary%2Fmetadata%2F([1-9][0-9]*)$/;
export type PlexMatch = { url: string; server: string };
export const isPlexItem = (url: string) => itemUrl.test(url);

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
