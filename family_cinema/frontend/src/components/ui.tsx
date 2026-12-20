import { Component, createContext, useContext, type ReactNode } from "react";
import type { Attribution, ReceiverSelection } from "../types";

const shapes = {
  cinema:
    "M3 9h18v12H3z M3 9 2 5l18-4 1 4z M6 4l3 3 M13 2.8l3 3 M10 12l5 3-5 3z",
  discover: "M12 2a10 10 0 1 1 0 20 10 10 0 0 1 0-20z M16.5 7.5l-3 6-6 3 3-6z",
  watchlist: "M6 3h12v18l-6-4-6 4z",
  history: "M12 7v5l3 2 M3 11a9 9 0 1 1 2 7 M3 5v6h6",
  library: "M5 4h14l3 10v6H2v-6z M2 14h20 M10 17h4",
  downloads: "M12 2v13m-5-5 5 5 5-5 M3 15v6h18v-6",
  settings:
    "M10 2h4l1 3 3-1 2 3-2 3 3 1v3l-3 1 1 3-3 2-3-2-1 3H9l-1-3-3 1-2-3 2-3-3-1v-3l3-1-1-3 3-2 3 1z M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z",
  search: "M10 3a7 7 0 1 1 0 14 7 7 0 0 1 0-14z M15 15l6 6",
  tv: "M2 4h20v13H2z M8 21h8 M12 17v4",
  film: "M2 4h20v16H2z M6 4v16 M18 4v16 M2 9h4m-4 6h4m12-6h4m-4 6h4",
  trend: "M3 17l6-6 4 4 8-9 M15 6h6v6",
  back: "M20 12H4m7-7-7 7 7 7",
  shield: "M12 2 3 6v6c0 5 5 8 9 10 4-2 9-5 9-10V6z",
  cast: "M2 8V4h20v15h-7 M2 13a8 8 0 0 1 8 8 M2 17a4 4 0 0 1 4 4 M2 21h.01",
  disk: "M3 6c0-5 18-5 18 0s-18 5-18 0z M3 6v12c0 5 18 5 18 0V6 M3 12c0 5 18 5 18 0",
  warning: "M12 3 1 21h22z M12 9v5m0 3v.5",
  trash: "M4 6h16m-13 0 1 15h8l1-15 M9 6V3h6v3",
  external: "M13 3h8v8m0-8L10 14 M10 5H3v16h16v-7",
  check: "m4 12 5 5L20 6",
  sliders: "M3 6h8m4 0h6M3 12h2m4 0h12M3 18h12m4 0h2 M11 3v6M5 9v6m10 0v6",
  home: "m2 11 10-9 10 9 M5 10v11h14V10 M10 21v-7h4v7",
};
export type IconName = keyof typeof shapes;
export function Icon({ name }: { name: IconName }) {
  return (
    <svg
      className="icon"
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.65"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={shapes[name]} />
    </svg>
  );
}
export function Heading({
  title,
  sub,
  icon,
  id,
}: {
  title: string;
  sub?: string;
  icon?: IconName;
  id?: string;
}) {
  return (
    <header className="heading">
      <h1 id={id}>
        {icon && <Icon name={icon} />} {title}
      </h1>
      {sub && <p>{sub}</p>}
    </header>
  );
}
export function Notice({
  message,
  retry,
}: {
  message?: string;
  retry?: () => void;
}) {
  return message ? (
    <div role="alert" className="notice">
      <span>{message}</span>
      {retry && (
        <button type="button" onClick={retry}>
          Try again
        </button>
      )}
    </div>
  ) : null;
}
export function Empty({
  icon,
  title,
  children,
}: {
  icon: IconName;
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty">
      <Icon name={icon} />
      <h3>{title}</h3>
      {children && <p>{children}</p>}
    </div>
  );
}
export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <p role="status" className="loading">
      {label}
    </p>
  );
}
export function safeLink(value?: string | null) {
  if (!value) return;
  try {
    const url = new URL(value);
    const searchTitle = url.searchParams.get("search");
    const rottenTomatoesSearch =
      url.hostname === "www.rottentomatoes.com" &&
      url.pathname === "/search" &&
      [...url.searchParams].length === 1 &&
      !!searchTitle &&
      searchTitle.length <= 200;
    if (url.hostname === "screenwiseapp.com" && !/^\/media\/[a-z0-9][a-z0-9-]{0,199}$/.test(url.pathname))
      return;
    if (
      url.protocol === "https:" &&
      !url.username &&
      !url.password &&
      !url.port &&
      !url.hash &&
      (!url.search || /^\?locale=[A-Z]{2}$/.test(url.search) || rottenTomatoesSearch) &&
      [
        "www.themoviedb.org",
        "www.justwatch.com",
        "www.imdb.com",
        "www.omdbapi.com",
        "www.metacritic.com",
        "www.rottentomatoes.com",
        "www.commonsensemedia.org",
        "screenwiseapp.com",
      ].includes(url.hostname)
    )
      return url.href;
  } catch {
    /* Ignore invalid provider links. */
  }
}
export function External({
  href,
  children,
  className,
}: {
  href?: string | null;
  children: ReactNode;
  className?: string;
}) {
  const link = safeLink(href);
  return link ? (
    <a href={link} target="_blank" rel="noreferrer" className={className}>
      {children}
    </a>
  ) : (
    <>{children}</>
  );
}
export function Credit({ source }: { source?: Attribution | null }) {
  return source ? (
    <p className="credit">
      <External href={source.source_url}>
        {source.provider.toUpperCase()}
      </External>{" "}
      · {source.notice}
    </p>
  ) : null;
}
export const bytes = (n: number) => {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1000 && i < 4) {
    n /= 1000;
    i++;
  }
  return (
    n.toLocaleString(undefined, { maximumFractionDigits: 1 }) + " " + units[i]
  );
};
export const human = (s: string) => s.replaceAll("_", " ");
export function dateTime(value: string) {
  return new Date(
    /T.*(?:Z|[+-]\d\d:\d\d)$/.test(value) || !value.includes("T")
      ? value
      : value + "Z",
  ).toLocaleString();
}
export function time(value: number | null) {
  if (value === null || !Number.isFinite(value)) return "—";
  const total = Math.max(0, Math.floor(value));
  const minutes = Math.floor(total / 60);
  const seconds = String(total % 60).padStart(2, "0");
  return minutes < 60 ? minutes + ":" + seconds :
    Math.floor(minutes / 60) + ":" + String(minutes % 60).padStart(2, "0") + ":" + seconds;
}

export const ProfileContext = createContext({ isAdmin: false });

/** The Cast TV this profile last used in this browser, and how to record the next one. */
export const TvMemoryContext = createContext<{
  lastTv: ReceiverSelection | null;
  remember: (tv: ReceiverSelection) => void;
  /** The Flixtor subtitle label last cast with; null means Off. */
  lastSubtitles: string | null;
  rememberSubtitles: (label: string | null) => void;
}>({ lastTv: null, remember: () => {}, lastSubtitles: null, rememberSubtitles: () => {} });

export function useTvMemory() {
  return useContext(TvMemoryContext);
}

/** The first candidate that is listed and free to take a cast; never a busy or offline TV. */
export function startingTv<T extends ReceiverSelection & { state: string }>(
  devices: readonly T[] | undefined,
  candidates: readonly (ReceiverSelection | null | undefined)[],
) {
  for (const candidate of candidates) {
    const device = candidate && devices?.find(d =>
      d.entity_id === candidate.entity_id && d.registry_id === candidate.registry_id);
    if (device && ["idle", "off", "on"].includes(device.state)) return device;
  }
}

export function useIsAdmin() {
  return useContext(ProfileContext).isAdmin;
}

/** Setup guidance only an administrator can act on; everyone else is told who can. */
export function AdminHint({ children, viewer = "Ask a household admin to set this up." }: {
  children: ReactNode;
  viewer?: ReactNode;
}) {
  return <>{useIsAdmin() ? children : viewer}</>;
}

export class ErrorBoundary extends Component<
  { fallback: ReactNode; children: ReactNode; resetKey?: string }, { failed: boolean }
> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidUpdate(previous: { resetKey?: string }) {
    // Any navigation, even back to the same route, gets a fresh attempt.
    if (this.state.failed && previous.resetKey !== this.props.resetKey) this.setState({ failed: false });
  }

  componentDidCatch(error: unknown) {
    // Only the message: render errors can carry profile or title data in their props.
    console.error("Family Cinema could not show this view:", error instanceof Error ? error.message : "unknown error");
  }

  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

/** Keep in step with the backend's Supervisor check and DOCS.md. */
export const MINIMUM_SUPERVISOR = "2026.11.0";
