// @vitest-environment jsdom
import { expect, it } from "vitest";
import { fireEvent, waitFor, within } from "@testing-library/react";
import { mount, movie, openDiscoverGrid, screen } from "./fixture";
import type { Rating } from "../types";

const notice = "Information courtesy of IMDb (https://www.imdb.com). Used with permission.";
function rating(source: string, value: number, scale: number, kind = "critic"): Rating {
  return { source, kind, value, scale, count: 123, recommended_age: null,
    descriptors: [], status: "known", source_url: source === "imdb"
      ? "https://www.imdb.com/title/tt0000042/" : source === "metacritic"
        ? "https://www.metacritic.com/movie/test/" : "https://www.rottentomatoes.com/m/test",
    attribution: source, setup: null };
}
const imdb = { ...rating("imdb", 7.4, 10, "user"), provenance: "imdb_dataset" as const,
  stale: true, fetched_at: "2026-03-01T03:00:00Z" };

it("keeps only the three named source scores on Discover and moves dataset metadata to details", async () => {
  mount("/", url => url.endsWith("/ratings") ? [imdb,
    rating("rotten_tomatoes", 92, 100), rating("metacritic", 79, 100),
    rating("rotten_tomatoes", 99, 100, "audience"), rating("tmdb", 8.9, 10, "user"),
    { ...rating("omdb", 1, 1, "classification"), certification: "PG" }] : undefined);
  await openDiscoverGrid();
  const imdbLink = await screen.findByRole("link", { name: "IMDb 7.4/10" });
  const card = within(imdbLink.closest("article")!);
  expect(card.getByRole("link", { name: "RT critics 92%" })).toBeTruthy();
  expect(card.getByRole("link", { name: "Metacritic 79/100" })).toBeTruthy();
  expect(card.getAllByRole("link")).toHaveLength(4);
  expect(card.queryByText(/123 votes|IMDb dataset|Stale|Used with permission/)).toBeNull();
  expect(card.queryByText(/RT audience|TMDB|PG/)).toBeNull();
  await screen.findByText(notice);
  expect(screen.getAllByText(notice)).toHaveLength(1);
});

it("shows quiet unavailable slots without substituting other sources or making false links", async () => {
  mount("/", url => url.endsWith("/ratings") ? [
    { ...imdb, status: "unknown" }, rating("tmdb", 9, 10, "user"),
    rating("rotten_tomatoes", 98, 100, "audience"),
    { ...rating("metacritic", 80, 100), value: null },
  ] : undefined);
  await openDiscoverGrid();
  await screen.findByRole("link", { name: "Test movie (2024)" });
  expect(await screen.findByLabelText("IMDb rating unavailable")).toBeTruthy();
  expect(screen.getByRole("img", { name: "IMDb rating unavailable" })).toBeTruthy();
  expect(screen.getByLabelText("RT critics rating unavailable")).toBeTruthy();
  expect(screen.getByLabelText("Metacritic rating unavailable")).toBeTruthy();
  expect(screen.queryByRole("link", { name: /^IMDb |^RT critics |^Metacritic / })).toBeNull();
  expect(screen.queryByText(notice)).toBeNull();
});

it("keeps a real zero score accessible when its source URL is unsafe", async () => {
  mount("/", url => url.endsWith("/ratings") ? [
    { ...imdb, value: 0, source_url: "javascript:alert(1)" },
  ] : undefined);
  await openDiscoverGrid();
  expect(await screen.findByRole("img", { name: "IMDb 0/10" })).toBeTruthy();
  expect(screen.queryByRole("link", { name: "IMDb 0/10" })).toBeNull();
});

it("credits multiple dataset cards once and clears the credit when those cards are filtered away", async () => {
  const other = { ...movie, ref: { kind: "movie", tmdb_id: 43 }, title: "Another dataset movie" };
  mount("/", url => {
    if (url.startsWith("catalogue?")) return { items: url.includes("q=unrated")
      ? [{ ...movie, ref: { kind: "movie", tmdb_id: 99 }, title: "Unrated movie" }]
      : [movie, other], page: 1, total_pages: 1, limitations: [], attribution: movie.attribution };
    if (url.endsWith("/ratings")) return url.includes("/99/") ? [] : [imdb];
  });
  await openDiscoverGrid();
  await waitFor(() => expect(screen.getAllByRole("link", { name: "IMDb 7.4/10" })).toHaveLength(2));
  await screen.findByText(notice);
  expect(screen.getAllByText(notice)).toHaveLength(1);
  fireEvent.change(screen.getByRole("searchbox", { name: "Search titles" }), { target: { value: "unrated" } });
  await screen.findByRole("link", { name: "Unrated movie (2024)" });
  await waitFor(() => expect(screen.queryByText(notice)).toBeNull());
});

it("prefers poster artwork on Discover and falls back to the backdrop if the poster fails", async () => {
  mount("/", url => url.startsWith("catalogue?") ? { items: [{ ...movie,
    poster_url: "https://image.tmdb.org/t/p/w500/poster.jpg",
    backdrop_url: "https://image.tmdb.org/t/p/w780/backdrop.jpg" }],
    page: 1, total_pages: 1, limitations: [], attribution: movie.attribution } : undefined);
  await openDiscoverGrid();
  const link = await screen.findByRole("link", { name: "Test movie (2024)" });
  expect(link.querySelector("img")?.getAttribute("src")).toContain("poster.jpg");
  fireEvent.error(link.querySelector("img")!);
  expect(link.querySelector("img")?.getAttribute("src")).toContain("backdrop.jpg");
  fireEvent.error(link.querySelector("img")!);
  expect(within(link).getByText("Artwork unavailable")).toBeTruthy();
});
