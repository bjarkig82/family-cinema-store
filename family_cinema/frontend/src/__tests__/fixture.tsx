import { render, screen, cleanup, fireEvent } from "@testing-library/react";
import { afterEach, vi } from "vitest";
import App from "../App";

export const ref = { kind: "movie" as const, tmdb_id: 42 };
export const movie = {
  ref,
  title: "Test movie",
  year: 2024,
  overview: "A journey.",
  genres: [],
  credits: [],
  seasons: [],
  attribution: {
    provider: "tmdb",
    notice: "TMDB attribution",
    source_url: "https://www.themoviedb.org/",
  },
};
export const item = {
  id: "a".repeat(32),
  ref,
  name: "A movie.mp4",
  size: 8192,
  state: "ready",
  cast_candidate: true,
  cast_reason: "Container eligible",
  protected: false,
  created_at: "2026-12-02",
};
export const receiver = {
  entity_id: "media_player.lounge",
  registry_id: "lounge-registry",
  name: "Lounge TV",
  state: "idle",
  supported_features: 514,
};
export const settings = {
  theme: "auto",
  region: "US",
  preferred_receiver: null,
  retention_kind: "keep",
  retention_days: 30,
  retention_grace_seconds: 86400,
  storage_selection: "family_cinema",
  media_root: "/media/family_cinema",
  storage_warning_pct: 20,
  storage_reserve_pct: 10,
  storage_reserve_bytes: 1000,
  library_cap_bytes: null,
  availability_cache_hours: 24,
  availability_warming_enabled: true,
  availability_warming_interval_minutes: 30,
  completion_threshold: 95,
  provider_keys: { tmdb: true },
};
export type Handler = (path: string, init: RequestInit) => unknown;
export async function openSourceDetails() {
  const summary = await screen.findByText("Viewing options & download sources", {selector: "summary"});
  if (!summary.closest("details")?.open) fireEvent.click(summary);
}
/** Discover opens on browse rows; this opens the full Popular now grid the older tests exercise. */
export async function openDiscoverGrid() {
  // The app boots before Discover renders; allow for a loaded test runner.
  fireEvent.click(await screen.findByRole("button", { name: "See all Popular now" }, { timeout: 3000 }));
  await screen.findByRole("button", { name: "Back to browse" });
}
export function mount(route: string, handler: Handler = () => undefined) {
  window.location.hash = route;
  vi.stubGlobal("matchMedia", () => ({
    matches: true,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
  const calls: { path: string; init: RequestInit }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: URL, init: RequestInit) => {
      const path = url.pathname.split("/api/").pop()! + url.search;
      calls.push({ path, init });
      const routes: Record<string, unknown> = {
        profile: {id: "fixture", is_admin: true},
        settings,
        "settings/age-limits": { roster_available: true, accounts: [] },
        "settings/flixtor": {can_manage: false},
        "settings/plex": {can_manage: false},
        "settings/streaming": {services: [], enabled_services: [], saved_links: [], can_manage: false},
        watchlist: [],
        library: [item],
        receivers: [receiver],
        jobs: [],
        playback: [],
        storage: {
          total: 10000,
          free: 1000,
          managed: 8192,
          warning: true,
          unavailable: false,
          available_roots: ["family_cinema", "disk/family_cinema"],
        },
        "retention/preview": [],
        "titles/movie/42": movie,
        "titles/movie/42/screenwise": new Response("null"),
        "flixtor/title/movie/42": { status: "not_configured", url: null },
      };
      const result =
        (await handler(path, init)) ??
        routes[path] ??
        (path.startsWith("retention/household-protection?") ? {protected: false} :
          path.startsWith("progress/history") ? {items: [], next_cursor: null} :
          path.startsWith("catalogue?")
          ? {
              items: [movie],
              page: 1,
              total_pages: 1,
              limitations: [],
              attribution: movie.attribution,
            }
          : path.startsWith("progress?")
            ? { status: "partial", position: 60, duration: 600 }
            : []);
      return result instanceof Response
        ? result
        : new Response(JSON.stringify(result));
    }),
  );
  render(<App />);
  return calls;
}
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  sessionStorage.clear();
  localStorage.clear();
  window.location.hash = "";
});
export { screen };
