import { expect, test, type Page } from "./fixture";

// Synthetic responses keep layout and navigation checks independent of providers.
const root = "/api/hassio_ingress/fake-session/";
const attribution = {
  provider: "tmdb",
  source_url: "https://www.themoviedb.org/",
  notice: "This product uses the TMDB API but is not endorsed or certified by TMDB.",
};
const names = [
  "The Lantern Trail",
  "The Extraordinary Journey of the Lantern Keepers Across the Endless Mountain Range",
  "Sky Crest",
  "The River Keepers",
  "Orbit Bound",
  "Meadowbrook Summer",
  "The Hidden Atlas",
];
const titles = names.map((title, index) => ({
  title,
  ref: { kind: "movie", tmdb_id: 101 + index },
  year: 2024,
  overview: "A fictional family follows a map into the mountains.",
  poster_url: `https://image.tmdb.org/t/p/w500/layout-${index}.png`,
  backdrop_url: `https://image.tmdb.org/t/p/w780/layout-${index}.png`,
  runtime_minutes: 118,
  genres: [{ name: "Adventure" }],
  credits: [],
  seasons: [],
  attribution,
  source_url: `https://www.themoviedb.org/movie/${101 + index}`,
}));

async function openDiscover(page: Page, { grid = true } = {}) {
  const catalogueRequests: string[] = [];
  await page.route("https://image.tmdb.org/**", route => route.fulfill({
    contentType: "image/svg+xml",
    body: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 600"><rect width="400" height="600" fill="#315c68"/></svg>',
  }));
  await page.route("**/fake-session/api/**", async route => {
    const url = new URL(route.request().url());
    const endpoint = url.pathname.split("fake-session/api/")[1];
    let body: unknown = [];
    if (endpoint === "profile") {
      body = { id: "fixture-admin", is_admin: true };
    } else if (endpoint === "settings") {
      body = {
        theme: "light", region: "US", availability_cache_hours: 24,
        completion_threshold: 95, retention_kind: "keep", retention_grace_seconds: 86400,
        retention_days: 30, media_root: "/media/family_cinema", storage_selection: "family_cinema",
        storage_warning_pct: 20, storage_reserve_pct: 10, storage_reserve_bytes: 2147483648,
        library_cap_bytes: null, preferred_receiver: null,
        provider_keys: { tmdb: true, omdb: true },
        acquisition: { flixtor: "unsupported", third_party: "disabled" },
      };
    } else if (endpoint === "catalogue/certifications") {
      body = { region: "US", options: [{ label: "G", order: 1 }, { label: "PG", order: 2 }] };
    } else if (endpoint === "catalogue/languages") {
      body = [{ code: "en", name: "English" }, { code: "is", name: "Icelandic" }];
    } else if (endpoint === "catalogue") {
      catalogueRequests.push(url.search);
      const query = (url.searchParams.get("q") ?? "").toLowerCase();
      const pageNumber = Number(url.searchParams.get("page"));
      const restricted = url.searchParams.has("max_certification");
      const matches = titles.filter(title => title.title.toLowerCase().includes(query));
      body = {
        items: restricted && pageNumber === 1 ? [] : matches,
        total_pages: restricted ? 2 : 1,
        page: pageNumber,
        limitations: restricted ? ["Content filters check this results page."] : [],
        attribution,
      };
    } else if (/^titles\/movie\/\d+\/ratings$/.test(endpoint)) {
      const missingMetacritic = endpoint.includes("/102/");
      body = [
        { source: "imdb", kind: "user", status: "known", value: 8.3, scale: 10,
          count: 123, provenance: "imdb_dataset", stale: true,
          fetched_at: "2026-03-01T03:00:00Z", source_url: "https://www.imdb.com/title/tt0000041/" },
        { source: "rotten_tomatoes", kind: "critic", status: "known", value: 94, scale: 100,
          source_url: "https://www.rottentomatoes.com/m/the_lantern_trail" },
        { source: "metacritic", kind: "critic", status: missingMetacritic ? "unknown" : "known",
          value: missingMetacritic ? null : 88, scale: 100,
          source_url: "https://www.metacritic.com/movie/the-lantern-trail/" },
        { source: "rotten_tomatoes", kind: "audience", status: "known", value: 99, scale: 100 },
        { source: "omdb", kind: "classification", status: "known", certification: "PG" },
      ];
    } else if (/^titles\/movie\/\d+$/.test(endpoint)) {
      body = titles.find(title => endpoint.endsWith("/" + title.ref.tmdb_id));
    } else if (endpoint.endsWith("/screenwise")) {
      body = null;
    } else if (endpoint === "settings/streaming") {
      body = { services: [], enabled_services: [], saved_links: [], can_manage: false };
    } else if (endpoint === "storage") {
      body = { total: 100000, free: 90000, managed: 0, warning: false, unavailable: false,
        selection: "family_cinema", available_roots: ["family_cinema"] };
    } else if (endpoint === "progress") {
      body = { status: "unwatched", position: 0, duration: 7080 };
    } else if (endpoint === "progress/history") {
      body = { items: [], next_cursor: null };
    }
    await route.fulfill({ json: body });
  });
  await page.goto(root);
  await expect(page.getByRole("heading", { name: "Discover", exact: true })).toBeVisible();
  await page.evaluate(async () => { await document.fonts.ready; });
  if (!grid) return catalogueRequests;
  await page.getByRole("button", { name: "See all Popular now" }).click();
  await expect(page.locator(".discover-card")).toHaveCount(titles.length);
  await expect(page.locator(".discover-rating.unavailable")).toHaveCount(1);
  return catalogueRequests;
}

async function cardGeometry(page: Page) {
  return page.locator(".discover-card").evaluateAll(cards => cards.map(card => {
    const bounds = card.getBoundingClientRect();
    return {
      x: bounds.x, y: bounds.y, bottom: bounds.bottom, width: bounds.width,
      titleY: card.querySelector("h3")!.getBoundingClientRect().y,
      yearY: card.querySelector(".discover-year")!.getBoundingClientRect().y,
      ratingsY: card.querySelector(".discover-ratings")!.getBoundingClientRect().y,
    };
  }));
}

async function expectNoHorizontalOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
}

test("Discover fits five equal desktop cards with aligned metadata and compact source scores", async ({ page }) => {
  // 1920px browser minus Home Assistant's outer rail leaves this app viewport.
  await page.setViewportSize({ width: 1665, height: 1080 });
  await openDiscover(page);
  const geometry = await cardGeometry(page);
  const firstRow = geometry.slice(0, 5);
  for (const metric of ["y", "width", "titleY", "yearY", "ratingsY"] as const) {
    const values = firstRow.map(card => card[metric]);
    expect(Math.max(...values) - Math.min(...values), metric).toBeLessThan(1);
  }
  expect(geometry[5].y).toBeGreaterThan(firstRow[0].bottom);
  const cards = page.locator(".discover-card");
  await expect(cards.first().locator("img")).toHaveAttribute("src", titles[0].poster_url);
  await expect(cards.first().getByRole("link", { name: "IMDb 8.3/10", exact: true })).toBeVisible();
  await expect(cards.first().getByRole("link", { name: "RT critics 94%", exact: true })).toBeVisible();
  await expect(cards.first().getByRole("link", { name: "Metacritic 88/100", exact: true })).toBeVisible();
  await expect(cards.nth(1).getByLabel("Metacritic rating unavailable", { exact: true })).toContainText("—");
  for (const card of await cards.all()) {
    await expect(card.locator(".discover-rating")).toHaveCount(3);
    await expect(card).not.toContainText(/123 votes|IMDb dataset|Stale|RT audience|OMDb|PG/);
    await expect(card.locator("time")).toHaveCount(0);
  }
  const ratingRows = await cards.first().locator(".discover-rating").evaluateAll(ratings =>
    ratings.map(rating => rating.getBoundingClientRect().y));
  expect(Math.max(...ratingRows) - Math.min(...ratingRows)).toBeLessThan(1);
  await expect(page.getByText("Information courtesy of IMDb (https://www.imdb.com). Used with permission.", { exact: true })).toHaveCount(1);
  await expectNoHorizontalOverflow(page);
});

test("Discover uses two columns at 390px without horizontal overflow", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openDiscover(page);
  const geometry = await cardGeometry(page);
  expect(Math.abs(geometry[0].y - geometry[1].y)).toBeLessThan(1);
  expect(geometry[1].x).toBeGreaterThan(geometry[0].x);
  expect(geometry[2].y).toBeGreaterThan(geometry[0].bottom);
  const longTitle = page.locator(".discover-card").nth(1);
  await expect(longTitle.getByRole("link", { name: names[1] + " (2024)", exact: true })).toBeVisible();
  const fit = await longTitle.locator(".discover-ratings").evaluate(row =>
    row.scrollWidth <= row.clientWidth);
  expect(fit).toBe(true);
  await expectNoHorizontalOverflow(page);
});

test("Discover falls back to readable single-column cards at 320px", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 740 });
  await openDiscover(page);
  const geometry = await cardGeometry(page);
  expect(Math.abs(geometry[0].x - geometry[1].x)).toBeLessThan(1);
  expect(geometry[1].y).toBeGreaterThan(geometry[0].bottom);
  const scoreSize = await page.locator(".discover-card").first().locator(".discover-rating strong").first()
    .evaluate(score => Number.parseFloat(getComputedStyle(score).fontSize));
  expect(scoreSize).toBeGreaterThanOrEqual(12);
  await expectNoHorizontalOverflow(page);
});

test("Discover restores search results with app Back and browser Back", async ({ page }) => {
  await page.setViewportSize({ width: 1665, height: 1080 });
  const catalogueRequests = await openDiscover(page);
  await page.getByRole("searchbox", { name: "Search titles" }).fill("Sky");
  await expect(page.locator(".discover-card")).toHaveCount(1);
  expect(catalogueRequests.some(query => new URLSearchParams(query).get("q") === "Sky")).toBe(true);
  await page.getByRole("link", { name: "Sky Crest (2024)", exact: true }).click();
  await expect(page).toHaveURL(/#\/title\/movie\/103$/);
  await expect(page.getByRole("heading", { name: "Sky Crest", exact: true, level: 1 })).toBeVisible();

  await page.goBack();
  await expect(page.getByRole("searchbox", { name: "Search titles" })).toHaveValue("Sky");
  await expect(page.locator(".discover-card")).toHaveCount(1);
  await expect(page.getByRole("link", { name: "Sky Crest (2024)", exact: true })).toBeFocused();

  await page.goForward();
  await expect(page.getByRole("heading", { name: "Sky Crest", exact: true, level: 1 })).toBeVisible();
  await page.getByRole("link", { name: "Back to Discover" }).click();
  await expect(page.getByRole("searchbox", { name: "Search titles" })).toHaveValue("Sky");
  await expect(page.locator(".discover-card")).toHaveCount(1);

  await page.getByRole("navigation", { name: "Main navigation" }).getByRole("link", { name: "Discover" }).click();
  await expect(page.getByRole("searchbox", { name: "Search titles" })).toHaveValue("");
  await expect(page.getByRole("region", { name: "Featured title" })).toBeVisible();
  await expect(page.locator(".discover-card")).toHaveCount(0);
});

test("Discover opens on a featured title and sideways rows that load lazily and restore focus on Back", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const catalogueRequests = await openDiscover(page, { grid: false });
  const hero = page.getByRole("region", { name: "Featured title" });
  await expect(hero.getByRole("heading", { name: names[0], exact: true })).toBeVisible();
  await expect(hero.getByRole("link", { name: "Details" })).toBeVisible();
  const popular = page.getByRole("region", { name: "Popular now" });
  await expect(popular.getByRole("link", { name: /\(2024\)$/ })).toHaveCount(titles.length);
  await expect(page.locator(".discover-rating")).toHaveCount(0);
  await expectNoHorizontalOverflow(page);

  const strip = popular.locator(".discover-row-strip");
  await popular.getByRole("button", { name: "Scroll Popular now forward" }).click();
  await expect.poll(() => strip.evaluate(element => element.scrollLeft)).toBeGreaterThan(0);
  const card = popular.getByRole("link", { name: "Meadowbrook Summer (2024)", exact: true });
  await card.focus();
  const preview = popular.locator(".row-card", { has: page.getByRole("link", { name: "Meadowbrook Summer (2024)" }) });
  await expect(preview.getByRole("img", { name: "IMDb 8.3/10", exact: true })).toBeVisible();
  await expect(preview.getByText("Information courtesy of IMDb (https://www.imdb.com). Used with permission.")).toBeVisible();

  const documentary = page.getByRole("region", { name: "Documentary" });
  await documentary.scrollIntoViewIfNeeded();
  await expect(documentary.getByRole("link", { name: /\(2024\)$/ })).toHaveCount(titles.length);
  expect(catalogueRequests.some(query => new URLSearchParams(query).getAll("genres").join() === "99")).toBe(true);

  await popular.scrollIntoViewIfNeeded();
  await card.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Meadowbrook Summer", level: 1 })).toBeVisible();
  await page.goBack();
  await expect(card).toBeFocused();
  await expect(card).toBeInViewport({ ratio: 0.5 });

  // A pointer on the poster opens the title even while its scores cover the middle.
  await strip.evaluate(element => { element.scrollLeft = 0; });
  await expect(popular.getByRole("button", { name: "Scroll Popular now back" })).toBeHidden();
  const first = popular.getByRole("link", { name: "The Lantern Trail (2024)", exact: true });
  await first.hover();
  await expect(popular.locator(".row-card", { has: page.getByRole("link", { name: "The Lantern Trail (2024)", exact: true }) })
    .locator(".row-card-preview")).toBeVisible();
  await first.click();
  await expect(page.getByRole("heading", { name: "The Lantern Trail", level: 1 })).toBeVisible();
});

test("Back restores a later sorted and filtered page after the catalogue loads", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 720 });
  const catalogueRequests = await openDiscover(page);
  const rating = page.getByRole("combobox", { name: "Maximum content rating (US)" });
  const sort = page.getByRole("combobox", { name: "Sort" });
  const language = page.getByRole("combobox", { name: "Original language" });
  await rating.selectOption("PG");
  await sort.selectOption("release_date.asc");
  await page.getByText("More filters", { exact: true }).click();
  await language.selectOption("is");
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.getByText("Page 2 of 2")).toBeVisible();
  const card = page.getByRole("link", { name: "Meadowbrook Summer (2024)", exact: true });
  await card.scrollIntoViewIfNeeded();
  const top = await card.evaluate(link => link.getBoundingClientRect().top);
  expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
  await card.click();
  await expect(page.getByRole("heading", { name: "Meadowbrook Summer", level: 1 })).toBeVisible();

  const requestCount = catalogueRequests.length;
  const ratingsReady = Promise.withResolvers<void>();
  const resultsReady = Promise.withResolvers<void>();
  await page.route("**/api/catalogue/certifications?**", async route => {
    await ratingsReady.promise;
    await route.fallback();
  });
  await page.route("**/api/catalogue?**", async route => {
    await resultsReady.promise;
    await route.fallback();
  });
  try {
    const waitForRatings = page.waitForRequest(request => request.url().includes("/api/catalogue/certifications?"));
    await page.getByRole("link", { name: "Back to Discover" }).click();
    await waitForRatings;
    await expect(sort).toHaveValue("release_date.asc");
    await expect(page.getByText("Loading catalogue…")).toBeVisible();
    const waitForResults = page.waitForRequest(request => request.url().includes("/api/catalogue?"));
    ratingsReady.resolve();
    const restored = new URL((await waitForResults).url()).searchParams;
    expect(Object.fromEntries(restored)).toMatchObject({
      page: "2", sort: "release_date.asc", max_certification: "PG", original_language: "is",
    });
    await expect(card).toHaveCount(0);
    resultsReady.resolve();
    await expect(page.getByText("Page 2 of 2")).toBeVisible();
    await expect(rating).toHaveValue("PG");
    await expect(language).toHaveValue("is");
    await expect(card).toBeInViewport({ ratio: 0.5 });
    await expect(card).toBeFocused();
    await expect.poll(() => card.evaluate((link, previousTop) =>
      Math.abs(link.getBoundingClientRect().top - previousTop), top)).toBeLessThan(5);
    expect(catalogueRequests.slice(requestCount)).toEqual(["?" + restored.toString()]);
  } finally {
    ratingsReady.resolve();
    resultsReady.resolve();
  }
});

for (const width of [1665, 390]) {
  test(`Discover combines advanced filters and pages past zero matches at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
    const catalogueRequests = await openDiscover(page);
    await expect(page).toHaveTitle(/Family Cinema/);
    const rating = page.getByRole("combobox", { name: "Maximum content rating (US)" });
    await rating.selectOption("PG");
    await page.getByText("More filters", { exact: true }).click();
    await page.getByRole("checkbox", { name: "Comedy", exact: true }).check();
    await page.getByRole("checkbox", { name: "Drama", exact: true }).check();
    await page.getByRole("spinbutton", { name: "From year" }).fill("2000");
    await page.getByRole("spinbutton", { name: "Through year" }).fill("2024");
    await page.getByRole("combobox", { name: "Original language" }).selectOption("is");
    await page.getByRole("spinbutton", { name: "Maximum runtime (minutes)" }).fill("110");
    await expectNoHorizontalOverflow(page);
    await page.getByText("More filters", { exact: true }).click();
    await page.getByRole("searchbox", { name: "Search titles" }).fill("Sky");
    await expect(page.getByRole("heading", { name: "Search results" })).toBeVisible();
    await expect(page.getByRole("combobox", { name: "Sort" })).toHaveValue("");
    await expect(page.getByText("No matches on this page. Try the next page or adjust your filters.")).toBeVisible();
    await expect(page.getByText("Content filters check this results page.")).toBeVisible();
    const activeFilters = page.getByRole("list", { name: "Active filters" });
    await expect(activeFilters).toContainText("US · PG or lower");
    await expect(activeFilters).toContainText("Icelandic");
    await page.getByRole("button", { name: "Next" }).click();
    await expect(page.getByRole("link", { name: "Sky Crest (2024)" })).toBeVisible();
    const filtered = new URLSearchParams(catalogueRequests.at(-1));
    expect(Object.fromEntries(filtered)).toMatchObject({
      page: "2", q: "Sky", max_certification: "PG", original_language: "is",
      from_year: "2000", to_year: "2024", max_runtime_minutes: "110",
    });
    expect(filtered.getAll("genres")).toEqual(["35", "18"]);
    expect(filtered.has("sort")).toBe(false);
    await rating.selectOption("G");
    await expect(page.getByText("Page 1 of 2")).toBeVisible();
    await page.getByRole("button", { name: "Clear all" }).click();
    await expect(page.getByRole("region", { name: "Popular now" })).toBeVisible();
    await expect(page.locator(".discover-card")).toHaveCount(0);
    await expect(activeFilters).toHaveCount(0);
    await expectNoHorizontalOverflow(page);
    expect(new URL(page.url()).pathname).toBe(root);
    expect(errors).toEqual([]);
  });
}
