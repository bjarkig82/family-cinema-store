// @vitest-environment jsdom
import { expect, it } from "vitest";
import { fireEvent, waitFor, within } from "@testing-library/react";
import { mount, screen, settings } from "./fixture";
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
