import { expect, openDiscoverGrid, test } from "./fixture";

test("filters Discover search pages and rechecks hidden provider offers through Ingress", async ({ page, request }) => {
  const base = "/api/hassio_ingress/discover-availability-fixture/";
  expect((await request.put(base + "api/settings/provider-keys/tmdb", {
    data: { key: "fixture-token" },
  })).ok()).toBe(true);
  expect((await request.put(base + "api/settings/streaming", {
    headers: { "X-Family-Cinema-Streaming": "1" },
    data: { enabled_services: ["netflix", "apple_tv"] },
  })).ok()).toBe(true);

  await page.goto(base);
  await openDiscoverGrid(page);
  const available = page.getByRole("checkbox", { name: "Available to watch" });
  const paid = page.getByRole("checkbox", { name: "Include rentals and purchases" });
  const subscriptionTitle = page.locator('a[href="#/title/movie/41"]');
  const rentalTitle = page.locator('a[href="#/title/movie/42"]');
  const refresh = page.getByRole("button", { name: "Refresh availability" });
  await expect(subscriptionTitle).toBeVisible();
  await expect(rentalTitle).toBeVisible();
  await expect(available).not.toBeChecked();
  const search = page.waitForResponse(response => response.url().includes("q=Shared+Name"));
  await page.getByRole("searchbox", { name: "Search titles" }).fill("Shared Name");
  await search;
  await available.check();
  await expect(page.getByText("Checking availability…")).toBeVisible();
  await expect(refresh).toBeEnabled();
  await expect(subscriptionTitle).toBeVisible();
  await expect(rentalTitle).toHaveCount(0);

  await paid.check();
  await expect(rentalTitle).toBeVisible();
  await paid.uncheck();
  const forced = page.waitForRequest(request => request.method() === "POST" &&
    request.url().endsWith(base + "api/discover/availability"));
  await refresh.click();
  expect((await forced).postDataJSON()).toEqual({
    refresh: true, titles: [{ kind: "movie", tmdb_id: 41 }, { kind: "movie", tmdb_id: 42 }],
  });
  await expect(refresh).toBeEnabled();
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.getByText("No matches on this page. Try the next page or adjust your filters.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Next" })).toBeEnabled();
  await paid.check();
  await expect(rentalTitle).toBeVisible();
});
