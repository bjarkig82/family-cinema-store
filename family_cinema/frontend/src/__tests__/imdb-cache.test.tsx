// @vitest-environment jsdom
import { expect, it } from "vitest";
import { fireEvent, waitFor, within } from "@testing-library/react";
import { mount, movie, screen, openDiscoverGrid } from "./fixture";

const path = "settings/imdb-cache";
const admin = { id: "mock", name: "Demo provider", status: "disconnected", can_manage: true };
const notice = "Information courtesy of IMDb (https://www.imdb.com). Used with permission.";
const at = "2026-03-01T03:00:00Z";
const datasetRating = { source: "imdb", kind: "user", status: "known", value: 7.4, scale: 10,
  count: 123, source_url: "https://www.imdb.com/title/tt0000042/", provenance: "imdb_dataset", stale: true, fetched_at: at };

it("requires an explicit administrator action to enable, refresh or disable the personal-use dataset", async () => {
  let enabled = false;
  let status = "disabled";
  const calls = mount("/settings", (url, init) => {
    if (url === "settings/providers") return [admin];
    if (!url.startsWith(path)) return;
    if (init.method === "POST") {
      enabled = !url.endsWith("/disable");
      status = !enabled ? "disabled" : url.endsWith("/refresh") ? "error" : "ready";
    }
    return { enabled, status, rows: enabled ? 12 : 0, updated_at: enabled ? at : null,
      last_checked_at: enabled ? at : null, next_refresh_at: null, can_manage: true,
      error: status === "error" ? "insufficient_space" : null };
  });
  const panel = within(await screen.findByRole("region", { name: "IMDb ratings cache" }));
  await panel.findByText("Disabled");
  expect(panel.getByText(/personal, non-commercial use only/)).toBeTruthy();
  expect(panel.getByRole("link", { name: "Non-commercial licensing" }).getAttribute("href")).toMatch(/^https:\/\/help\.imdb\.com\//);
  expect(calls.some(c => c.init.method === "POST")).toBe(false);
  fireEvent.click(panel.getByRole("button", { name: "Enable IMDb cache" }));
  await panel.findByText("12 cached ratings");
  expect(panel.getByText("Ready")).toBeTruthy();
  expect(panel.getByText(/Dataset updated/).querySelector("time")?.dateTime).toBe(at);
  fireEvent.click(panel.getByRole("button", { name: "Refresh IMDb cache" }));
  await panel.findByText(/too little free space/);
  expect(panel.getByText("12 cached ratings")).toBeTruthy();
  fireEvent.click(panel.getByRole("button", { name: "Disable IMDb cache" }));
  await panel.findByText("Disabled");
  expect(panel.queryByText("12 cached ratings")).toBeNull();
  const posts = calls.filter(c => c.init.method === "POST");
  expect(posts.map(c => c.path)).toEqual([path + "/enable", path + "/refresh", path + "/disable"]);
  for (const {init} of posts) {
    expect(new Headers(init.headers).get("X-Family-Cinema-IMDb")).toBe("1");
    expect(init.body).toBeUndefined();
  }
});

it("does not request the admin dataset endpoint for a viewer", async () => {
  const calls = mount("/settings", url => url === "settings/providers"
    ? [{ id: "fixture", name: "Fixture provider", status: "disconnected", can_manage: false }] : undefined);
  await screen.findByText("A Home Assistant administrator can manage this connection.");
  expect(screen.queryByRole("region", { name: "IMDb ratings cache" })).toBeNull();
  expect(calls.some(c => c.path.startsWith(path))).toBe(false);
});

it.each(["/", "/title/movie/42"])("credits the dataset where its rating is displayed at %s", async route => {
  mount(route, url => url.endsWith("/ratings") ? [datasetRating] : undefined);
  if (route === "/") await openDiscoverGrid();
  const badge = await screen.findByRole("link", { name: "IMDb 7.4/10" });
  expect(badge.getAttribute("href")).toBe(datasetRating.source_url);
  expect(await screen.findByText(notice)).toBeTruthy();
  if (route === "/") {
    expect(badge.closest("article")?.textContent).not.toContain("IMDb dataset");
    expect(screen.queryByText(/123 votes/)).toBeNull();
  } else {
    expect(screen.getByText(/IMDb dataset · 123 votes · Stale/).querySelector("time")?.dateTime).toBe(at);
  }
});

it("shows the exact selected episode's rating and keeps series ratings separate on selection and refresh", async () => {
  const series = { kind: "tv", tmdb_id: 9 };
  const ep = { series, season: 0, episode: 2 };
  const episodePath = "titles/tv/9/seasons/0/episodes/2/ratings";
  const calls = mount("/title/tv/9", url => {
    if (url === "titles/tv/9") return { ...movie, ref: series, seasons: [{ season: 0, name: "Specials" }] };
    if (url === "titles/tv/9/seasons/0") return [{ ref: ep, title: "Fixture episode" }];
    if (url === "titles/tv/9/ratings") return [datasetRating];
    if (url === episodePath) return [{ ...datasetRating, source: "tmdb", value: 5.8, source_url: "https://www.themoviedb.org/tv/9/",
      provenance: null, stale: false, attribution: "TMDB" }];
    if (url === episodePath + "/refresh") return [{ ...datasetRating, value: 8.2 }];
  });
  await screen.findByRole("link", { name: "IMDb 7.4/10" });
  expect(calls.some(c => c.path === episodePath)).toBe(false);
  fireEvent.change(screen.getByLabelText("Season"), { target: { value: "0" } });
  await screen.findByRole("option", { name: /Fixture episode/ });
  fireEvent.change(screen.getByLabelText("Episode"), { target: { value: "2" } });
  await screen.findByRole("link", { name: "TMDB 5.8/10" });
  expect(screen.queryByText(notice)).toBeNull();
  expect(screen.queryByRole("link", { name: "IMDb 7.4/10" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Refresh ratings" }));
  await screen.findByRole("link", { name: "IMDb 8.2/10" });
  expect(screen.getByText(notice)).toBeTruthy();
  expect(calls.filter(c => c.init.method === "POST").map(c => c.path)).toEqual([episodePath + "/refresh"]);
  fireEvent.change(screen.getByLabelText("Episode"), { target: { value: "" } });
  await waitFor(() => expect(screen.getByRole("link", { name: "IMDb 7.4/10" })).toBeTruthy());
  expect(screen.queryByRole("link", { name: "IMDb 8.2/10" })).toBeNull();
});
