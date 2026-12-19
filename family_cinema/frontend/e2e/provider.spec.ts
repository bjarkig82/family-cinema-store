import { expect, test } from "./fixture";

test("an administrator saves the demo clip, disconnects, and casts the local copy through Ingress", async ({ page, request }) => {
  const base = "/api/hassio_ingress/provider-fixture/";
  expect((await request.put(base + "api/settings/provider-keys/tmdb", {
    data: { key: "fixture-token" },
  })).ok()).toBe(true);

  await page.goto(base);
  await page.getByRole("link", { name: "Shared Name (2001)" }).first().click();
  await page.getByText("Viewing options & download sources", { exact: true }).click();
  await page.getByRole("button", { name: "Check availability" }).click();
  const source = page.getByRole("region", { name: "Demo provider" });
  await expect(source.getByText("Needs sign-in")).toBeVisible();
  const nav = page.getByRole("navigation");
  await nav.getByRole("link", { name: "Settings" }).click();
  await expect(page.getByRole("heading", { name: "App state transfer" })).toBeVisible();
  await expect(source).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Media providers" })).toHaveCount(0);
  const connect = await request.post(base + "api/settings/providers/mock/connect");
  expect(connect.ok()).toBe(true);
  expect(await connect.json()).toMatchObject({ status: "connected" });

  await nav.getByRole("link", { name: "Discover" }).click();
  await page.getByRole("link", { name: "Shared Name (2001)" }).first().click();
  await page.getByText("Viewing options & download sources", { exact: true }).click();
  await page.getByRole("button", { name: "Check availability" }).click();
  await source.getByRole("button", { name: "Save for later" }).click();
  await expect(page.getByRole("heading", { name: "Downloads", exact: true })).toBeVisible();
  await expect(page.getByText("completed", { exact: true })).toBeVisible({ timeout: 15000 });

  const disconnect = await request.post(base + "api/settings/providers/mock/disconnect");
  expect(disconnect.ok()).toBe(true);
  expect(await disconnect.json()).toMatchObject({ status: "disconnected" });
  await nav.getByRole("link", { name: "Library" }).click();
  const file = page.getByRole("row").filter({ hasText: "Family Cinema demo.mp4" });
  await expect(file).toContainText("ready");
  await page.getByRole("combobox", { name: "Cast receiver" }).selectOption("cast-registry");
  const started = page.waitForResponse(res => res.url().endsWith("/api/playback/start"));
  await file.getByRole("button", { name: "Cast", exact: true }).click();
  const response = await started;
  expect(response.status()).toBe(201);
  expect(await response.json()).toMatchObject({ receiver_id: "media_player.screen", status: "starting" });
  await expect(page.getByRole("heading", { name: "Now Playing" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Now Playing" }).getByRole("link", { name: /Shared Name/ })).toBeVisible();
});
