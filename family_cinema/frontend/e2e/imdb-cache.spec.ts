import { expect, test } from "./fixture";

test("opts into the synthetic dataset, credits its ratings and stops using them when disabled", async ({ page, request, context, baseURL }) => {
  const base = "/api/hassio_ingress/imdb-fixture/";
  const origin = new URL(baseURL!).origin;
  await context.route("**/*", route =>
    new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
  expect((await request.put(base + "api/settings/provider-keys/tmdb", { data: { key: "fixture-token" } })).ok()).toBe(true);
  await page.goto(base + "#/settings");
  const panel = page.getByRole("region", { name: "IMDb ratings cache" });
  await expect(panel.getByRole("status")).toHaveText("Disabled");
  await panel.getByRole("button", { name: "Enable IMDb cache" }).click();
  await expect(panel.getByRole("status")).toHaveText("Ready", { timeout: 15000 });
  await expect(panel.getByText(/100,000 cached ratings/)).toBeVisible();
  await panel.getByRole("button", { name: "Refresh IMDb cache" }).click();
  await expect(panel.getByRole("alert")).toHaveText(/requested recently/);
  const nav = page.getByRole("navigation");
  await nav.getByRole("link", { name: "Discover", exact: true }).click();
  const movie = page.getByRole("link", { name: "Shared Name (2001)" });
  const card = page.locator("article").filter({ has: movie });
  const notice = "Information courtesy of IMDb (https://www.imdb.com). Used with permission.";
  await expect(card.getByText(notice)).toBeVisible();
  await expect(card.getByRole("link", { name: "IMDb 7.4/10" })).toHaveAttribute("href", "https://www.imdb.com/title/tt0000041/");
  await movie.click();
  await expect(page.getByRole("heading", { name: "Shared Name", level: 1 })).toBeVisible();
  await expect(page.getByText(notice)).toBeVisible();
  await expect(page.getByText(/IMDb dataset · 123 votes/)).toBeVisible();
  await nav.getByRole("link", { name: "Settings", exact: true }).click();
  await panel.getByRole("button", { name: "Disable IMDb cache" }).click();
  await expect(panel.getByRole("status")).toHaveText("Disabled");
  await nav.getByRole("link", { name: "Discover", exact: true }).click();
  await movie.click();
  await expect(page.getByRole("heading", { name: "Shared Name", level: 1 })).toBeVisible();
  await expect(page.getByRole("link", { name: "TMDB 6.5/10" })).toBeVisible();
  await expect(page.getByRole("link", { name: /IMDb 7\.4\/10/ })).toHaveCount(0);
  await expect(page.getByText(notice)).toHaveCount(0);
});
