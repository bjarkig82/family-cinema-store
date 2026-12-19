// @vitest-environment jsdom
import { expect, it } from "vitest";
import { fireEvent, waitFor, within } from "@testing-library/react";
import { mount, movie, screen } from "./fixture";
import type { Handler } from "./fixture";

const backdrop = "https://image.tmdb.org/t/p/w780/hero.jpg";
const featured = { ...movie, backdrop_url: backdrop };
const page = (items: unknown[]) => ({ items, page: 1, total_pages: 3, limitations: [], attribution: movie.attribution });
const imdb = {
  source: "imdb", kind: "user", status: "known", value: 7.4, scale: 10, provenance: "imdb_dataset",
  source_url: "https://www.imdb.com/title/tt0000042/",
};

// Each row gets a distinct title so a row's cards can be told apart.
const rows: Handler = (path) => {
  if (!path.startsWith("catalogue?")) return path.endsWith("/ratings") ? [imdb] : undefined;
  const params = new URLSearchParams(path.split("?")[1]);
  if (params.get("q")) return page([{ ...movie, title: "Searched movie" }]);
  if (params.getAll("genres").includes("10751")) return page([]);
  return page([featured]);
};
const row = (name: string) => screen.findByRole("region", { name }, { timeout: 3000 });
const catalogue = (calls: { path: string }[]) => calls.filter(call => call.path.startsWith("catalogue?"))
  .map(call => new URLSearchParams(call.path.split("?")[1]));

it("opens Discover on a featured title and rows built from the catalogue", async () => {
  const calls = mount("/", rows);
  const hero = within(await screen.findByRole("region", { name: "Featured title" }, { timeout: 3000 }));
  expect(hero.getByRole("heading", { name: "Test movie" })).toBeTruthy();
  expect(hero.getByText("A journey.")).toBeTruthy();
  expect(hero.getByRole("link", { name: "Details" }).getAttribute("href")).toBe("#/title/movie/42");
  for (const name of ["Popular now", "New this year", "Top rated", "Animation", "Comedy", "Adventure", "Documentary"])
    await row(name);
  await waitFor(() => expect(catalogue(calls).length).toBeGreaterThanOrEqual(8), { timeout: 3000 });
  expect(screen.queryByRole("region", { name: "Family" })).toBeNull();
  const queries = catalogue(calls);
  expect(queries.every(query => query.get("kind") === "movie")).toBe(true);
  expect(queries.some(query => query.get("sort") === "vote_average.desc")).toBe(true);
  expect(queries.some(query => query.get("from_year") === String(new Date().getFullYear()))).toBe(true);
  expect(queries.some(query => query.getAll("genres").join() === "16")).toBe(true);
  expect(screen.queryByRole("button", { name: "Next" })).toBeNull();
  expect(calls.some(call => call.path.endsWith("/ratings"))).toBe(false);

  fireEvent.click(hero.getByRole("button", { name: "Add to watchlist" }));
  await waitFor(() => expect(calls.some(call => call.path === "watchlist/movie/42" && call.init.method === "PUT")).toBe(true));
});

it("loads a card's scores only when it is focused", async () => {
  const calls = mount("/", rows);
  const top = within(await row("Top rated"));
  const card = await top.findByRole("link", { name: "Test movie (2024)" });
  expect(calls.some(call => call.path.endsWith("/ratings"))).toBe(false);
  fireEvent.focus(card);
  expect(await top.findByRole("img", { name: "IMDb 7.4/10" })).toBeTruthy();
  expect(top.getByText(/Information courtesy of IMDb/)).toBeTruthy();
  expect(calls.filter(call => call.path.endsWith("/ratings"))).toHaveLength(1);
});

it("opens a row in full with See all and returns with Back to browse", async () => {
  const calls = mount("/", rows);
  fireEvent.click(within(await row("Comedy")).getByRole("button", { name: "See all Comedy" }));
  expect(await screen.findByRole("heading", { name: "Comedy", level: 2 })).toBeTruthy();
  await waitFor(() => expect(catalogue(calls).at(-1)?.getAll("genres")).toEqual(["35"]));
  expect(screen.queryByRole("region", { name: "Featured title" })).toBeNull();
  expect(await screen.findByText("Page 1 of 3")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Back to browse" }));
  expect(await row("Popular now")).toBeTruthy();
});

it("switches to results while searching and back to rows when cleared", async () => {
  mount("/", rows);
  await row("Popular now");
  fireEvent.change(screen.getByRole("searchbox", { name: "Search titles" }), { target: { value: "Searched" } });
  expect(await screen.findByRole("heading", { name: "Search results" })).toBeTruthy();
  expect(await screen.findByRole("link", { name: "Searched movie (2024)" })).toBeTruthy();
  expect(screen.queryByRole("region", { name: "Popular now" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Clear all" }));
  expect(await row("Popular now")).toBeTruthy();
});

it("follows the Movies and TV switch and keeps rating limits on every row", async () => {
  const calls = mount("/", (path, init) => path.startsWith("catalogue/certifications")
    ? { region: "US", options: [{ label: "G", order: 1 }, { label: "PG", order: 2 }] }
    : rows(path, init));
  await row("Popular now");
  fireEvent.click(screen.getByRole("button", { name: "TV Shows" }));
  await row("Kids");
  await waitFor(() => expect(catalogue(calls).some(query =>
    query.get("kind") === "tv" && query.getAll("genres").join() === "10762")).toBe(true));
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  const rating = await screen.findByRole("combobox", { name: "Maximum content rating (US)" });
  await waitFor(() => expect((rating as HTMLSelectElement).disabled).toBe(false));
  fireEvent.change(rating, { target: { value: "PG" } });
  await waitFor(() => expect(catalogue(calls).filter(query => query.get("max_certification") === "PG").length)
    .toBeGreaterThanOrEqual(8));
  expect(screen.getByRole("region", { name: "Popular now" })).toBeTruthy();
});
