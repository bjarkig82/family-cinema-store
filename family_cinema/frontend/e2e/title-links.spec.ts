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
  await cinema.getByRole("link", { name: "Shared Name (2001)" }).first().click();
  const title = cinema.getByRole("heading", { name: "Shared Name", level: 1 });
  await expect(title).toBeVisible();
  await expect(page).toHaveURL(/existing=1&family_cinema_title=%2Ftitle%2Fmovie%2F41$/);

  await page.goBack();
  await expect(cinema.getByRole("heading", { name: "Discover", exact: true })).toBeVisible();
  await expect(page).toHaveURL(/\?existing=1$/);
  await page.goForward();
  await expect(title).toBeVisible();
  await expect(page).toHaveURL(/family_cinema_title=/);
  await cinema.getByRole("link", { name: "Back to Discover" }).click();
  await expect(cinema.getByRole("region", { name: "Popular now" })
    .getByRole("link", { name: "Shared Name (2001)" })).toBeFocused();
  await expect(page).toHaveURL(/\?existing=1$/);
  await page.goForward();
  await expect(title).toBeVisible();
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

test("title Back returns to Continue Watching, Watchlist, Watch history, Local library, and Now Playing", async ({ page, request }) => {
  await expect(await request.put(ingress + "api/settings/provider-keys/tmdb", {
    data: { key: "fixture-token" },
  })).toBeOK();
  const detail = await request.get(ingress + "api/titles/movie/41");
  await expect(detail).toBeOK();
  const movie = await detail.json();
  const history = {
    ref: movie.ref, title: movie.title, status: "partial", position: 25, duration: 100,
    updated_at: "2026-12-15T18:30:00Z", manual: false,
  };
  const localFile = {
    id: "1".repeat(32), ref: movie.ref, name: "Shared Name.mp4", state: "ready", size: 6000,
    created_at: "2026-12-15T18:30:00Z", cast_candidate: true,
  };
  const session = {
    ref: movie.ref, id: "current", receiver_name: "Lounge TV", status: "playing", controls: [],
    position: 25, duration: 100, volume: null, muted: null, message: null,
  };
  let saved = true;
  await page.route("**/catalogue-fixture/api/**", route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/api/watchlist")) return route.fulfill({ json: saved ? [movie] : [] });
    if (url.pathname.endsWith("/api/progress/history")) {
      return route.fulfill({ json: url.searchParams.has("status") || url.searchParams.has("cursor")
        ? { items: [history], next_cursor: null }
        : { items: [{ ...history, title: "Previous title" }], next_cursor: "next" } });
    }
    if (url.pathname.endsWith("/api/library")) return route.fulfill({ json: [localFile] });
    if (url.pathname.endsWith("/api/flixtor/now-playing")) {
      return route.fulfill({ json: [{ ...session, id: "other", receiver_name: "Bedroom TV" }, session] });
    }
    if (url.pathname.endsWith("/api/plex/now-playing")) return route.fulfill({ json: [] });
    return route.fallback();
  });

  const cinema = await mockPanel(page);
  await page.goto(panel);
  const nav = cinema.getByRole("navigation", { name: "Main navigation" });
  const title = cinema.getByRole("heading", { name: "Shared Name", exact: true, level: 1 });
  const continueLink = cinema.getByRole("region", { name: "Continue watching" }).getByRole("link", { name: "Shared Name" });
  await continueLink.click();
  await expect(title).toBeVisible();
  await cinema.getByRole("link", { name: "Back to Discover" }).click();
  await expect(continueLink).toBeFocused();

  await nav.getByRole("link", { name: "Watchlist" }).click();
  await cinema.getByRole("link", { name: "Shared Name (2001)" }).first().click();
  await expect(title).toBeVisible();
  saved = false;
  await cinema.getByRole("link", { name: "Back", exact: true }).click();
  await expect(cinema.getByText("Your watchlist is empty")).toBeVisible();

  await nav.getByRole("link", { name: "Watch history" }).click();
  await cinema.getByRole("button", { name: "Next" }).click();
  const historyLink = cinema.getByRole("link", { name: "Shared Name", exact: true });
  await historyLink.click();
  await expect(title).toBeVisible();
  await page.goBack();
  await expect(cinema.getByText("Page 2", { exact: true })).toBeVisible();
  await expect(historyLink).toBeFocused();
  await cinema.getByRole("button", { name: "Previous" }).click();
  await expect(cinema.getByRole("link", { name: "Previous title" })).toBeVisible();

  await nav.getByRole("link", { name: "Local library" }).click();
  const search = cinema.getByRole("searchbox", { name: "Search library" });
  const kind = cinema.getByRole("combobox", { name: "Type" });
  const sort = cinema.getByRole("combobox", { name: "Sort" });
  await search.fill("Shared");
  await kind.selectOption("movie");
  await sort.selectOption("size");
  const libraryLink = cinema.getByRole("link", { name: "Movie #41", exact: true });
  await libraryLink.click();
  await expect(title).toBeVisible();
  await cinema.getByRole("link", { name: "Back", exact: true }).click();
  await expect(search).toHaveValue("Shared");
  await expect(kind).toHaveValue("movie");
  await expect(sort).toHaveValue("size");
  await expect(libraryLink).toBeFocused();

  await nav.getByRole("link", { name: "Now Playing" }).click();
  const receiver = cinema.getByRole("combobox", { name: "Playback target" });
  await receiver.selectOption("current");
  await cinema.getByRole("link", { name: "Shared Name (2001)" }).first().click();
  await expect(title).toBeVisible();
  await cinema.getByRole("link", { name: "Back", exact: true }).click();
  await expect(receiver).toHaveValue("current");
});
