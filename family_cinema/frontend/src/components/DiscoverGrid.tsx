import { useCallback, useEffect, useState } from "react";
import { useResource } from "../api/useResource";
import { BrowseTitleLink } from "../browseHistory";
import { type Rating, type Title, titlePath } from "../types";
import { Artwork } from "./PosterCard";
import { safeLink } from "./ui";

const sources = [
  { source: "imdb", kind: "user", scale: 10, label: "IMDb", short: "IMDb" },
  { source: "rotten_tomatoes", kind: "critic", scale: 100, label: "RT critics", short: "RT" },
  { source: "metacritic", kind: "critic", scale: 100, label: "Metacritic", short: "MC" },
] as const;

type DatasetUsage = (key: string, used: boolean) => void;

function DiscoverCard({ title, reportDataset }: { title: Title; reportDataset: DatasetUsage }) {
  const key = titlePath(title.ref);
  const ratings = useResource<Rating[]>("titles/" + key + "/ratings");
  const scores = sources.map(source => {
    const rating = ratings.data?.find(r => r.source === source.source && r.kind === source.kind
      && r.status === "known" && r.scale === source.scale && r.value !== null
      && Number.isFinite(r.value) && r.value >= 0 && r.value <= source.scale);
    return { ...source, rating };
  });
  const usesDataset = scores[0].rating?.provenance === "imdb_dataset";
  useEffect(() => {
    reportDataset(key, usesDataset);
    return () => reportDataset(key, false);
  }, [key, usesDataset, reportDataset]);

  return (
    <article className="discover-card">
      <BrowseTitleLink to={"/title/" + key} className="discover-title-link"
        aria-label={title.title + (title.year ? " (" + title.year + ")" : "")}>
        <Artwork title={title} portrait />
        <h3 title={title.title}>{title.title}</h3>
        <span className="discover-year">{title.year ?? "—"}</span>
      </BrowseTitleLink>
      <div className="discover-ratings">
        {scores.map(({ source, label, short, scale, rating }) => {
          const value = rating?.value;
          const visibleValue = value == null ? "—" : source === "rotten_tomatoes" ? value + "%" : String(value);
          const accessibleValue = value == null ? label + " rating unavailable"
            : label + " " + (source === "rotten_tomatoes" ? value + "%" : value + "/" + scale);
          const href = rating && safeLink(rating.source_url);
          const content = <>
            <span className={"discover-source source-" + source} aria-hidden="true">
              {source === "rotten_tomatoes" && <svg viewBox="0 0 20 20" className="tomato-mark">
                <path fill="#df443b" d="M10 5C1 1 0 16 7 18c2 .7 4 .7 6 0 7-2 6-17-3-13Z" />
                <path fill="#248356" d="m10 7-5-3 4 .2L11 1l.3 3.3L16 4l-4 3-.5-2Z" />
              </svg>}
              <span>{short}</span>
            </span>
            <strong aria-hidden="true">{visibleValue}</strong>
          </>;
          return href ? <a key={source} className="discover-rating" href={href}
            target="_blank" rel="noreferrer" aria-label={accessibleValue}>{content}</a>
            : <span key={source} role="img" className={"discover-rating" + (!rating ? " unavailable" : "")}
              aria-label={accessibleValue}>{content}</span>;
        })}
      </div>
    </article>
  );
}

export default function DiscoverGrid({ items }: { items: Title[] }) {
  const [datasetTitles, setDatasetTitles] = useState<Record<string, true>>({});
  const reportDataset = useCallback<DatasetUsage>((key, used) => {
    setDatasetTitles(previous => {
      if (Boolean(previous[key]) === used) return previous;
      if (used) return { ...previous, [key]: true };
      const next = { ...previous };
      delete next[key];
      return next;
    });
  }, []);
  const creditNeeded = items.some(title => datasetTitles[titlePath(title.ref)]);
  return <>
    <div className="discover-grid">
      {items.map(title => <DiscoverCard key={titlePath(title.ref)} title={title} reportDataset={reportDataset} />)}
    </div>
    {creditNeeded && <p className="discover-attribution">
      Information courtesy of IMDb (https://www.imdb.com). Used with permission.
    </p>}
  </>;
}
