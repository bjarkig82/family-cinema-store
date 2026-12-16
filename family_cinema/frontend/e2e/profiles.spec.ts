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
