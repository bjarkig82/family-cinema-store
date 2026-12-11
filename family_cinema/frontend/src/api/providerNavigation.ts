import { titlePath, type TitleRef } from "../types";

const homeKey = "family-cinema.navigation.v1.home";
const flixtorOrigin = "https://flixtor.vip";
const flixtorTitlePrefix = "family-cinema.navigation.v1.flixtor.";
const titlePrefix = "family-cinema.navigation.v1.title.";
const mediaFile = /\.(?:mp4|m4v|m4s|mkv|mov|webm|avi|mpeg|mpg|ts|mp3|aac|flac|ogg|m3u8?|mpd|torrent|zip)(?:\/|$)/i;
const invalidPage = "Enter an HTTPS webpage without credentials, a query, a fragment or a media filename.";

export class ProviderNavigationError extends Error {}

function pageUrl(input: string): URL {
  const value = input.trim();
  if (value.length > 2048 || !/^https:\/\/[^/]/i.test(value) ||
      /[?#\\\s\u0000-\u001f\u007f]/.test(value) || value.split("/")[2].includes("@"))
    throw new ProviderNavigationError(invalidPage);
  let url: URL;
  try {
    url = new URL(value);
    const path = decodeURIComponent(url.pathname);
    if (/[?#\\%\u0000-\u001f\u007f]/.test(path) || mediaFile.test(path) ||
        /(?:^|\/)hassio_ingress(?:\/|$)/i.test(path) || url.origin === window.location.origin)
      throw new Error();
  } catch {
    throw new ProviderNavigationError(invalidPage);
  }
  return url;
}

function titlePage(home: string, value: string): string {
  const page = pageUrl(value);
  if (page.origin !== new URL(home).origin || page.pathname === "/" || page.href === home)
    throw new ProviderNavigationError("Enter a title page on the saved provider website.");
  return page.href;
}

function accessStorage<T>(action: (storage: Storage) => T): T {
  try {
    return action(window.localStorage);
  } catch (error) {
    if (error instanceof ProviderNavigationError) throw error;
    throw new ProviderNavigationError("Browser storage is unavailable. Check your browser settings and try again.");
  }
}

interface Homepage { url: string; group: string }

function readHome(storage: Storage): Homepage | undefined {
  const raw = storage.getItem(homeKey);
  if (!raw) return;
  try {
    const home = JSON.parse(raw);
    if (typeof home?.url === "string" && typeof home.group === "string" &&
        /^[a-f0-9]{32}$/.test(home.group) && pageUrl(home.url).href === home.url) return home;
  } catch { /* Invalid stored bookmarks never become links. */ }
}

function forgetTitles(storage: Storage, home: Homepage | undefined) {
  if (!home) return;
  const prefix = titlePrefix + home.group + ".";
  for (const key of Object.keys(storage)) {
    if (key.startsWith(prefix)) storage.removeItem(key);
  }
}

export function loadProviderHomepage(): string {
  return accessStorage(storage => readHome(storage)?.url ?? "");
}

export function saveProviderHomepage(value: string): string {
  const url = pageUrl(value).href;
  return accessStorage(storage => {
    const previous = readHome(storage);
    if (previous?.url !== url) {
      // Each configuration owns separate bookmarks, including when an old site is re-added.
      const group = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, "0")).join("");
      storage.setItem(homeKey, JSON.stringify({ url, group }));
      forgetTitles(storage, previous);
    }
    return url;
  });
}

export function removeProviderHomepage(): void {
  accessStorage(storage => {
    const old = readHome(storage);
    storage.removeItem(homeKey);
    forgetTitles(storage, old);
  });
}

function checkedTitlePath(ref: TitleRef): string {
  if (!(ref.kind === "movie" || ref.kind === "tv") || !Number.isSafeInteger(ref.tmdb_id) || ref.tmdb_id < 1)
    throw new ProviderNavigationError("Select a movie or series first.");
  return titlePath(ref);
}

function titleKey(home: Homepage, ref: TitleRef): string {
  return titlePrefix + home.group + "." + checkedTitlePath(ref);
}

export function loadTitleProviderPage(ref: TitleRef, homepage: string): string {
  return accessStorage(storage => {
    const home = readHome(storage);
    if (!home || home.url !== homepage) return "";
    const saved = storage.getItem(titleKey(home, ref));
    if (!saved) return "";
    try { return titlePage(home.url, saved); } catch { return ""; }
  });
}

function currentHome(storage: Storage, homepage: string): Homepage {
  const home = readHome(storage);
  if (!home || home.url !== homepage)
    throw new ProviderNavigationError("The provider website changed. Reopen this title and try again.");
  return home;
}

export function saveTitleProviderPage(ref: TitleRef, homepage: string, value: string): string {
  return accessStorage(storage => {
    const home = currentHome(storage, homepage);
    const url = titlePage(home.url, value);
    storage.setItem(titleKey(home, ref), url);
    return url;
  });
}

export function removeTitleProviderPage(ref: TitleRef, homepage: string): void {
  accessStorage(storage => storage.removeItem(titleKey(currentHome(storage, homepage), ref)));
}

export function flixtorSearchUrl(title: string): string {
  const term = title.trim();
  if (!term || term === "." || term === "..") return "";
  try {
    return flixtorOrigin + "/search/" + encodeURIComponent(term);
  } catch {
    return "";
  }
}

function flixtorWatchPage(input: string): string {
  const page = pageUrl(input);
  if (page.origin !== flixtorOrigin || !/^\/watch\/[^/]+\/[^/]+/.test(page.pathname))
    throw new ProviderNavigationError("Enter a Flixtor title page from flixtor.vip, not a search or media URL.");
  return page.href;
}

export function loadFlixtorTitlePage(ref: TitleRef): string {
  return accessStorage(storage => {
    const saved = storage.getItem(flixtorTitlePrefix + checkedTitlePath(ref));
    if (!saved) return "";
    try { return flixtorWatchPage(saved); } catch { return ""; }
  });
}

export function saveFlixtorTitlePage(ref: TitleRef, input: string): string {
  const page = flixtorWatchPage(input);
  accessStorage(storage => storage.setItem(flixtorTitlePrefix + checkedTitlePath(ref), page));
  return page;
}

export function removeFlixtorTitlePage(ref: TitleRef): void {
  accessStorage(storage => storage.removeItem(flixtorTitlePrefix + checkedTitlePath(ref)));
}
