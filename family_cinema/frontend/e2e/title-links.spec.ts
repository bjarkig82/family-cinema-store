import { expect, test, type Page } from "./fixture";

const panel = "/app/local_family_cinema";
const ingress = "/api/hassio_ingress/catalogue-fixture/";

async function mockPanel(page: Page) {
  await page.route(`**${panel}*`, (route) =>
    route.fulfill({
      contentType: "text/html",
      body: `<!doctype html><title>Home Assistant</title>
        <iframe title="Family Cinema" src="${ingress}" style="width:100%;height:95vh"></iframe>`,
    }),
  );
  return page.frameLocator('iframe[title="Family Cinema"]');
}

test("a title survives a Home Assistant refresh and opens from a shared link", async ({
  page, request, browser,
}) => {
  const setup = await request.put(ingress + "api/settings/provider-keys/tmdb", {
    data: { key: "fixture-token" },
  });
  expect(setup.ok()).toBe(true);
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
  const cinema = await mockPanel(page);
  await page.goto(panel + "?existing=1");
  await expect(page).toHaveTitle("Home Assistant");
  await cinema.getByRole("link", { name: "Shared Name (2001)" }).click();
  const title = cinema.getByRole("heading", { name: "Shared Name", level: 1 });
  await expect(title).toBeVisible();
  await expect(page).toHaveURL(/existing=1&family_cinema_title=%2Ftitle%2Fmovie%2F41$/);

  await page.goBack();
  await expect(cinema.getByRole("heading", { name: "Discover", exact: true })).toBeVisible();
  await expect(page).toHaveURL(/\?existing=1$/);
  await page.goForward();
  await expect(title).toBeVisible();
  await expect(page).toHaveURL(/family_cinema_title=/);
  await page.reload();
  await expect(title).toBeVisible();

  await cinema.getByRole("button", { name: "Copy title link" }).click();
  await expect(cinema.getByRole("status").filter({ hasText: "Link copied." })).toBeVisible();
  const link = await page.evaluate(() => navigator.clipboard.readText());
  expect(link).toBe(new URL(panel + "?family_cinema_title=%2Ftitle%2Fmovie%2F41", page.url()).href);

  const recipient = await browser.newPage({ viewport: { width: 390, height: 844 } });
  try {
    await recipient.addInitScript(() => {
      Object.defineProperty(navigator, "clipboard", { value: undefined });
    });
    const shared = await mockPanel(recipient);
    await recipient.goto(link);
    await expect(shared.getByRole("heading", { name: "Shared Name", level: 1 })).toBeVisible();
    await shared.getByRole("button", { name: "Copy title link" }).click();
    await expect(shared.getByRole("textbox", { name: "Copy this link manually" })).toHaveValue(link);
    await shared.getByRole("link", { name: "Back to Discover" }).click();
    await expect(recipient).toHaveURL(new URL(panel, link).href);
    await recipient.reload();
    await expect(shared.getByRole("heading", { name: "Discover", exact: true })).toBeVisible();
  } finally {
    await recipient.close();
  }
});
