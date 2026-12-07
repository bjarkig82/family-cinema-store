import { expect, test } from "./fixture";

test("an administrator saves the demo clip, disconnects, and casts the local copy through Ingress", async ({ page, request }) => {
  const base = "/api/hassio_ingress/provider-fixture/";
  expect((await request.put(base + "api/settings/provider-keys/tmdb", {
    data: { key: "fixture-token" },
  })).ok()).toBe(true);

  await page.goto(base);
  await page.getByRole("link", { name: "Shared Name (2001)" }).click();
  await page.getByText("Viewing options & download sources", { exact: true }).click();
  await page.getByRole("button", { name: "Check availability" }).click();
  const source = page.getByRole("region", { name: "Demo provider" });
  await expect(source.getByText("Authorization required")).toBeVisible();
  await source.getByRole("link", { name: "Settings" }).click();
  await source.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(source.getByRole("status")).toHaveText("Connected");

  const nav = page.getByRole("navigation");
  await nav.getByRole("link", { name: "Discover" }).click();
  await page.getByRole("link", { name: "Shared Name (2001)" }).click();
  await page.getByText("Viewing options & download sources", { exact: true }).click();
  await page.getByRole("button", { name: "Check availability" }).click();
  await source.getByRole("button", { name: "Save for later" }).click();
  await expect(page.getByRole("heading", { name: "Downloads", exact: true })).toBeVisible();
  await expect(page.getByText("completed", { exact: true })).toBeVisible({ timeout: 15000 });

  await nav.getByRole("link", { name: "Settings" }).click();
  await source.getByRole("button", { name: "Disconnect" }).click();
  await expect(source.getByRole("status")).toHaveText("Disconnected");
  await nav.getByRole("link", { name: "Library" }).click();
  const file = page.getByRole("row").filter({ hasText: "Family Cinema demo.mp4" });
  await expect(file).toContainText("ready");
  await page.getByRole("combobox", { name: "Cast receiver" }).selectOption("cast-registry");
  const started = page.waitForResponse(res => res.url().endsWith("/api/playback/start"));
  await file.getByRole("button", { name: "Cast", exact: true }).click();
  const response = await started;
  expect(response.status()).toBe(201);
  expect(await response.json()).toMatchObject({ receiver_id: "media_player.screen", status: "starting" });
});
