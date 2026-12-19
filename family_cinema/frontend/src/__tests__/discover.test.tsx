// @vitest-environment jsdom
import { expect, it } from "vitest";
import { fireEvent, waitFor, within } from "@testing-library/react";
import { mount, movie, openDiscoverGrid, screen, settings } from "./fixture";
it("filters a typed catalogue and opens details from a card", async () => {
  const calls = mount("/", (path) => path === "settings"
    ? { ...settings, common_sense_media: { status: "ready", has_editorial_ages: true } }
    : path.endsWith("/ratings") ? [
    { source: "imdb", kind: "user", status: "unknown", value: null },
    {
      source: "metacritic", kind: "critic", status: "known", value: 79, scale: 100,
      source_url: "https://www.metacritic.com/search/Test%20movie/",
    },
  ] : undefined);
  await openDiscoverGrid();
  await screen.findByRole("link", { name: /Test movie/ });
  fireEvent.click(screen.getByRole("button", { name: "TV Shows" }));
  fireEvent.click(screen.getByText("More filters", { selector: "summary" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Drama" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Comedy" }));
  fireEvent.change(screen.getByLabelText("Maximum recommended age"), {
    target: { value: "10" },
  });
  fireEvent.change(screen.getByLabelText("From year"), {
    target: { value: "2020" },
  });
  fireEvent.change(screen.getByLabelText("Through year"), {
    target: { value: "2024" },
  });
  fireEvent.change(screen.getByLabelText("Minimum score"), {
    target: { value: "7" },
  });
  fireEvent.change(screen.getByLabelText("Search titles"), {
    target: { value: "Journey" },
  });
  await waitFor(() =>
    expect(
      calls.some((c) =>
        [
          "kind=tv",
          "genres=18",
          "genres=35",
          "max_age=10",
          "from_year=2020",
          "to_year=2024",
          "min_rating=7",
          "q=Journey",
        ].every((s) => c.path.includes(s)),
      ),
    ).toBe(true),
  );
  expect(screen.getByRole<HTMLSelectElement>("combobox", { name: "Sort" }).selectedOptions[0].text).toBe("Relevance");
  const score = await screen.findByRole("link", { name: "Metacritic 79/100" });
  expect(score.getAttribute("href")).toBe("https://www.metacritic.com/search/Test%20movie/");
  expect(within(score).queryByRole("img")).toBeNull();
  expect(within(score).getByText("MC", { exact: true })).toBeTruthy();
  expect(within(score.closest("article")!).getByLabelText("IMDb rating unavailable")).toBeTruthy();
  expect(within(score.closest("article")!).queryByRole("link", { name: /^IMDb / })).toBeNull();
  fireEvent.click(screen.getByRole("link", { name: /Test movie/ }));
  expect(
    await screen.findByRole("heading", { name: "Test movie" }),
  ).toBeTruthy();
});

it("checks search results progressively, toggles paid offers locally, and refreshes hidden titles", async () => {
  const paid = { ...movie, title: "Rental only", ref: { ...movie.ref, tmdb_id: 43 } };
  const unknown = { ...movie, title: "Provider timeout", ref: { ...movie.ref, tmdb_id: 44 } };
  const later = { ...movie, title: "Next page title", ref: { ...movie.ref, tmdb_id: 45 } };
  const result = (ref: typeof movie.ref, fields = {}) => ({
    ref, checking: false, included: false, paid: false, unverified: false, ...fields,
  });
  const calls = mount("/", (path, init) => {
    if (path.startsWith("catalogue?")) {
      const params = new URLSearchParams(path.split("?")[1]);
      const page = Number(params.get("page"));
      return {
        items: page === 1 ? [movie, paid, unknown] : [later], page, total_pages: 3,
        limitations: [], attribution: movie.attribution,
      };
    }
    if (path === "discover/availability") {
      const { titles, refresh } = JSON.parse(String(init.body));
      if (titles[0].tmdb_id === 45) {
        return { run_id: "later", configured: true, items: [result(later.ref)] };
      }
      const items = [
        result(movie.ref, { included: true }),
        result(paid.ref, { paid: true }),
        result(unknown.ref, refresh ? { included: true } : { checking: true }),
      ];
      return { run_id: "first", configured: true, items };
    }
    if (path === "discover/availability/first") {
      return { run_id: "first", configured: true, items: [
        result(movie.ref, { included: true }),
        result(paid.ref, { paid: true }),
        result(unknown.ref, { unverified: true }),
      ] };
    }
  });
  await openDiscoverGrid();
  await screen.findByRole("link", { name: /Test movie/ });
  expect(calls.some(call => call.path === "discover/availability")).toBe(false);
  fireEvent.change(screen.getByRole("searchbox", { name: "Search titles" }), { target: { value: "movie" } });
  await waitFor(() => expect(calls.some(call => call.path.includes("q=movie"))).toBe(true));
  fireEvent.click(screen.getByRole("checkbox", { name: "Available to watch" }));
  await screen.findByText("Checking availability…");
  expect(screen.getByRole("link", { name: /Provider timeout/ })).toBeTruthy();
  // The page polls every second, as long as findByText waits by default.
  await screen.findByText("Some titles could not be verified.", {}, { timeout: 3000 });
  expect(screen.queryByRole("link", { name: /Provider timeout/ })).toBeNull();
  expect(screen.queryByRole("link", { name: /Rental only/ })).toBeNull();

  fireEvent.click(screen.getByRole("checkbox", { name: "Include rentals and purchases" }));
  expect(screen.getByRole("link", { name: /Rental only/ })).toBeTruthy();
  expect(calls.filter(call => call.path === "discover/availability")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Refresh availability" }));
  await waitFor(() => expect(screen.getByRole<HTMLButtonElement>("button", { name: "Refresh availability" }).disabled).toBe(false));
  expect(screen.getByRole("link", { name: /Provider timeout/ })).toBeTruthy();
  const refresh = calls.filter(call => call.path === "discover/availability").at(-1);
  expect(JSON.parse(String(refresh?.init.body))).toEqual({
    titles: [movie.ref, paid.ref, unknown.ref], refresh: true,
  });

  fireEvent.click(screen.getByRole("button", { name: "Next" }));
  await screen.findByText("No matches on this page. Try the next page or adjust your filters.");
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Next" }).disabled).toBe(false);
  expect(screen.queryByRole("link", { name: /Test movie/ })).toBeNull();
});
