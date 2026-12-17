import type { Rating } from "../types";
import { dateTime, External } from "./ui";

const labels: Record<string, string> = {
  imdb: "IMDb",
  rotten_tomatoes: "RT critics",
  metacritic: "Metacritic",
  tmdb: "TMDB",
  omdb: "OMDb",
};

function displayValue(rating: Rating) {
  if (rating.kind === "classification") return rating.certification ?? null;
  if (rating.value === null || rating.scale === null) return null;
  if (rating.source === "rotten_tomatoes") return rating.value + "%";
  return rating.value + "/" + rating.scale;
}

export default function RatingBadges({
  ratings,
  compact = false,
  emptyText,
}: {
  ratings?: Rating[];
  compact?: boolean;
  emptyText?: string;
}) {
  const scores = (ratings ?? []).flatMap((rating) => {
    if (rating.status !== "known" || rating.kind === "age_guidance") return [];
    const value = displayValue(rating);
    const name = rating.kind === "audience" ? "RT audience" : labels[rating.source];
    if (value === null || !name) return [];
    const label = rating.region ? `${name} (${rating.region})` : name;
    return [{ rating, value, label }];
  });
  if (scores.length === 0) return emptyText ? <p className="hint">{emptyText}</p> : null;

  return (
    <div className={compact ? "badges" : "rating-list"}>
      {scores.map(({ rating, value, label }) => (
        <div className="rating" key={rating.source + ":" + rating.kind}>
          <External href={rating.source_url} className="rating-link">
            <span className="rating-name">{label}</span>{" "}
            <strong>{value}</strong>
          </External>
          {rating.provenance === "imdb_dataset" ? (
            <small className="dataset-credit">
              IMDb dataset{rating.count != null && " · " + rating.count.toLocaleString() + " votes"}
              {rating.stale && " · Stale"}
              {rating.fetched_at && <> · <time dateTime={rating.fetched_at}>{dateTime(rating.fetched_at)}</time></>}
            </small>
          ) : !compact && rating.kind !== "classification" && (
            <small>
              {rating.attribution}
              {rating.count != null &&
                " · " + rating.count.toLocaleString() + " " +
                (rating.kind === "critic" ? "reviews" : "votes")}
            </small>
          )}
        </div>
      ))}
      {scores.some(({rating}) => rating.provenance === "imdb_dataset") && (
        <small className="imdb-attribution">Information courtesy of IMDb (https://www.imdb.com). Used with permission.</small>
      )}
    </div>
  );
}
