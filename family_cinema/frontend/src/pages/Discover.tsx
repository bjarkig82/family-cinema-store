import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useResource } from "../api/useResource";
import { type Catalogue, type Kind, type ReceiverSelection } from "../types";
import DiscoverGrid from "../components/DiscoverGrid";
import { ContinueWatching } from "../components/WatchHistoryEntries";
import "./discover.css";
import AgeFilter from "../components/AgeFilter";
import {
  Credit,
  Empty,
  Heading,
  Icon,
  Loading,
  Notice,
} from "../components/ui";

const commonGenres: [number, string][] = [
  [16, "Animation"],
  [35, "Comedy"],
  [80, "Crime"],
  [99, "Documentary"],
  [18, "Drama"],
  [10751, "Family"],
  [9648, "Mystery"],
  [37, "Western"],
];
const genres: { [K in Kind]: [number, string][] } = {
  movie: [
    [28, "Action"],
    [12, "Adventure"],
    [14, "Fantasy"],
    [36, "History"],
    [27, "Horror"],
    [10402, "Music"],
    [10749, "Romance"],
    [878, "Science fiction"],
    [10770, "TV movie"],
    [53, "Thriller"],
    [10752, "War"],
  ],
  tv: [
    [10759, "Action & adventure"],
    [10762, "Kids"],
    [10763, "News"],
    [10764, "Reality"],
    [10765, "Sci-fi & fantasy"],
    [10766, "Soap"],
    [10767, "Talk"],
    [10768, "War & politics"],
  ],
};
const initial = {
  q: "",
  genre: "",
  year: "",
  age: "",
  score: "",
  source: "imdb",
  sort: "popularity.desc",
};
export default function Discover({ configured, ageFilterAvailable = false, preferred }: {
  configured?: boolean;
  ageFilterAvailable?: boolean;
  preferred?: ReceiverSelection | null;
}) {
  const [kind, setKind] = useState<Kind>("movie");
  const [filters, setFilters] = useState(initial);
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const change = (key: keyof typeof initial, value: string) => {
    setFilters((old) => ({
      ...old,
      [key]: value,
      ...(key === "source" ? { score: "" } : {}),
    }));
    setPage(1);
  };
  useEffect(() => {
    const timer = setTimeout(() => {
      setFilters((old) => (old.q === search ? old : { ...old, q: search }));
      setPage(1);
    }, 250);
    return () => clearTimeout(timer);
  }, [search]);
  const query = new URLSearchParams({
    kind,
    page: String(page),
    sort: filters.sort,
  });
  for (const [key, value] of Object.entries({
    q: filters.q.trim(),
    genre: filters.genre,
    from_year: filters.year,
    to_year: filters.year,
    max_age: ageFilterAvailable ? filters.age : "",
    min_rating: filters.score,
    rating_source: filters.source,
  }))
    if (value) query.set(key, value);
  const invalidYear = !!filters.year && !/^[1-9]\d{3}$/.test(filters.year);
  const invalidScore =
    !!filters.score &&
    (Number(filters.score) < 0 ||
      Number(filters.score) > (filters.source === "imdb" ? 10 : 100));
  const validation = invalidYear
    ? "Enter a four-digit year."
    : invalidScore
      ? "Enter a score within the selected source’s scale."
      : "";
  const list = useResource<Catalogue>(
    configured === true && !validation ? "catalogue?" + query : null,
  );
  const title = filters.q
    ? "Search results"
    : filters.sort.startsWith("release_date")
      ? "By release date"
      : filters.sort === "popularity.desc"
        ? "Popular now"
        : "Browse titles";
  return (
    <section className="discover-page">
      <div className="discover-header">
      <Heading
        title="Discover"
        sub="Find something great for family movie night"
      />
      <div className="search-field">
        <Icon name="search" />
        <input
          type="search"
          aria-label="Search titles"
          placeholder="Search movies and TV shows…"
          maxLength={200}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      </div>
      {!search.trim() && <ContinueWatching preferred={preferred} />}
      <div className="browse-toolbar">
        <div className="segmented">
          {(["movie", "tv"] as const).map((k) => (
            <button
              className={k === kind ? "primary" : ""}
              key={k}
              aria-pressed={k === kind}
              onClick={() => {
                setKind(k);
                change("genre", "");
              }}
            >
              <Icon name={k === "movie" ? "film" : "tv"} />
              {k === "movie" ? "Movies" : "TV Shows"}
            </button>
          ))}
        </div>
        <div className="filters">
          <label>
            Genre
            <select
              value={filters.genre}
              onChange={(e) => change("genre", e.target.value)}
            >
              <option value="">All genres</option>
              {[...commonGenres, ...genres[kind]]
                .sort((a, b) => a[1].localeCompare(b[1]))
                .map(([id, name]) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ))}
            </select>
          </label>
          <AgeFilter available={ageFilterAvailable} value={filters.age} onChange={(v) => change("age", v)} />
          <label>
            Sort
            <select
              value={filters.sort}
              onChange={(e) => change("sort", e.target.value)}
            >
              <option value="popularity.desc">Popular</option>
              <option value="release_date.desc">Newest first</option>
              <option value="release_date.asc">Oldest first</option>
              <option value="vote_average.desc">TMDB score</option>
            </select>
          </label>
        </div>
      <details className="more-filters">
        <summary>
          <Icon name="sliders" />
          More filters
        </summary>
        <div className="form-fields">
          <label>
            Year
            <input
              type="number"
              min="1000"
              max="9999"
              placeholder="Any year"
              value={filters.year}
              onChange={(e) => change("year", e.target.value)}
            />
          </label>
          <label>
            Score source
            <select
              value={filters.source}
              onChange={(e) => change("source", e.target.value)}
            >
              <option value="imdb">IMDb</option>
              <option value="rotten_tomatoes_critic">RT critics</option>
              <option value="rotten_tomatoes_audience">RT audience</option>
            </select>
          </label>
          <label>
            Minimum score
            <input
              type="number"
              min="0"
              max={filters.source === "imdb" ? 10 : 100}
              step="0.1"
              placeholder="Any score"
              value={filters.score}
              onChange={(e) => change("score", e.target.value)}
            />
          </label>
          <button
            onClick={() => {
              setSearch("");
              setFilters(initial);
              setPage(1);
            }}
          >
            Clear filters
          </button>
        </div>
      </details>
      </div>
      <h2 className="section-heading">
        <Icon name="trend" />
        {title}
      </h2>
      {configured === false ? (
        <Empty icon="film" title="Connect your catalogue">
          Add a TMDB credential in <Link to="/settings">Settings</Link> to
          browse movies and series.
        </Empty>
      ) : null}
      {(configured === undefined || list.loading) && (
        <Loading label="Loading catalogue…" />
      )}
      <Notice message={validation} />
      <Notice message={list.error} retry={list.reload} />
      {list.data && (
        <>
          {list.data.items.length ? (
            <DiscoverGrid items={list.data.items} />
          ) : (
            <Empty icon="search" title="No matching titles">
              Try a different search or adjust your filters.
            </Empty>
          )}
          {list.data.limitations.map((note) => (
            <p className="hint" key={note}>
              {note}
            </p>
          ))}
          {(list.data.total_pages > 1 || page > 1) && (
            <div className="pagination">
              <button disabled={page === 1} onClick={() => setPage(page - 1)}>
                Previous
              </button>
              <span>
                Page {page} of {list.data.total_pages}
              </span>
              <button
                disabled={page >= Math.min(500, list.data.total_pages)}
                onClick={() => setPage(page + 1)}
              >
                Next
              </button>
            </div>
          )}
          <Credit source={list.data.attribution} />
        </>
      )}
    </section>
  );
}
