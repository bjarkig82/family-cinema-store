// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { loadProviderHomepage, loadTitleProviderPage, ProviderNavigationError,
  removeProviderHomepage, removeTitleProviderPage, saveProviderHomepage, saveTitleProviderPage } from "../api/providerNavigation";

const movie = { kind: "movie", tmdb_id: 17 } as const;
const series = { kind: "tv", tmdb_id: 17 } as const;
const origin = "https://catalog.example.test";
const home = origin + "/";
const title = origin + "/movies/17";

afterEach(() => { vi.restoreAllMocks(); localStorage.clear(); });

describe("provider page bookmarks", () => {
  it("persists ordinary links separately for movie and TV identities", () => {
    const fetch = vi.spyOn(window, "fetch");
    expect(loadProviderHomepage()).toBe("");
    expect(saveProviderHomepage("  HTTPS://CATALOG.EXAMPLE.TEST  ")).toBe(home);
    expect(saveTitleProviderPage(movie, home, title)).toBe(title);
    saveTitleProviderPage(series, home, origin + "/series/17");
    expect(saveProviderHomepage(home)).toBe(home);
    expect(loadProviderHomepage()).toBe(home);
    expect(loadTitleProviderPage(movie, home)).toBe(title);
    removeTitleProviderPage(movie, home);
    expect(loadTitleProviderPage(movie, home)).toBe("");
    expect(loadTitleProviderPage(series, home)).toBe(origin + "/series/17");
    expect(fetch).not.toHaveBeenCalled();
  });

  it.each(["", "//catalog.example.test/page", "javascript:alert(1)", "data:text/html,x",
    "http://catalog.example.test", "https:///catalog.example.test", "https://@catalog.example.test/",
    "https://u:p@catalog.example.test", home + "?id=1", title + "#section", title + "?",
    origin + "/a%3fb", origin + "/a%250D", origin + "/a%0a", origin + "/clip%2emp4",
    origin + "/manifest.M3U8", origin + "/share.torrent", origin + "/broken%",
    origin + "/api/hassio_ingress/example", origin + "/bad\\path", origin + "/a\tb",
    window.location.origin + "/settings",
  ])("rejects invalid homepage or title inputs before saving", candidate => {
    saveProviderHomepage(home);
    saveTitleProviderPage(movie, home, title);
    expect(() => saveProviderHomepage(candidate)).toThrow(ProviderNavigationError);
    expect(() => saveTitleProviderPage(movie, home, candidate)).toThrow(ProviderNavigationError);
    expect(loadProviderHomepage()).toBe(home);
    expect(loadTitleProviderPage(movie, home)).toBe(title);
  });

  it.each([home, "https://sub.catalog.example.test/title", "https://catalog.example.test:8443/title",
    "https://catalog.example.test.other.test/title"])("requires a distinct title page on the exact configured origin", url => {
    saveProviderHomepage(home);
    expect(() => saveTitleProviderPage(movie, home, url)).toThrow(ProviderNavigationError);
  });

  it("invalidates old title links and stale edits after replacing or removing a site", () => {
    saveProviderHomepage(home);
    saveTitleProviderPage(movie, home, title);
    const other = saveProviderHomepage("https://other.example.test/");
    expect(loadTitleProviderPage(movie, home)).toBe("");
    expect(loadTitleProviderPage(movie, other)).toBe("");
    expect(() => saveTitleProviderPage(movie, home, title)).toThrow(ProviderNavigationError);
    expect(() => removeTitleProviderPage(movie, home)).toThrow(ProviderNavigationError);
    saveProviderHomepage(home);
    expect(loadTitleProviderPage(movie, home)).toBe("");
    saveTitleProviderPage(movie, home, title);
    localStorage.setItem("other-application", "keep");
    removeProviderHomepage();
    expect(Object.keys(localStorage)).toEqual(["other-application"]);
    expect(loadProviderHomepage()).toBe("");
    expect(loadTitleProviderPage(movie, home)).toBe("");
  });

  it("revalidates stored values before producing links and recovers from malformed entries", () => {
    saveProviderHomepage(home);
    saveTitleProviderPage(movie, home, title);
    const keyFor = (value: string) => Object.keys(localStorage).find(key => localStorage.getItem(key)?.includes(value))!;
    const config = keyFor('"group"');
    localStorage.setItem(keyFor(title), "https://other.example.test/title");
    expect(loadTitleProviderPage(movie, home)).toBe("");
    for (const raw of ["{}", "broken-json", JSON.stringify({ url: home, group: "../wrong" })]) {
      localStorage.setItem(config, raw);
      expect(loadProviderHomepage()).toBe("");
    }
    saveProviderHomepage(origin + "/portal/");
    expect(loadProviderHomepage()).toBe(origin + "/portal/");
    expect(() => saveTitleProviderPage({...movie, tmdb_id: 0}, origin + "/portal/", title)).toThrow(ProviderNavigationError);
  });

  it("reports blocked storage without exposing the browser exception or entered URL", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("private browser detail"); });
    expect(() => saveProviderHomepage(home)).toThrow("Browser storage is unavailable");
    expect(loadProviderHomepage()).toBe("");
    vi.spyOn(window, "localStorage", "get").mockImplementation(() => { throw new Error("private browser detail"); });
    expect(() => loadProviderHomepage()).toThrow(ProviderNavigationError);
    expect(() => removeProviderHomepage()).toThrow("Browser storage is unavailable");
  });
});
