import { useState, type ReactNode } from "react";
import { BrowseTitleLink } from "../browseHistory";
import { type Rating, type Title, titlePath } from "../types";
import { useResource } from "../api/useResource";
import RatingBadges from "./RatingBadges";
import { Icon } from "./ui";
export function isTmdbImage(url?: string | null): url is string {
  return !!url && /^https:\/\/image\.tmdb\.org\/t\/p\/(w500|w780)\/[\w-]+\.[A-Za-z0-9]+$/.test(url);
}
export function Artwork({
  title,
  large = false,
  portrait = false,
}: {
  title: Title;
  large?: boolean;
  portrait?: boolean;
}) {
  const options = (
    large || portrait
      ? [title.poster_url, title.backdrop_url]
      : [title.backdrop_url, title.poster_url]
  ).filter(isTmdbImage);
  const [failed, setFailed] = useState<string[]>([]);
  const src = options.find((url) => !failed.includes(url));
  return (
    <div className={"artwork" + (large ? " large" : "")}>
      {src ? (
        <img
          alt=""
          loading={large ? "eager" : "lazy"}
          referrerPolicy="no-referrer"
          src={src}
          onError={() => setFailed((old) => [...old, src])}
        />
      ) : (
        <div className="missing-art">
          <Icon name="film" />
          <span>Artwork unavailable</span>
        </div>
      )}
    </div>
  );
}
export default function PosterCard({
  title,
  children,
}: {
  title: Title;
  children?: ReactNode;
}) {
  const path = titlePath(title.ref);
  const ratings = useResource<Rating[]>("titles/" + path + "/ratings");
  return (
    <article className="poster">
      <BrowseTitleLink
        to={"/title/" + path}
        aria-label={title.title + (title.year ? " (" + title.year + ")" : "")}
      >
        <Artwork title={title} />
        <div className="poster-title">
          <h3>{title.title}</h3>
          <span>{title.year}</span>
        </div>
      </BrowseTitleLink>
      <RatingBadges compact ratings={ratings.data} />
      {children}
    </article>
  );
}
