import { chromium, expect, test as baseTest, type BrowserContext, type Locator, type Page } from "@playwright/test";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

const base = "/api/hassio_ingress/provider-fixture/";
const provider = "https://provider.example.test";
const homepage = provider + "/";
const titlePage = provider + "/films/shared-name-2001";

// The fixture owns this synthetic flag. The test observes only the rendered UI.
const providerPage = `<!doctype html><html lang="en"><title>Fixture provider</title>
<h1>Fixture provider</h1><p role="status"></p><button></button>
<script>
  const key = "fixture-signed-in";
  const button = document.querySelector("button");
  function render() {
    const active = localStorage.getItem(key) === "yes";
    document.querySelector('[role="status"]').textContent = active ? "Signed in" : "Signed out";
    button.textContent = active ? "Sign out" : "Sign in";
  }
  button.onclick = () => {
    if (localStorage.getItem(key) === "yes") localStorage.removeItem(key);
    else localStorage.setItem(key, "yes");
    render();
  };
  render();
</script></html>`;

const test = baseTest.extend<{ launchProfile: () => Promise<BrowserContext> }>({
  launchProfile: async ({ baseURL }, use) => {
    const dir = await mkdtemp(join(tmpdir(), "cinema-provider-test-"));
    let context: BrowserContext | undefined;
    try {
      await use(async () => {
        await context?.close();
        context = await chromium.launchPersistentContext(dir, {
          // Ubuntu hosted runners include a sandbox profile for the system Chrome installation.
          channel: process.env.GITHUB_ACTIONS === "true" && process.platform === "linux" ? "chrome" : undefined,
          baseURL, chromiumSandbox: true, serviceWorkers: "block",
        });
        return context;
      });
    } finally {
      await context?.close();
      await rm(dir, { recursive: true, force: true });
    }
  },
});

test("explicit provider links open new tabs without an opener or referrer and preserve provider sign-in", async ({
  launchProfile, request, baseURL,
}) => {
  const visits: string[] = [];
  const localOrigin = new URL(baseURL!).origin;
  async function openApp(url: string) {
    const context = await launchProfile();
    await context.route("**/*", async route => {
      const req = route.request();
      if (new URL(req.url()).origin === localOrigin) return route.continue();
      if (![homepage, titlePage].includes(req.url())) return route.abort();
      expect(req.isNavigationRequest()).toBe(true);
      expect(req.method()).toBe("GET");
      expect(await req.headerValue("referer")).toBeNull();
      visits.push(req.url());
      return route.fulfill({ contentType: "text/html; charset=utf-8", body: providerPage });
    });
    const page = context.pages()[0];
    await page.goto(url);
    return page;
  }

  async function open(page: Page, link: Locator, destination: string) {
    await expect(link).toHaveAttribute("href", destination);
    const before = page.url();
    const [tab] = await Promise.all([page.context().waitForEvent("page"), link.click()]);
    await expect(tab).toHaveURL(destination);
    await expect(tab.getByRole("heading", { name: "Fixture provider" })).toBeVisible();
    expect(await tab.evaluate(() => window.opener === null && document.referrer === "")).toBe(true);
    await expect(page).toHaveURL(before);
    return tab;
  }

  expect((await request.put(base + "api/settings/provider-keys/tmdb", {
    data: { key: "fixture-token" },
  })).ok()).toBe(true);
  let page = await openApp(base + "#/settings");
  let website = page.getByRole("region", { name: "Provider website" });
  await website.getByRole("textbox", { name: "Provider homepage URL" }).fill(homepage);
  await website.getByRole("button", { name: "Save homepage" }).click();
  const homeLink = website.getByRole("link", { name: /Open homepage/i });
  await expect(homeLink).toBeVisible();
  expect(visits).toEqual([]);
  const home = await open(page, homeLink, homepage);
  await expect(home.getByRole("status")).toHaveText("Signed out");
  await home.getByRole("button", { name: "Sign in" }).click();
  await expect(home.getByRole("status")).toHaveText("Signed in");
  await home.close();

  await page.getByRole("navigation").getByRole("link", { name: "Discover" }).click();
  await page.getByRole("link", { name: "Shared Name (2001)" }).click();
  await website.getByRole("textbox", { name: "Title page URL" }).fill(titlePage);
  await website.getByRole("button", { name: "Save title page" }).click();
  await expect(website.getByRole("link", { name: /Open title page/i })).toBeVisible();
  page = await openApp(page.url());
  website = page.getByRole("region", { name: "Provider website" });
  const titleLink = website.getByRole("link", { name: /Open title page/i });
  await expect(titleLink).toHaveAttribute("href", titlePage);
  expect(visits).toEqual([homepage]);
  const title = await open(page, titleLink, titlePage);
  await expect(title.getByRole("status")).toHaveText("Signed in");
  await title.getByRole("button", { name: "Sign out" }).click();
  await expect(title.getByRole("status")).toHaveText("Signed out");
  await title.close();

  page = await openApp(base);
  await page.getByRole("link", { name: "Shared Name (2020)" }).click();
  website = page.getByRole("region", { name: "Provider website" });
  const laterHomeLink = website.getByRole("link", { name: /Open homepage/i });
  await expect(laterHomeLink).toBeVisible();
  await expect(website.getByRole("link", { name: /Open title page/i })).toHaveCount(0);
  const nextVisit = await open(page, laterHomeLink, homepage);
  await expect(nextVisit.getByRole("status")).toHaveText("Signed out");
  expect(visits).toEqual([homepage, titlePage, homepage]);
});
