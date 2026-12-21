import { expect, test } from "./fixture";

test("admin connects Jellyfin, sees the movie under Watch on TV and casts it", async ({ page }) => {
  await page.goto("/api/hassio_ingress/jellyfin-admin/#/settings");
  const server = page.getByRole("region", { name: "Jellyfin server" });
  await server.getByLabel("Server address").fill("http://jellyfin.fixture.home:8096");
  await server.getByLabel("Username").fill("fixture-family");
  await server.getByLabel("Password", { exact: true }).fill("synthetic-password");
  await server.getByRole("button", { name: "Sign in" }).click();
  await expect(server.getByRole("status").filter({ hasText: "Fixture Jellyfin" })).toBeVisible();
  await expect(server.getByText("Not encrypted (local network)")).toBeVisible();

  await page.goto("/api/hassio_ingress/jellyfin-admin/#/title/movie/42");
  await page.getByRole("button", { name: "Watch on TV" }).click();
  await expect(page.getByRole("option", { name: "Jellyfin", exact: true })).toBeEnabled();
  await page.getByLabel("Streaming service").selectOption("jellyfin");
  await expect(page.getByRole("link", { name: /^Open in Jellyfin/ })).toHaveCount(2);
  await page.getByLabel("Playback target").selectOption("cast-registry");
  await page.getByRole("button", { name: "Cast movie", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Now Playing" })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "Cinema · Playing" })).toBeVisible();
  await page.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "Cinema · Ended" })).toBeVisible();
});
