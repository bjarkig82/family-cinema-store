import { readFile } from "node:fs/promises";
import { expect, test, type Page } from "./fixture";

const source = "/api/hassio_ingress/transfer-source/";
const destination = "/api/hassio_ingress/transfer-destination/";
const sourceKey = "transfer-source-fixture-key";
const destinationKey = "transfer-destination-fixture-key";

function transfer(page: Page) {
  return page.getByRole("region", { name: "App state transfer" });
}

async function configureTmdb(page: Page, key: string) {
  const card = page.getByRole("region", { name: "TMDB", exact: true });
  await card.getByLabel("New provider key").fill(key);
  await card.getByRole("button", { name: "Add key" }).click();
  await expect(card.getByText("Configured", { exact: true })).toBeVisible();
}

test("an administrator transfers household state between installations after local reauthorization", async ({
  page, context, baseURL,
}) => {
  const origin = new URL(baseURL!).origin;
  await context.route(url => url.origin !== origin, route => {
    // The shared test fixture serves the Credits logo locally.
    if (route.request().url().startsWith("https://www.themoviedb.org/assets/v4/logos/")) return route.fallback();
    return route.abort();
  });
  await page.goto(source + "#/settings");
  await configureTmdb(page, sourceKey);
  await page.getByLabel("Appearance", { exact: true }).selectOption("light");
  await page.getByRole("button", { name: "Save settings", exact: true }).click();
  await expect(page.getByText("Settings saved.", { exact: true })).toBeVisible();
  const nav = page.getByRole("navigation");
  await nav.getByRole("link", { name: "Discover" }).click();
  await page.getByRole("link", { name: "Shared Name (2001)" }).first().click();
  await page.getByRole("button", { name: "Add to Watchlist" }).click();
  await expect(page.getByRole("button", { name: "Remove from Watchlist" })).toBeVisible();
  await nav.getByRole("link", { name: "Settings", exact: true }).click();
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    transfer(page).getByRole("button", { name: "Export state file" }).click(),
  ]);
  expect(download.suggestedFilename()).toBe("family-cinema-state.json");
  const filePath = await download.path();
  if (!filePath) throw new Error("The exported file was unavailable");
  const bytes = await readFile(filePath);
  expect(bytes.includes(sourceKey) || bytes.includes(destinationKey)).toBe(false);
  const file = { name: download.suggestedFilename(), mimeType: "application/json", buffer: bytes };

  const target = await context.newPage();
  const region = transfer(target);
  const confirm = region.getByRole("button", { name: "Confirm import" });
  await target.goto(destination + "#/settings");
  await expect(target.getByLabel("Appearance", { exact: true })).toHaveValue("auto");
  await region.getByLabel("Transfer file").setInputFiles(file);
  await expect(confirm).toHaveCount(0);
  await region.getByRole("button", { name: "Preview import" }).click();
  await expect(region).toContainText("Watchlist: 1");
  await expect(region).toContainText(/Configure TMDB on this destination, then preview the same file again/i);
  await expect(confirm).toHaveCount(0);
  const check = await context.newPage();
  await check.goto(destination + "#/watchlist");
  await expect(check.getByText("Your watchlist is empty")).toBeVisible();
  await check.close();

  await configureTmdb(target, destinationKey);
  await target.reload();
  await region.getByLabel("Transfer file").setInputFiles(file);
  await region.getByRole("button", { name: "Preview import" }).click();
  await expect(confirm).toBeEnabled();
  await expect(target.getByLabel("Appearance", { exact: true })).toHaveValue("auto");
  await confirm.click();
  await expect(region.getByText("State imported.", { exact: true })).toBeVisible();
  await target.reload();
  await expect(target.getByLabel("Appearance", { exact: true })).toHaveValue("light");
  const targetNav = target.getByRole("navigation");
  await targetNav.getByRole("link", { name: "Watchlist" }).click();
  await expect(target.getByRole("link", { name: /Shared Name/ })).toBeVisible();
  // A new catalogue request can succeed only with the destination's own fixture key.
  await targetNav.getByRole("link", { name: "Discover" }).click();
  await expect(target.getByRole("link", { name: "Shared Name (2020)" }).first()).toBeVisible();
});
