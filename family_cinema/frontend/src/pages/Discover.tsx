import { useEffect } from "react";
import { Link } from "react-router-dom";
import { useDiscoverAvailability } from "../api/useDiscoverAvailability";
import { useResource } from "../api/useResource";
import { useBrowseState, useRestoreBrowsePosition } from "../browseHistory";
import { refKey, type Catalogue, type CertificationOptions, type Kind, type LanguageOption, type ReceiverSelection, type WatchHistoryPage } from "../types";
import DiscoverGrid from "../components/DiscoverGrid";
import DiscoverRows, { rowPresets, type RowPreset } from "../components/DiscoverRows";
import { ContinueWatching } from "../components/WatchHistoryEntries";
import "./discover.css";
import AgeFilter from "../components/AgeFilter";
import {
  AdminHint,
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
  genres: [] as number[],
  fromYear: "",
  toYear: "",
  language: "",
  runtime: "",
  certification: "",
  age: "",
  score: "",
  source: "imdb",
  sort: "",
  availableToWatch: false,
  includePaid: false,
};

function DiscoverResults({ items, next, availableToWatch, includePaid }: {
  items: Catalogue["items"];
  next: boolean;
  availableToWatch: boolean;
  includePaid: boolean;
}) {
  const availability = useDiscoverAvailability(items.map(item => item.ref), availableToWatch);
  const matches = new Map(availability.results?.items.map(item => [refKey(item.ref), item]));
  const noSources = availability.results?.configured === false;
  const visible = !availableToWatch || (availability.checking && !availability.results)
    ? items
    : items.filter(({ ref }) => {
        const result = matches.get(refKey(ref));
        return result && (noSources || result.included || (includePaid && result.paid) || result.checking);
      });
  const incomplete = availability.results?.items.some(item =>
    item.unverified && !item.checking && !item.included && !(includePaid && item.paid));

  return (
    <>
      {availableToWatch && items.length > 0 && (
        <div className="discover-availability-status">
          <button type="button" disabled={availability.checking} onClick={availability.refresh}>
            Refresh availability
          </button>
          {availability.checking && <Loading label="Checking availability…" />}
          {noSources && <p className="hint"><AdminHint viewer="No streaming provider is set up yet, so availability can't be checked. Ask a household admin to set one up.">
            Set up a streaming provider in <Link to="/settings">Settings</Link> to filter by availability.</AdminHint></p>}
          {availability.failed && <Notice message="Availability could not be checked. Try refreshing availability." />}
          {!availability.failed && incomplete && <p className="hint">Some titles could not be verified.</p>}
        </div>
      )}
      {visible.length ? <DiscoverGrid items={visible} /> : (
        <Empty icon="search" title="No matching titles">
          {next ? "No matches on this page. Try the next page or adjust your filters."
            : "Try a different search or adjust your filters."}
        </Empty>
      )}
      <Credit source={availability.results?.attribution} />
    </>
  );
}
export default function Discover({ configured, ageFilterAvailable = false, preferred }: {
  configured?: boolean;
  ageFilterAvailable?: boolean;
  preferred?: ReceiverSelection | null;
}) {
  const [{ kind, filters, search, page, moreFiltersOpen, loadLanguages, seeAll, filtersOpen, seenRows }, setBrowse] =
    useBrowseState({
      kind: "movie" as Kind, filters: initial, search: "", page: 1, moreFiltersOpen: false, loadLanguages: false,
      seeAll: "", filtersOpen: false, seenRows: [] as string[],
    });
  const change = (values: Partial<typeof initial>) => {
    setBrowse(old => ({ ...old, filters: { ...old.filters, ...values }, page: 1 }));
  };
  const textQuery = search.trim();
  useEffect(() => {
    if (filters.q === textQuery) return;
    const timer = setTimeout(() => {
      setBrowse(old => ({ ...old, filters: { ...old.filters, q: textQuery }, page: 1 }));
    }, 250);
    return () => clearTimeout(timer);
  }, [filters.q, setBrowse, textQuery]);
  const continueWatching = useResource<WatchHistoryPage>(textQuery ? null : "progress/history?status=partial&limit=6");
  const certifications = useResource<CertificationOptions>(configured ? "catalogue/certifications?kind=" + kind : null);
  const languages = useResource<LanguageOption[]>(configured && loadLanguages ? "catalogue/languages" : null);
  const choices = [...commonGenres, ...genres[kind]].sort((a, b) => a[1].localeCompare(b[1]));
  const certificationOptions = certifications.data?.options ?? [];
  const region = certifications.data?.region;
  const selectedCertification = certificationOptions.find(({ label }) => label === filters.certification)?.label ?? "";
  const sort = filters.sort || (filters.q ? "" : "popularity.desc");
  const runtime = Number(filters.runtime);
  const query = new URLSearchParams({ kind, page: String(page) });
  for (const [key, value] of Object.entries({
    q: filters.q,
    sort,
    from_year: filters.fromYear,
    to_year: filters.toYear,
    original_language: filters.language,
    max_runtime_minutes: kind === "movie" && filters.runtime ? String(runtime) : "",
    max_certification: selectedCertification,
    max_age: ageFilterAvailable ? filters.age : "",
    min_rating: filters.score,
    rating_source: filters.source,
  }))
    if (value) query.set(key, value);
  for (const genre of filters.genres) query.append("genres", String(genre));
  const invalidYear = [filters.fromYear, filters.toYear].some((year) => year && !/^[1-9]\d{3}$/.test(year));
  const reversedYears = filters.fromYear && filters.toYear && Number(filters.fromYear) > Number(filters.toYear);
  const invalidRuntime = kind === "movie" && filters.runtime &&
    (!Number.isInteger(runtime) || runtime < 1 || runtime > 2147483647);
  const invalidScore =
    !!filters.score &&
    (Number(filters.score) < 0 ||
      Number(filters.score) > (filters.source === "imdb" ? 10 : 100));
  const validation = invalidYear
    ? "Enter four-digit years."
    : reversedYears ? "The start year must be at or before the end year."
    : invalidRuntime ? "Enter a valid runtime in whole minutes."
    : invalidScore ? "Enter a score within the selected source’s scale." : "";
  const waitingForRating = Boolean(filters.certification) && certifications.loading;
  // Rows are the default; search, a row's "See all", or any filter beyond the household limits shows the grid.
  const browsing = !textQuery && !seeAll && !filters.genres.length && !filters.fromYear && !filters.toYear &&
    !filters.language && !filters.runtime && !filters.score && !filters.sort && !filters.availableToWatch;
  const list = useResource<Catalogue>(configured === true && !browsing && !validation && !waitingForRating
    ? "catalogue?" + query : null);
  const ready = !continueWatching.loading && !certifications.loading && (!moreFiltersOpen || !languages.loading);
  useRestoreBrowsePosition(!browsing && !list.loading && ready);
  const openedRow = rowPresets(kind, new Date().getFullYear()).find(preset => preset.label === seeAll);
  const showingRow = openedRow && !textQuery && openedRow.genres.join() === filters.genres.join() &&
    openedRow.fromYear === filters.fromYear && openedRow.sort === filters.sort;
  const openRow = (preset: RowPreset) => setBrowse(old => ({
    ...old, seeAll: preset.label, page: 1,
    filters: { ...old.filters, sort: preset.sort, genres: preset.genres, fromYear: preset.fromYear },
  }));
  const backToBrowse = () => setBrowse(old => ({
    ...old, search: "", seeAll: "", page: 1,
    filters: { ...initial, certification: old.filters.certification, age: old.filters.age },
  }));
  const title = showingRow
    ? openedRow.label
    : filters.q
    ? "Search results"
    : sort.startsWith("release_date")
      ? "By release date"
      : sort === "popularity.desc"
        ? "Popular now"
        : "Browse titles";
  const selectedLanguage = languages.data?.find(({ code }) => code === filters.language)?.name ?? filters.language;
  const activeFilters = [
    ...choices.filter(([id]) => filters.genres.includes(id)).map(([, label]) => label),
    filters.fromYear && filters.toYear ? `${filters.fromYear}–${filters.toYear}`
      : filters.fromYear ? `From ${filters.fromYear}` : filters.toYear ? `Through ${filters.toYear}` : "",
    selectedLanguage,
    kind === "movie" && filters.runtime ? `Up to ${filters.runtime} min` : "",
    selectedCertification ? `${region} · ${selectedCertification} or lower` : "",
    ageFilterAvailable && filters.age ? `Common Sense age ${filters.age} or lower` : "",
    filters.score ? `Minimum ${filters.source === "imdb" ? "IMDb" : filters.source === "rotten_tomatoes_critic" ? "RT critics" : "RT audience"} score ${filters.score}` : "",
    filters.availableToWatch ? "Available to watch" : "",
    filters.availableToWatch && filters.includePaid ? "Rentals and purchases included" : "",
  ].filter(Boolean);
  const rowLimits = {
    max_certification: selectedCertification,
    max_age: ageFilterAvailable ? filters.age : "",
  };
  const continueWatchingRow = !!continueWatching.data?.items.length &&
    <ContinueWatching entries={continueWatching.data.items} preferred={preferred} />;
  const kindSwitch = (
    <div className="segmented">
      {(["movie", "tv"] as const).map((k) => (
        <button
          className={k === kind ? "primary" : ""}
          key={k}
          aria-pressed={k === kind}
          onClick={() => {
            if (k === kind) return;
            setBrowse(old => ({
              ...old, kind: k, page: 1,
              filters: { ...old.filters, genres: [], certification: "", runtime: "" },
            }));
          }}
        >
          <Icon name={k === "movie" ? "film" : "tv"} />
          {k === "movie" ? "Movies" : "TV Shows"}
        </button>
      ))}
    </div>
  );
  const filterControls = (
    <>
      <div className="filters">
        <label>
          Maximum content rating{region ? ` (${region})` : ""}
          <select
            value={selectedCertification}
            disabled={certificationOptions.length === 0}
            onChange={(e) => change({ certification: e.target.value })}
          >
            <option value="">{certifications.loading ? "Loading ratings…" : "Any content rating"}</option>
            {certificationOptions.map(({ label }) => (
              <option key={label} value={label}>{label} or lower</option>
            ))}
          </select>
        </label>
        <AgeFilter available={ageFilterAvailable} value={filters.age} onChange={(age) => change({ age })} />
        <label>
          Sort
          <select
            value={filters.sort || (textQuery ? "" : "popularity.desc")}
            onChange={(e) => change({ sort: e.target.value })}
          >
            {textQuery && <option value="">Relevance</option>}
            <option value="popularity.desc">Popular</option>
            <option value="release_date.desc">Newest first</option>
            <option value="release_date.asc">Oldest first</option>
            <option value="vote_average.desc">TMDB score</option>
          </select>
        </label>
      </div>
      {configured && (
        <div className="discover-availability-controls">
          <label>
            <input
              type="checkbox"
              checked={filters.availableToWatch}
              onChange={e => {
                const availableToWatch = e.target.checked;
                setBrowse(old => ({ ...old, filters: { ...old.filters, availableToWatch } }));
              }}
            />
            Available to watch
          </label>
          {filters.availableToWatch && (
            <label>
              <input
                type="checkbox"
                checked={filters.includePaid}
                onChange={e => {
                  const includePaid = e.target.checked;
                  setBrowse(old => ({ ...old, filters: { ...old.filters, includePaid } }));
                }}
              />
              Include rentals and purchases
            </label>
          )}
        </div>
      )}
      <details className="more-filters" open={moreFiltersOpen} onToggle={e => {
        const open = e.currentTarget.open;
        setBrowse(old => old.moreFiltersOpen === open ? old
          : { ...old, moreFiltersOpen: open, loadLanguages: old.loadLanguages || open });
      }}>
        <summary>
          <Icon name="sliders" />
          More filters
        </summary>
        <div className="form-fields">
          <fieldset className="discover-genres">
            <legend>Genres (match any)</legend>
            <div className="discover-genre-options">
              {choices.map(([id, name]) => (
                <label key={id}>
                  <input
                    type="checkbox"
                    checked={filters.genres.includes(id)}
                    onChange={(e) => change({ genres: e.target.checked
                      ? [...filters.genres, id]
                      : filters.genres.filter((genre) => genre !== id) })}
                  />
                  {name}
                </label>
              ))}
            </div>
          </fieldset>
          <label>
            From year
            <input
              type="number"
              min="1000"
              max="9999"
              value={filters.fromYear}
              onChange={(e) => change({ fromYear: e.target.value })}
            />
          </label>
          <label>
            Through year
            <input
              type="number"
              min="1000"
              max="9999"
              value={filters.toYear}
              onChange={(e) => change({ toYear: e.target.value })}
            />
          </label>
          <label>
            Original language
            <select value={filters.language} disabled={!languages.data?.length}
              onChange={(e) => change({ language: e.target.value })}>
              <option value="">{languages.loading ? "Loading languages…" : "Any language"}</option>
              {languages.data?.map(({ code, name }) => <option key={code} value={code}>{name}</option>)}
            </select>
          </label>
          {languages.error && <Notice message="Original language options could not be loaded." retry={languages.reload} />}
          {kind === "movie" && (
            <label>
              Maximum runtime (minutes)
              <input type="number" min="1" max="2147483647" value={filters.runtime}
                onChange={(e) => change({ runtime: e.target.value })} />
            </label>
          )}
          <label>
            Score source
            <select
              value={filters.source}
              onChange={(e) => change({ source: e.target.value, score: "" })}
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
              onChange={(e) => change({ score: e.target.value })}
            />
          </label>
        </div>
      </details>
    </>
  );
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
            onChange={(e) => {
              const search = e.target.value;
              setBrowse(old => ({ ...old, search }));
            }}
          />
        </div>
      </div>
      {configured && browsing && !waitingForRating && (
        <DiscoverRows kind={kind} limits={rowLimits} seen={seenRows} ready={ready} onSeeAll={openRow}
          onSeen={label => setBrowse(old => old.seenRows.includes(label) ? old
            : { ...old, seenRows: [...old.seenRows, label] })}
          toolbar={
            <div className="browse-toolbar discover-rows-toolbar">
              {kindSwitch}
              <button type="button" aria-expanded={filtersOpen} aria-controls="discover-filters"
                className={filtersOpen ? "active" : ""}
                onClick={() => setBrowse(old => ({ ...old, filtersOpen: !old.filtersOpen }))}>
                <Icon name="sliders" />
                Filters
              </button>
              {filtersOpen && <div className="discover-filter-panel" id="discover-filters">{filterControls}</div>}
            </div>
          }
          leading={continueWatchingRow}
        />
      )}
      {!browsing && continueWatchingRow}
      {!browsing && (
        <div className="browse-toolbar">
          {kindSwitch}
          {filterControls}
        </div>
      )}
      {configured && (!browsing || filtersOpen) && !certifications.loading && certificationOptions.length === 0 && (
        certifications.error
          ? <Notice message="Content rating options could not be loaded." retry={certifications.reload} />
          : region && <p className="hint">Content rating filters are unavailable for {region}.</p>
      )}
      {!browsing && (activeFilters.length > 0 || textQuery || filters.sort) && (
        <div className="discover-active-filters">
          {activeFilters.length > 0 && (
            <ul aria-label="Active filters">
              {activeFilters.map((filter) => <li key={filter}>{filter}</li>)}
            </ul>
          )}
          <button type="button"
            onClick={() => setBrowse(old => ({ ...old, search: "", seeAll: "", filters: initial, page: 1 }))}>
            Clear all
          </button>
        </div>
      )}
      {!browsing && (
        <div className="discover-grid-heading">
          <h2 className="section-heading">
            <Icon name="trend" />
            {title}
          </h2>
          <button type="button" className="quiet" onClick={backToBrowse}>
            <Icon name="back" />
            Back to browse
          </button>
        </div>
      )}
      {configured === false ? (
        <Empty icon="film" title="Connect your catalogue">
          <AdminHint viewer="Ask a household admin to add a TMDB credential so you can browse movies and series.">
            Add a TMDB credential in <Link to="/settings">Settings</Link> to
            browse movies and series.
          </AdminHint>
        </Empty>
      ) : null}
      {(configured === undefined || (configured && waitingForRating) || list.loading) && (
        <Loading label="Loading catalogue…" />
      )}
      <Notice message={validation} />
      <Notice message={list.error} retry={list.reload} />
      {list.data && (
        <>
          <DiscoverResults
            key={query.toString() + ":" + filters.availableToWatch}
            items={list.data.items}
            next={page < Math.min(500, list.data.total_pages)}
            availableToWatch={filters.availableToWatch}
            includePaid={filters.includePaid}
          />
          {list.data.limitations.map((note) => (
            <p className="hint" key={note}>
              {note}
            </p>
          ))}
          {(list.data.total_pages > 1 || page > 1) && (
            <div className="pagination">
              <button disabled={page === 1} onClick={() => setBrowse(old => ({ ...old, page: old.page - 1 }))}>
                Previous
              </button>
              <span>
                Page {page} of {list.data.total_pages}
              </span>
              <button
                disabled={page >= Math.min(500, list.data.total_pages)}
                onClick={() => setBrowse(old => ({ ...old, page: old.page + 1 }))}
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
