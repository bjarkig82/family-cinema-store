import { expect, test } from "./fixture";

const viewer = "/api/hassio_ingress/profile-viewer/";
const admin = "/api/hassio_ingress/profile-admin/";

test("separates watchlists and administrator settings for two Home Assistant users", async ({ page }) => {
  await page.goto(viewer + "#/title/movie/41");
  await page.getByRole("button", { name: "Add to Watchlist" }).click();
  await expect(page.getByRole("button", { name: "Remove from Watchlist" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Settings" })).toHaveCount(0);
  await page.getByRole("link", { name: "Watchlist" }).click();
  await expect(page.getByRole("button", { name: /^Remove / })).toHaveCount(1);

  await page.goto(admin + "#/watchlist");
  await expect(page.getByRole("link", { name: "Settings" })).toBeVisible();
  await expect(page.getByText("Your watchlist is empty")).toBeVisible();
});

test("admin sets an age limit that hides an unrated title on the child's first visit", async ({ page }) => {
  await page.goto(admin + "#/settings");
  const panel = page.getByRole("region", { name: "Age limits" });
  const child = panel.getByRole("option", { name: /Fixture child/ });
  await expect(child).toHaveCount(1);
  await panel.getByLabel("Home Assistant account").selectOption(await child.getAttribute("value") ?? "");
  await panel.getByLabel("Maximum age").selectOption("12");
  await panel.getByRole("button", { name: "Save age limit" }).click();
  await expect(panel.getByText("Age limit saved.")).toBeVisible();

  await page.goto("/api/hassio_ingress/profile-child/#/title/movie/41");
  await expect(page.getByText("Title unavailable for this account.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Shared Name" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Settings" })).toHaveCount(0);

  await page.goto(admin + "#/title/movie/41");
  await expect(page.getByRole("heading", { name: "Shared Name" })).toBeVisible();
});
