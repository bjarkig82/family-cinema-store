import { expect, test } from "./fixture";

test("an administrator casts Plex and a household viewer can open the same shared item", async ({ page, context }) => {
  const item = "https://app.plex.tv/desktop/#!/server/friend/details?key=%2Flibrary%2Fmetadata%2F71";
  await context.route("https://app.plex.tv/**", route => route.fulfill({ body: "Plex fixture" }));
  const adminSettings = "/api/hassio_ingress/plex-admin/#/settings";
  const viewerTitle = "/api/hassio_ingress/plex-viewer/#/title/movie/42";
  await page.goto(adminSettings);
  const account = page.getByRole("region", { name: "Plex account" });
  await account.getByRole("button", { name: "Connect Plex" }).click();
  const authorize = account.getByRole("link", { name: "Continue to Plex sign-in" });
  await expect(authorize).toHaveAttribute("href", /^https:\/\/app\.plex\.tv\/auth#\?/);
  await account.getByRole("button", { name: "Check Plex connection" }).click();
  await expect(account.getByRole("status")).toHaveText("Connected");

  const adminTitle = "/api/hassio_ingress/plex-admin/#/title/movie/42";
  await page.goto(adminTitle);
  await page.getByRole("button", { name: "Watch on TV" }).click();
  await expect(page.getByRole("option", { name: "Plex", exact: true })).toBeEnabled();
  await page.getByLabel("Streaming service").selectOption("plex");
  await expect(page.getByText(/Enable Plex casting for this profile under Plex account/)).toBeVisible();
  await expect(page.getByLabel("Playback target")).toHaveCount(0);
  await page.getByRole("region", { name: "Watch on TV" }).getByRole("link", { name: "Settings" }).click();

  await account.getByRole("button", { name: "Enable Plex casting for this profile" }).click();
  await expect(account.getByRole("link", { name: "Authorize Plex casting" })).toBeVisible();
  await account.getByRole("button", { name: "Check Cast authorization" }).click();
  await expect(account.getByText("Plex casting is enabled for this profile.")).toBeVisible();

  const viewer = await context.newPage();
  await viewer.goto(viewerTitle);
  await viewer.getByRole("button", { name: "Watch on TV" }).click();
  await expect(viewer.getByRole("option", { name: "Plex", exact: true })).toBeEnabled();
  await viewer.getByLabel("Streaming service").selectOption("plex");
  const open = viewer.getByRole("link", { name: "Open in Plex" });
  await expect(open).toHaveAttribute("href", item);
  await expect(viewer.getByText("Choose a device from a Home Assistant profile with Plex casting enabled.")).toBeVisible();
  await expect(viewer.getByLabel("Playback target")).toHaveCount(0);
  const [plex] = await Promise.all([viewer.waitForEvent("popup"), open.click()]);
  await expect(plex).toHaveURL(item);

  await page.goto(adminTitle);
  await page.getByRole("button", { name: "Watch on TV" }).click();
  await expect(page.getByRole("option", { name: "Plex", exact: true })).toBeEnabled();
  await page.getByLabel("Streaming service").selectOption("plex");
  await page.getByLabel("Playback target").selectOption("cast-registry");
  await page.getByRole("button", { name: "Cast movie", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Now Playing" })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "Cinema · Playing" })).toBeVisible();
  await page.getByRole("button", { name: "Pause", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "Cinema · Paused" })).toBeVisible();
  await page.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "Cinema · Ended" })).toBeVisible();

  await page.goto(adminSettings);
  await account.getByRole("button", { name: "Disconnect Plex" }).click();
  await expect(account.getByRole("status").filter({ hasText: /^Disconnected$/ })).toBeVisible();
  await viewer.reload();
  await viewer.getByRole("button", { name: "Watch on TV" }).click();
  await expect(viewer.getByRole("option", { name: /^Plex/ })).toHaveCount(0);
});

test("uses the last Plex match across reloads and refreshes it on title load", async ({ page }) => {
  const item = "https://app.plex.tv/desktop/#!/server/friend/details?key=%2Flibrary%2Fmetadata%2F71";
  const lookupUrl = "**/api/plex/title/movie/42";
  const initial = Promise.withResolvers<object>();
  const refresh = Promise.withResolvers<object>();
  const afterRemoval = Promise.withResolvers<object>();
  const lookups = [initial.promise, refresh.promise, afterRemoval.promise];
  const missing = { status: "not_found", matches: [] };
  await page.route(lookupUrl, async route => {
    await route.fulfill({ json: await lookups.shift() ?? missing });
  });

  const firstLookup = page.waitForRequest(lookupUrl);
  await page.goto("/api/hassio_ingress/plex-viewer/#/title/movie/42");
  await firstLookup;
  const watch = page.getByRole("button", { name: "Watch on TV" });
  await expect(watch).toHaveAttribute("aria-expanded", "false");
  await watch.click();
  const select = page.getByLabel("Streaming service");
  const checking = select.getByRole("option", { name: "Plex · Checking…" });
  await expect(checking).toBeDisabled();

  initial.resolve({ status: "found", matches: [{ url: item, server: "Shared Plex" }] });
  const plex = select.getByRole("option", { name: "Plex", exact: true });
  await expect(plex).toBeEnabled();
  const secondLookup = page.waitForRequest(lookupUrl);
  await page.reload();
  await secondLookup;
  await expect(watch).toHaveAttribute("aria-expanded", "false");
  await watch.click();
  await expect(plex).toBeEnabled();
  await select.selectOption("plex");
  const link = page.getByRole("link", { name: "Open in Plex" });
  await expect(link).toHaveAttribute("href", item);

  refresh.resolve(missing);
  await expect(plex).toHaveCount(0);
  await expect(link).toHaveCount(0);

  const thirdLookup = page.waitForRequest(lookupUrl);
  await page.reload();
  await thirdLookup;
  await watch.click();
  await expect(checking).toBeDisabled();
  afterRemoval.resolve(missing);
});
