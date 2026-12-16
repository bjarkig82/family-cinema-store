import { apiFetch } from "./client";

export interface StreamingServices {
  services: { id: string; name: string }[];
  enabled_services: string[];
  can_manage: boolean;
  saved_links: { kind: "movie" | "tv"; id: number; region: string; url: string }[];
}

export interface StreamingChoice {
  provider_id: number;
  name: string;
  service: string;
  offer_types: ("flatrate" | "free" | "ads" | "rent" | "buy")[];
  scope: "title" | "series" | "season" | "episode";
  listing_url: string | null;
  app_name: string | null;
  accepts_title_link: boolean;
  configured: boolean;
  title_url: string | null;
  title_version?: string | null;
  launch_kind: "title" | "app" | null;
}

export interface StreamingOptions {
  region: string;
  choices: StreamingChoice[];
  can_manage: boolean;
  can_use_receiver?: boolean;
}

export interface StreamingReceiver {
  entity_id: string;
  registry_id: string;
  name: string;
  state: string;
  platform: "androidtv_remote" | "cast";
  can_launch: boolean;
}

export function streamingAction<T>(path: string, method: "PUT" | "POST" | "DELETE", body: object) {
  return apiFetch<T>("api/" + path, {
    method, headers: { "X-Family-Cinema-Streaming": "1" }, body: JSON.stringify(body),
  });
}
