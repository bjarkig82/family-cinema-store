import { test as base, expect } from "@playwright/test";

export { expect, type Page } from "@playwright/test";

/** Discover opens on browse rows; this opens the full Popular now grid with its filters and scored cards. */
export async function openDiscoverGrid(page: import("@playwright/test").Page) {
  await page.getByRole("button", { name: "See all Popular now" }).click();
  await expect(page.getByRole("button", { name: "Back to browse" })).toBeVisible();
}

// Keep browser tests offline while checking what the configured Credits image sends.
export const test = base.extend({
  context: async ({ context }, use) => {
    await context.route("https://www.themoviedb.org/assets/v4/logos/**", async route => {
      expect(await route.request().headerValue("referer")).toBeNull();
      await route.fulfill({
        contentType: "image/svg+xml",
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="2"/>',
      });
    });
    await use(context);
  },
});
