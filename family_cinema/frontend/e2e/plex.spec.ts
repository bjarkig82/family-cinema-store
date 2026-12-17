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

  await account.getByRole("button", { name: "Enable Plex casting for this profile" }).click();
  await expect(account.getByRole("link", { name: "Authorize Plex casting" })).toBeVisible();
  await account.getByRole("button", { name: "Check Cast authorization" }).click();
  await expect(account.getByText("Plex casting is enabled for this profile.")).toBeVisible();

  const viewer = await context.newPage();
  await viewer.goto(viewerTitle);
  await viewer.getByRole("button", { name: "Watch on TV" }).click();
  await viewer.getByLabel("Streaming service").selectOption("plex");
  const open = viewer.getByRole("link", { name: "Open in Plex" });
  await expect(open).toHaveAttribute("href", item);
  await expect(viewer.getByLabel("Playback target")).toHaveCount(0);
  const [plex] = await Promise.all([viewer.waitForEvent("popup"), open.click()]);
  await expect(plex).toHaveURL(item);

  await page.goto("/api/hassio_ingress/plex-admin/#/title/movie/42");
  await page.getByRole("button", { name: "Watch on TV" }).click();
  await page.getByLabel("Streaming service").selectOption("plex");
  await page.getByLabel("Playback target").selectOption("cast-registry");
  await page.getByRole("button", { name: "Cast movie", exact: true }).click();
  await page.getByRole("link", { name: "Open Now Playing" }).click();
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
  await expect(viewer.getByRole("option", { name: "Plex" })).toHaveCount(0);
});
