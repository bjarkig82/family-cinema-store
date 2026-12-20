import { useCallback, useEffect, useId, useRef, useState, type ReactNode, type Ref } from "react";
import { errorText, send } from "../api/client";
import { useResource } from "../api/useResource";
import { BrowseTitleLink, useRestoreBrowsePosition } from "../browseHistory";
import { type Catalogue, type Kind, type Title, titlePath } from "../types";
import { RatingScores } from "./DiscoverGrid";
import { Artwork, isTmdbImage } from "./PosterCard";
import { Credit, Icon, Notice } from "./ui";
import "./discover-rows.css";

export type RowPreset = { label: string; sort: string; genres: number[]; fromYear: string };
/** Household limits that scope every row: the catalogue's max_certification and max_age. */
export type RowLimits = Record<string, string>;

const genreRow = (label: string, id: number): RowPreset => ({ label, sort: "", genres: [id], fromYear: "" });

export function rowPresets(kind: Kind, year: number): RowPreset[] {
  return [
    { label: "Popular now", sort: "", genres: [], fromYear: "" },
    { label: "New this year", sort: "", genres: [], fromYear: String(year) },
    { label: "Top rated", sort: "vote_average.desc", genres: [], fromYear: "" },
    ...(kind === "movie"
      ? [genreRow("Family", 10751), genreRow("Animation", 16), genreRow("Comedy", 35),
        genreRow("Adventure", 12), genreRow("Documentary", 99)]
      : [genreRow("Kids", 10762), genreRow("Animation", 16), genreRow("Comedy", 35),
        genreRow("Action & adventure", 10759), genreRow("Documentary", 99)]),
  ];
}

function rowPath(kind: Kind, preset: RowPreset, limits: RowLimits) {
  const query = new URLSearchParams({ kind, page: "1", sort: preset.sort || "popularity.desc" });
  if (preset.fromYear) query.set("from_year", preset.fromYear);
  for (const genre of preset.genres) query.append("genres", String(genre));
  for (const [key, value] of Object.entries(limits)) if (value) query.set(key, value);
  return "catalogue?" + query;
}

/** True once the element is near the viewport; always true where IntersectionObserver is missing. */
function useNearViewport<T extends Element>() {
  const ref = useRef<T>(null);
  const [near, setNear] = useState(() => typeof IntersectionObserver === "undefined");
  useEffect(() => {
    const element = ref.current;
    if (near || !element) return;
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) setNear(true);
    }, { rootMargin: "600px 0px" });
    observer.observe(element);
    return () => observer.disconnect();
  }, [near]);
  return [ref, near] as const;
}

function Hero({ title, onArtworkError }: { title: Title; onArtworkError: () => void }) {
  const key = titlePath(title.ref);
  const watchlist = useResource<Title[]>("watchlist");
  const [busy, setBusy] = useState(false);
  const [added, setAdded] = useState(false);
  const [error, setError] = useState("");
  const saved = added || watchlist.data?.some(item => titlePath(item.ref) === key);
  async function add() {
    setBusy(true);
    setError("");
    try {
      await send("watchlist/" + key, "PUT");
      setAdded(true);
      watchlist.reload();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="discover-hero" aria-label="Featured title">
      <img className="discover-hero-art" alt="" src={title.backdrop_url!} referrerPolicy="no-referrer"
        onError={onArtworkError} />
      <div className="discover-hero-body">
        <h2>{title.title}</h2>
        {title.year && <p className="discover-hero-meta">{title.year}</p>}
        {title.overview && <p className="discover-hero-overview">{title.overview}</p>}
        <div className="discover-hero-actions">
          <BrowseTitleLink to={"/title/" + key} item={"hero:" + key} className="discover-hero-details">
            Details
          </BrowseTitleLink>
          <button type="button" disabled={busy || saved} onClick={add}>
            <Icon name={saved ? "check" : "watchlist"} />
            {saved ? "On watchlist" : "Add to watchlist"}
          </button>
        </div>
        <Notice message={error} />
      </div>
    </section>
  );
}

/** A poster in a row that grows on hover or focus and shows `preview` over its lower edge. */
export function RowCard({ to, item, label, name, art, preview, className = "" }: {
  to: string;
  /** The browse-history key that Back uses to restore focus. */
  item: string;
  label: string;
  name: string;
  art: ReactNode;
  preview?: ReactNode;
  className?: string;
}) {
  const [active, setActive] = useState(false);
  return (
    <li className={["row-card", className, active ? "active" : ""].filter(Boolean).join(" ")}
      onMouseEnter={() => setActive(true)} onMouseLeave={() => setActive(false)}
      onFocus={() => setActive(true)}
      onBlur={event => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setActive(false);
      }}>
      <BrowseTitleLink to={to} item={item} className="row-card-link" aria-label={label}>
        {art}
        <span className="row-card-title">{name}</span>
      </BrowseTitleLink>
      {active && preview && <div className="row-card-preview">{preview}</div>}
    </li>
  );
}

function TitleRowCard({ title, row }: { title: Title; row: string }) {
  const key = titlePath(title.ref);
  return (
    <RowCard to={"/title/" + key} item={row + ":" + key} name={title.title}
      label={title.title + (title.year ? " (" + title.year + ")" : "")}
      art={<Artwork title={title} portrait />}
      preview={<>
        {title.year && <span className="discover-year">{title.year}</span>}
        <RatingScores title={title} />
      </>} />
  );
}

type RowResource = { data?: Catalogue; error?: string; loading: boolean; reload: () => void };

/** A sideways strip of row cards, with arrows that hide at either end. */
export function RowStrip({ label, count, busy = false, children }: {
  label: string;
  /** How many cards the strip holds, so the arrows re-measure when it changes. */
  count: number;
  busy?: boolean;
  children: ReactNode;
}) {
  const strip = useRef<HTMLUListElement>(null);
  const [edges, setEdges] = useState({ start: true, end: false });
  const measure = useCallback(() => {
    const element = strip.current;
    if (!element) return;
    const start = element.scrollLeft <= 1;
    const end = element.scrollLeft + element.clientWidth >= element.scrollWidth - 1;
    setEdges(old => old.start === start && old.end === end ? old : { start, end });
  }, []);
  useEffect(() => {
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [measure, count]);
  const scroll = (direction: number) => {
    const element = strip.current;
    element?.scrollBy?.({ left: direction * element.clientWidth * 0.9, behavior: "smooth" });
  };
  return (
    <div className="discover-row-viewport">
      <button type="button" className="row-arrow previous" aria-label={"Scroll " + label + " back"}
        hidden={edges.start} onClick={() => scroll(-1)}>‹</button>
      <ul className="discover-row-strip" ref={strip} aria-busy={busy} onScroll={measure}>
        {children}
      </ul>
      <button type="button" className="row-arrow next" aria-label={"Scroll " + label + " forward"}
        hidden={edges.end} onClick={() => scroll(1)}>›</button>
    </div>
  );
}

function Row({ preset, resource, onSeeAll, onSettled, rowRef }: {
  preset: RowPreset;
  resource: RowResource;
  onSeeAll: (preset: RowPreset) => void;
  onSettled: (label: string, settled: boolean) => void;
  rowRef?: Ref<HTMLElement>;
}) {
  const heading = useId();
  const settled = !resource.loading;
  const { label } = preset;
  useEffect(() => onSettled(label, settled), [label, settled, onSettled]);
  const items = resource.data?.items ?? [];
  if (resource.data && !items.length) return null;
  return (
    <section className="discover-row" aria-labelledby={heading} ref={rowRef}>
      <div className="discover-row-head">
        <h2 id={heading}>{label}</h2>
        <button type="button" className="quiet" aria-label={"See all " + label} onClick={() => onSeeAll(preset)}>
          See all
        </button>
      </div>
      <Notice message={resource.error} retry={resource.reload} />
      {!resource.error && (
        <RowStrip label={label} count={items.length} busy={resource.loading}>
          {resource.data
            ? items.map(title => <TitleRowCard key={titlePath(title.ref)} title={title} row={label} />)
            : Array.from({ length: 7 }, (_, index) => <li key={index} className="row-card placeholder" aria-hidden="true" />)}
        </RowStrip>
      )}
    </section>
  );
}

function LazyRow({ kind, preset, limits, seen, onSeen, ...props }: {
  kind: Kind;
  preset: RowPreset;
  limits: RowLimits;
  seen: boolean;
  onSeen: (label: string) => void;
  onSeeAll: (preset: RowPreset) => void;
  onSettled: (label: string, settled: boolean) => void;
}) {
  const [ref, near] = useNearViewport<HTMLElement>();
  const active = seen || near;
  useEffect(() => {
    if (near && !seen) onSeen(preset.label);
  }, [near, seen, onSeen, preset.label]);
  const resource = useResource<Catalogue>(active ? rowPath(kind, preset, limits) : null);
  return <Row preset={preset} resource={resource} rowRef={ref} {...props} />;
}

/**
 * The Netflix-style browse view: a featured title, then rows that load as they near the viewport.
 * `seen` lists rows already loaded in this history entry, so Back reloads them before restoring focus.
 */
export default function DiscoverRows({ kind, limits, seen, onSeen, onSeeAll, toolbar, leading, ready }: {
  kind: Kind;
  limits: RowLimits;
  seen: string[];
  onSeen: (label: string) => void;
  onSeeAll: (preset: RowPreset) => void;
  toolbar: ReactNode;
  leading?: ReactNode;
  ready: boolean;
}) {
  const [popular, ...rest] = rowPresets(kind, new Date().getFullYear());
  const featured = useResource<Catalogue>(rowPath(kind, popular, limits));
  const [brokenArt, setBrokenArt] = useState<string[]>([]);
  const hero = featured.data?.items.find(title =>
    isTmdbImage(title.backdrop_url) && !brokenArt.includes(title.backdrop_url));
  const [settled, setSettled] = useState<Record<string, boolean>>({});
  const onSettled = useCallback((label: string, value: boolean) => {
    setSettled(old => old[label] === value ? old : { ...old, [label]: value });
  }, []);
  useRestoreBrowsePosition(ready && !featured.loading &&
    rest.every(preset => !seen.includes(preset.label) || settled[preset.label]));
  return (
    <>
      {hero && <Hero key={titlePath(hero.ref)} title={hero}
        onArtworkError={() => setBrokenArt(old => [...old, hero.backdrop_url!])} />}
      {toolbar}
      <div className="discover-rows">
        {leading}
        <Row preset={popular} resource={featured} onSeeAll={onSeeAll} onSettled={onSettled} />
        {rest.map(preset => (
          <LazyRow key={kind + ":" + preset.label} kind={kind} preset={preset} limits={limits}
            seen={seen.includes(preset.label)} onSeen={onSeen} onSeeAll={onSeeAll} onSettled={onSettled} />
        ))}
      </div>
      <Credit source={featured.data?.attribution} />
    </>
  );
}
