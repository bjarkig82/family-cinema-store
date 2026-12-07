// @vitest-environment jsdom
import { expect, it } from "vitest";
import { fireEvent } from "@testing-library/react";
import { mount, screen, movie } from "./fixture";
it("removes a household title and displays the refreshed list", async () => {
  let saved = true;
  mount("/watchlist", (p, init) => {
    if (p === "watchlist") return saved ? [movie] : [];
    if (init.method === "DELETE") saved = false;
  });
  expect(await screen.findByRole("link", { name: /Test movie/ })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Remove Test movie" }));
  expect(await screen.findByText("Your watchlist is empty")).toBeTruthy();
});

it("expires a cached available listing while staying on Watchlist", async () => {
  const calls = mount("/watchlist", (p) =>
    p === "watchlist"
      ? [movie]
      : p.startsWith("availability?")
        ? [
            {
              provider: "tmdb",
              status: "available",
              observed_status: "available",
              expires_at: new Date(Date.now() + 180).toISOString(),
            },
          ]
        : undefined,
  );
  await screen.findByText("Cached availability · available");
  await screen.findByText("Cached availability · stale");
  expect(calls.some((c) => c.init.method === "POST")).toBe(false);
});
