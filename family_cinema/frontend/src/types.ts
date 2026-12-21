import type { ThemeOverride } from "./theme";

export type Kind = "movie" | "tv";
export interface TitleRef {
  kind: Kind;
  tmdb_id: number;
}
export interface EpisodeRef {
  series: TitleRef;
  season: number;
  episode: number;
}
export type MediaRef = TitleRef | EpisodeRef;
export const titleOf = (ref: MediaRef) => ("series" in ref ? ref.series : ref);
export const titlePath = (ref: TitleRef) => ref.kind + "/" + ref.tmdb_id;
export const refKey = (ref: MediaRef) =>
  titlePath(titleOf(ref)) +
  ("series" in ref ? "/" + ref.season + "/" + ref.episode : "");
export const refLabel = (ref: MediaRef) =>
  "series" in ref
    ? "TV #" + ref.series.tmdb_id + " · S" + ref.season + " E" + ref.episode
    : (ref.kind === "movie" ? "Movie #" : "TV #") + ref.tmdb_id;
export interface Attribution {
  provider: string;
  source_url: string;
  notice: string;
}
export interface Title {
  ref: TitleRef;
  title: string;
  overview: string;
  year: number | null;
  poster_url?: string | null;
  backdrop_url?: string | null;
}
export interface Detail extends Title {
  genres: { name: string }[];
  credits: { name: string; role: string; kind: string }[];
  runtime_minutes: number | null;
  episode_runtime_minutes: number[];
  seasons: { season: number; name: string }[];
  attribution: Attribution;
  source_url: string;
}
export interface Episode {
  ref: EpisodeRef;
  title: string;
  overview: string;
  runtime_minutes: number | null;
}
export interface Catalogue {
  items: Title[];
  page: number;
  total_pages: number;
  limitations: string[];
  attribution: Attribution;
}
export interface CertificationOptions {
  region: string;
  options: { label: string; order: number }[];
}
export interface LanguageOption {
  code: string;
  name: string;
}
export interface Rating {
  source: string;
  kind: string;
  value: number | null;
  scale: number | null;
  count: number | null;
  recommended_age: number | null;
  parents_age?: number | null;
  parents_count?: number | null;
  kids_age?: number | null;
  kids_count?: number | null;
  certification?: string | null;
  region?: string | null;
  descriptors: string[];
  status: string;
  source_url: string | null;
  attribution: string | null;
  setup: string | null;
  fetched_at?: string;
  provenance?: "imdb_dataset" | null;
  stale?: boolean;
}
export interface ScreenwiseGuidance {
  age_low: number | null;
  age_high: number | null;
  wise_score: number | null;
  source_url: string;
  fetched_at: string;
}
export interface CommonSenseSync {
  status: "not_configured" | "pending" | "ready" | "invalid_key" | "rate_limited" | "unavailable";
  last_synced_at: string | null;
  has_editorial_ages: boolean;
  message: string | null;
}
export interface Availability {
  provider: string;
  source_id?: string | null;
  region: string;
  status: string;
  observed_status: string | null;
  scope: string | null;
  scope_status: string | null;
  offers: { id: number; name: string; type: string }[];
  qualities: string[] | null;
  link: string | null;
  checked_at: string | null;
  expires_at: string | null;
  last_error: string | null;
  retry_after: string | null;
  attribution: Attribution | null;
}
export interface ProviderConnection {
  id: string;
  name: string;
  status: "disconnected" | "connected" | "reauthorization_required";
  can_manage: boolean;
}
export interface LibraryItem {
  cast_candidate: boolean;
  cast_reason: string;
  id: string;
  name: string;
  ref: MediaRef;
  size: number;
  protected: boolean;
  read_only?: boolean;
  state: string;
  created_at: string;
}
export interface Storage {
  total: number;
  free: number;
  managed: number;
  warning: boolean;
  unavailable: boolean;
  selection: string;
  available_roots: string[];
}
export interface ReceiverSelection {
  entity_id: string;
  registry_id: string;
}
export interface Receiver extends ReceiverSelection {
  name: string;
  state: string;
  supported_features: number;
}
export interface Progress {
  status: string;
  position: number | null;
  duration: number | null;
  source?: "local" | "flixtor" | "plex" | "jellyfin" | null;
}
export interface WatchHistoryEntry extends Progress {
  ref: MediaRef;
  status: "partial" | "watched";
  updated_at: string;
  manual: boolean;
  title: string | null;
}
export interface WatchHistoryPage {
  items: WatchHistoryEntry[];
  next_cursor: string | null;
}
export interface CastSession extends Progress {
  id: string;
  ref: MediaRef;
  registry_id?: string | null;
  item_id: string | null;
  job_id: string | null;
  receiver_id: string;
  active: boolean;
  reason: string | null;
}
export interface Job {
  cast_candidate: boolean;
  cast_reason: string;
  id: string;
  ref: MediaRef;
  source_id: string;
  intent: string;
  status: string;
  received_bytes: number;
  expected_bytes: number | null;
  error: string | null;
  library_item_id: string | null;
}
export interface FlixtorLookup {
  status: "found" | "not_found" | "not_configured" | "unavailable";
  url: string | null;
}
export interface PublicSettings {
  theme: ThemeOverride;
  region: string;
  availability_cache_hours: number;
  availability_warming_enabled: boolean;
  availability_warming_interval_minutes: number;
  completion_threshold: number;
  media_root: string;
  storage_selection: string;
  storage_warning_pct: number;
  storage_reserve_pct: number;
  storage_reserve_bytes: number;
  library_cap_bytes: number | null;
  retention_kind: "keep" | "age" | "watched" | "low_space";
  retention_days: number;
  retention_grace_seconds: number;
  preferred_receiver: ReceiverSelection | null;
  provider_keys: Record<string, boolean>;
  common_sense_media?: CommonSenseSync;
  acquisition: { flixtor: string; third_party: string };
}

/** Caption languages Flixtor offers for one title; labels only, never URLs. */
export interface SubtitleOptions {
  available: boolean;
  choices: { label: string; default: boolean }[];
}

/** The subtitles state of a Flixtor cast on a receiver. `active` null means Off. */
export interface SubtitleState {
  available: boolean;
  active: string | null;
  choices: string[];
}

/** The household Jellyfin connection as Settings shows it. Only `status` is meaningful when `can_manage` is false. */
export type JellyfinSettingsView = {
  status: "disconnected" | "connected" | "reauthorization_required";
  can_manage: boolean;
  server_url: string | null;
  browser_url: string | null;
  server_name: string | null;
  user_name: string | null;
  encrypted: boolean | null;
  administrator: boolean;
  transcoding_allowed: boolean;
  checked_at: string | null;
  quick_connect_code: string | null;
};

export type JellyfinCheckResult =
  | "ok" | "rejected" | "unreachable" | "timeout" | "different_server" | "outdated" | "address_refused";
