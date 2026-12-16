import { expect, test } from "./fixture";

test("an administrator links Plex and a household viewer opens the exact shared item", async ({ page, context }) => {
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

  const viewer = await context.newPage();
  await viewer.goto(viewerTitle);
  await viewer.getByRole("button", { name: "Watch on TV" }).click();
  await viewer.getByLabel("Streaming service").selectOption("plex");
  const open = viewer.getByRole("link", { name: "Open in Plex" });
  await expect(open).toHaveAttribute("href", item);
  await expect(viewer.getByLabel("Playback target")).toHaveCount(0);
  const [plex] = await Promise.all([viewer.waitForEvent("popup"), open.click()]);
  await expect(plex).toHaveURL(item);

  await account.getByRole("button", { name: "Disconnect Plex" }).click();
  await expect(account.getByRole("status")).toHaveText("Disconnected");
  await viewer.reload();
  await viewer.getByRole("button", { name: "Watch on TV" }).click();
  await expect(viewer.getByRole("option", { name: "Plex" })).toHaveCount(0);
});
