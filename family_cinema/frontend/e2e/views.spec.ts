import { expect, test, type Page } from "./fixture";
import { mkdir } from "node:fs/promises";
import path from "node:path";

// Fictional metadata exists only inside intercepted browser requests.
const names = [
  "The Lantern Trail",
  "Sky Crest",
  "The River Keepers",
  "Orbit Bound",
  "Meadowbrook Summer",
  "The Hidden Atlas",
];
const attribution = {
  provider: "tmdb",
  source_url: "https://www.themoviedb.org/",
  notice:
    "This product uses the TMDB API but is not endorsed or certified by TMDB.",
};
const titles = names.map((title, i) => ({
  title,
  ref: { kind: "movie", tmdb_id: 101 + i },
  year: 2024,
  overview:
    "A teenager, an old lantern and a hand-drawn map lead a family across a forgotten mountain trail.",
  poster_url: "https://image.tmdb.org/t/p/w500/test" + (i + 1) + ".png",
  backdrop_url: "https://image.tmdb.org/t/p/w780/test" + (i + 1) + ".png",
  runtime_minutes: 118,
  genres: [{ name: "Adventure" }, { name: "Family" }],
  credits: [],
  seasons: [],
  attribution,
  source_url: "https://www.themoviedb.org/movie/" + (101 + i),
}));
const library = titles.slice(0, 5).map((t, i) => ({
  id: (i + 1).toString(16).padStart(32, "0"),
  ref: t.ref,
  name: t.title + ".mp4",
  size: 8400000000 - i * 520000000,
  state: "ready",
  cast_candidate: true,
  cast_reason: "Container eligible",
  protected: i === 4,
  created_at: "2025-01-14T12:00:00",
}));
const receiver = {
  entity_id: "media_player.lounge",
  name: "Living Room TV",
  registry_id: "lounge-registry",
  state: "idle",
  supported_features: 20995,
};
const apiRoot = "/api/hassio_ingress/fake-session/";
const screenshots = process.env.FAMILY_CINEMA_QA_DIR;
async function mockApi(page: Page, admin = true) {
  const settings = {
    theme: "auto",
    region: "US",
    availability_cache_hours: 24,
    completion_threshold: 95,
    retention_kind: "keep",
    retention_grace_seconds: 86400,
    retention_days: 30,
    media_root: "/media/family_cinema",
    storage_selection: "family_cinema",
    storage_warning_pct: 20,
    storage_reserve_pct: 10,
    storage_reserve_bytes: 2147483648,
    library_cap_bytes: null,
    preferred_receiver: {entity_id:receiver.entity_id, registry_id:receiver.registry_id},
    provider_keys: {
      tmdb: true,
      omdb: false,
    },
    acquisition: { flixtor: "unsupported", third_party: "disabled" },
  };
  let saved = titles.slice(1, 4);
  await page.route("https://image.tmdb.org/**", async (r) => {
    const id = Number(
      r
        .request()
        .url()
        .match(/test(\d+)/)?.[1],
    );
    if (screenshots) {
      await r.fulfill({
        path: path.join(
          screenshots,
          "art-" +
            (id === 1 && r.request().url().includes("w500") ? 7 : id) +
            ".png",
        ),
        contentType: "image/png",
      });
      return;
    }
    await r.fulfill({
      contentType: "image/svg+xml",
      body: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 6"><rect width="8" height="6" fill="#2d5566"/></svg>',
    });
  });
  await page.route("**/fake-session/api/**", async (r) => {
    const req = r.request();
    const endpoint = new URL(req.url()).pathname.split("fake-session/api/")[1];
    const title = titles.find((t) =>
      endpoint.startsWith("titles/movie/" + t.ref.tmdb_id),
    );
    let body: unknown;
    let status = 200;
    if (endpoint === "profile")
      body = admin ? {id: "fixture-admin", is_admin: true} : {id: "fixture-viewer", is_admin: false};
    else if (endpoint === "settings")
      body =
        req.method() === "PATCH"
          ? Object.assign(settings, req.postDataJSON())
          : settings;
      else if (endpoint === "settings/streaming")
        body = { services: [{ id: "netflix", name: "Netflix" }], enabled_services: [], saved_links: [], can_manage: true };
      else if (endpoint === "settings/flixtor")
        body = { enabled: false, email: null, password_saved: false, status: "disabled", last_successful_connection_at: null, can_manage: true };
      else if (endpoint === "settings/plex")
        body = { status: "disconnected", can_manage: true, authorization_url: null };
      else if (endpoint === "settings/jellyfin")
        body = { status: "disconnected", can_manage: true };
      else if (endpoint === "settings/imdb-cache")
        body = { enabled: false, status: "disabled", rows: 0, can_manage: true };
      else if (endpoint === "settings/providers")
        body = [];
      else if (endpoint === "settings/age-limits")
        body = { roster_available: true, accounts: [] };
      else if (endpoint === "catalogue/certifications")
        body = { region: "US", options: [] };
      else if (endpoint === "catalogue/languages")
        body = [];
      else if (endpoint === "catalogue")
      body = {
        items: titles,
        total_pages: 1,
        page: 1,
        total_results: 6,
        limitations: [],
        attribution,
      };
    else if (endpoint.endsWith("/ratings"))
      body = [
        {
          source: "imdb",
          kind: "user",
          status: "known",
          value: 8.1,
          scale: 10,
          count: 21368,
          attribution: "IMDb",
          source_url: "https://www.imdb.com/",
        },
        {
          source: "rotten_tomatoes",
          kind: "critic",
          status: "known",
          value: 92,
          scale: 100,
          count: 164,
          attribution: "Rotten Tomatoes",
          source_url: "https://www.rottentomatoes.com/",
        },
        { source: "rotten_tomatoes", kind: "audience", status: "unknown" },
        {
          source: "common_sense_media",
          kind: "age_guidance",
          status: "known",
          recommended_age: 10,
          descriptors: [
            "Mild peril and action",
            "Infrequent mild language",
            "Themes of loss, courage and family",
          ],
          attribution: "Common Sense Media",
          source_url: "https://www.commonsensemedia.org/",
        },
      ];
    else if (title) body = title;
    else if (endpoint === "watchlist") body = saved;
    else if (endpoint.startsWith("watchlist/")) {
      saved =
        req.method() === "PUT"
          ? [...saved, titles[0]]
          : saved.filter((t) => !endpoint.endsWith("/" + t.ref.tmdb_id));
      status = 204;
    } else if (endpoint === "storage")
      body = {
        total: 2000000000000,
        free: 390000000000,
        managed: 36000000000,
        warning: true,
        unavailable: false,
        selection: "family_cinema",
        available_roots: ["family_cinema"],
      };
    else if (endpoint === "library") body = library;
    else if (endpoint === "progress")
      body = { status: "partial", position: 1200, duration: 7080 };
    else if (endpoint === "progress/history")
      body = { items: [], next_cursor: null };
    else if (endpoint === "receivers")
      body = [
        receiver,
        { ...receiver, entity_id: "media_player.bedroom", registry_id: "bedroom-registry", name: "Bedroom TV" },
      ];
    else if (endpoint === "jobs")
      body = [
        {
          id: library[0].id,
          ref: library[0].ref,
          status: "running",
          received_bytes: 1300000000,
          expected_bytes: 8400000000,
          source_id: "authorized-fixture",
          intent: "watch_and_save",
        },
        {
          id: library[1].id,
          ref: library[1].ref,
          status: "failed",
          received_bytes: 210000,
          expected_bytes: null,
          source_id: "authorized-fixture",
          intent: "save_for_later",
          error: "Transfer interrupted; retry explicitly",
        },
      ];
    else if (endpoint.startsWith("availability"))
      body = [
        {
          provider: "tmdb",
          region: "US",
          status: "not_checked",
          qualities: null,
          offers: [],
        },
        {
          provider: "flixtor",
          region: "US",
          status: "unsupported",
          offers: [],
        },
      ];
    else if (endpoint.startsWith("flixtor/title/"))
      body = { status: "not_configured", url: null };
    else if (endpoint.startsWith("plex/title/") || endpoint.startsWith("jellyfin/title/"))
      body = { status: "disconnected", matches: [] };
    else if (endpoint === "playback" || endpoint === "retention/preview")
      body = [];
    else throw new Error("Unmocked API path " + endpoint);
    await r.fulfill({
      status,
      contentType: "application/json",
      body: status === 204 ? "" : JSON.stringify(body),
    });
  });
}
test("a household member can cast from the library on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await mockApi(page, false);
  await page.goto(apiRoot + "#/library");
  const row = page.getByRole("row", { name: new RegExp(library[0].name) });
  await expect(row.getByRole("button", { name: "Cast" })).toBeVisible();
  await expect(row.getByRole("cell", { name: /GB/ })).toBeVisible();
  await expect(page.getByRole("columnheader", { name: "Date added" })).toBeHidden();
});
for (const [size, width, height] of [
  ["desktop", 1536, 1024],
  ["tablet", 820, 1180],
  ["phone", 390, 844],
] as const) {
  test(
    size +
      " supports app navigation and an explicit theme change",
    async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
      await mockApi(page);
      const pageErrors: string[] = [];
      page.on("pageerror", (e) => pageErrors.push(e.message));
      page.on("requestfailed", req => {
        // Navigation intentionally aborts old route polls and image requests.
        if (req.failure()?.errorText !== "net::ERR_ABORTED") pageErrors.push(req.url());
      });
      page.on("response", res => {
        if (res.status() >= 400) pageErrors.push(res.status() + " " + res.url());
      });
      async function capture(view: string) {
        await expect(page.locator("html")).toHaveAttribute(
          "data-theme",
          "dark",
        );
        expect(
          await page.evaluate(
            () => document.documentElement.scrollWidth <= innerWidth,
          ),
        ).toBe(true);
        await page.evaluate(async () => {
          await Promise.all(
            Array.from(document.images, (img) =>
              img.decode().catch(() => null),
            ),
          );
        });
        if (screenshots) {
          await mkdir(screenshots, { recursive: true });
          await page.screenshot({
            path: path.join(screenshots, size + "-" + view + ".png"),
            fullPage: true,
            animations: "disabled",
          });
        }
      }
      await page.goto(apiRoot);
      await expect(
        page.getByRole("link", { name: /The Lantern Trail/ }).first(),
      ).toBeVisible();
      await capture("discover");
      await page.getByRole("link", { name: /The Lantern Trail/ }).first().click();
      await expect(
        page.getByRole("heading", { name: names[0], exact: true }),
      ).toBeVisible();
      await expect(page.getByText("Mild peril and action")).toBeVisible();
      await capture("details");
      await page.getByRole("button", { name: "Add to Watchlist" }).click();
      for (const [label, view] of [
        ["Watchlist", "watchlist"],
        ["Watch history", "watch-history"],
        ["Local library", "library"],
        ["Downloads", "downloads"],
        ["Settings", "settings"],
      ]) {
        await page
          .getByRole("navigation")
          .getByRole("link", { name: label, exact: true })
          .click();
        await expect(
          page.getByRole("heading", { name: label, exact: true }),
        ).toBeVisible();
        if (view === "watchlist")
          await expect(
            page.getByRole("link", { name: /The Lantern Trail/ }),
          ).toBeVisible();
        if (view === "library")
          await expect(page.getByText(library[0].name)).toBeVisible();
        if (view === "downloads")
          await expect(
            page.getByRole("button", { name: "Cancel transfer" }),
          ).toBeVisible();
        if (view === "settings") {
          await expect(page.getByLabel("Storage root")).toBeVisible();
          const logo = page.getByRole("region", { name: "Credits" }).getByRole("img", { name: "TMDB" });
          await logo.scrollIntoViewIfNeeded();
          await expect.poll(() => logo.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0);
        }
        await capture(view);
      }
      await page
        .getByLabel("Appearance", { exact: true })
        .selectOption("light");
      await page
        .getByRole("button", { name: "Save settings", exact: true })
        .click();
      await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
      if (screenshots)
        await page.screenshot({
          path: path.join(screenshots, size + "-settings-light.png"),
          fullPage: true,
        });
      expect(pageErrors).toEqual([]);
    },
  );
}

test("imports an owned file once and recovers the original operation after reload", async ({
  page,
}) => {
  await mockApi(page);
  let uploads = 0;
  let checks = 0;
  let operation = "";
  let published = false;
  await page.route("**/fake-session/api/library/import?*", async (route) => {
    uploads++;
    const url = new URL(route.request().url());
    operation = url.searchParams.get("operation_id")!;
    expect(operation).toMatch(/^[0-9a-f]{32}$/);
    expect(JSON.parse(url.searchParams.get("ref")!)).toEqual({
      kind: "movie",
      tmdb_id: 101,
    });
    expect(route.request().headers()["content-type"]).toBe(
      "application/octet-stream",
    );
    await route.fulfill({
      status: 202,
      json: { id: operation, status: "finalizing" },
    });
  });
  await page.route(
    /\/fake-session\/api\/library\/[0-9a-f]{32}\?manual=true$/,
    async (route) => {
      checks++;
      await route.fulfill({
        status: published ? 200 : 202,
        json: published
          ? {...library[0], id: operation}
          : { id: operation, status: "uncertain" },
      });
    },
  );
  await page.goto(apiRoot + "#/downloads");
  await page.getByLabel("TMDB movie ID").fill("101");
  await page.getByLabel("Video file").setInputFiles({
    name: "owned-fixture.mp4",
    mimeType: "video/mp4",
    buffer: Buffer.from("synthetic owned fixture"),
  });
  await page.getByRole("button", { name: "Import file" }).click();
  await expect(page.getByText(/Publication uncertain/)).toBeVisible();
  await page.reload();
  await expect(page.getByText(/Publication uncertain/)).toBeVisible();
  await expect(page.getByLabel("Video file")).toBeDisabled();
  if (screenshots) {
    await page.screenshot({
      path: path.join(screenshots, "desktop-pending-import.png"),
      fullPage: true,
    });
  }
  published = true;
  await expect(page.getByText("Imported " + library[0].name + ".")).toBeVisible(
    { timeout: 7000 },
  );
  expect(uploads).toBe(1);
  expect(checks).toBeGreaterThanOrEqual(3);
});
