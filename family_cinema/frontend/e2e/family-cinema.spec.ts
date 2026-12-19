import { expect, test, openDiscoverGrid } from "./fixture";

test("tablet household searches, checks availability and reopens its saved movie through Ingress", async ({
  page,
  request,
  baseURL,
}) => {
  const base = "/api/hassio_ingress/catalogue-fixture/";
  const endpoint = new URL(base, baseURL).href;
  const setup = await request.put(base + "api/settings/provider-keys/tmdb", {
    data: { key: "fixture-token" },
  });
  expect(setup.ok()).toBe(true);
  await page.setViewportSize({ width: 820, height: 1180 });
  await page.emulateMedia({ colorScheme: "dark" });
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("requestfailed", (req) => {
    // Poster cards cancel their background rating lookups when navigation unmounts them,
    // and Discover's browse rows cancel their lookups when a search replaces them.
    if (req.failure()?.errorText === "net::ERR_ABORTED" &&
      (req.url().endsWith("/ratings") || new URL(req.url()).pathname.endsWith("/api/catalogue"))) return;
    errors.push(req.url() + " " + req.failure()?.errorText);
  });
  page.on("response", (response) => {
    if (response.status() >= 400 || !response.url().startsWith(endpoint))
      errors.push(response.url());
  });

  await page.goto(base);
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(page.getByRole("link", { name: "Shared Name (2001)" }).first()).toBeVisible();
  const search = page.waitForResponse((res) => {
    const url = new URL(res.url());
    return url.pathname === base + "api/catalogue" &&
      url.searchParams.get("q") === "Shared Name" && res.ok();
  });
  await page.getByRole("searchbox").fill("Shared Name");
  await search;
  await expect(page.getByRole("heading", { name: "Search results" })).toBeVisible();
  await page.getByRole("link", { name: /Shared Name.*2001/ }).click();
  await expect(page.getByRole("heading", { name: "Shared Name", level: 1 })).toBeVisible();
  await page.getByRole("button", { name: "Add to Watchlist" }).click();
  await page.getByRole("button", { name: "Watch on TV", exact: true }).click();
  const services = page.getByRole("combobox", {name: "Streaming service"});
  await expect(services).toBeVisible();
  await expect(services.locator("option").filter({hasText: "Fixture Cinema"})).toHaveCount(1);

  await page.getByRole("navigation").getByRole("link", { name: "Watchlist" }).click();
  const availability = page.getByText(/Cached availability · Available/i);
  await expect(availability).toBeVisible();
  await page.reload();
  await expect(page.getByRole("link", { name: /Shared Name/ })).toBeVisible();
  await expect(availability).toBeVisible();
  expect(new URL(page.url()).pathname).toBe(base);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(errors).toEqual([]);
});

test("recovers a published manual upload after losing its first response and reloading", async ({page, request}) => {
  const base = "/api/hassio_ingress/catalogue-fixture/";
  let uploads = 0;
  let operation = "";
  let resumeChecks = false;
  await page.route("**/catalogue-fixture/api/library/*", async route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/import")) {
      uploads++;
      operation = url.searchParams.get("operation_id") ?? "";
      expect(operation).toMatch(/^[a-f0-9]{32}$/);
      const saved = await page.evaluate(id => localStorage.getItem("family-cinema.import.v1." + id), operation);
      expect(saved).toContain("lost-response.mp4");
      const response = await route.fetch();
      expect(response.status()).toBe(201);
      expect((await response.json()).id).toBe(operation);
      await route.abort("connectionreset");
    } else if (!resumeChecks) {
      await route.fulfill({status:503, json:{detail:"Fixture status temporarily unavailable"}});
    } else {
      await route.continue();
    }
  });
  await page.goto(base + "#/downloads");
  await page.getByLabel("TMDB movie ID").fill("41");
  await page.getByLabel("Video file").setInputFiles({
    name:"lost-response.mp4", mimeType:"video/mp4", buffer:Buffer.from("synthetic authorized bytes"),
  });
  await page.getByRole("button", {name:"Import file",exact:true}).click();
  await expect(page.getByText(/Connection lost/)).toBeVisible();
  await expect(page.getByText(operation,{exact:true})).toBeVisible();
  resumeChecks = true;
  await page.reload();
  await expect(page.getByText("Imported lost-response.mp4.")).toBeVisible();
  expect(uploads).toBe(1);
  const rows = await (await request.get(base+"api/library")).json();
  expect(rows.filter((row: {name:string}) => row.name === "lost-response.mp4").map((row:{id:string})=>row.id)).toEqual([operation]);
});

test("corrects a rejected suffix under its original ID and publishes one file", async ({page, request}) => {
  const base = "/api/hassio_ingress/catalogue-fixture/";
  const submissions: string[] = [];
  page.on("request", req => {
    const url = new URL(req.url());
    if (req.method() === "POST" && url.pathname === base + "api/library/import")
      submissions.push(url.searchParams.get("operation_id")!);
  });
  const buffer = Buffer.from("fixture bytes with corrected label");
  await page.goto(base + "#/downloads");
  await page.getByLabel("TMDB movie ID").fill("41");
  await page.getByLabel("Video file").setInputFiles({name:"wrong.txt", mimeType:"video/mp4", buffer});
  await page.getByRole("button", {name:"Import file", exact:true}).click();
  const correct = page.getByRole("button", {name:"Correct rejected import"});
  await expect(correct).toBeVisible();
  await page.reload();
  await correct.click();
  await page.getByLabel("TMDB movie ID").fill("41");
  await page.getByLabel("Video file").setInputFiles({name:"corrected-label.mp4", mimeType:"video/mp4", buffer});
  await page.getByRole("button", {name:"Submit corrected import"}).click();
  await expect(page.getByText("Imported corrected-label.mp4.")).toBeVisible();
  expect(submissions).toHaveLength(2);
  expect(submissions[1]).toBe(submissions[0]);
  const rows = await (await request.get(base+"api/library")).json();
  expect(rows.filter((row:{name:string})=>row.name === "corrected-label.mp4")).toMatchObject([{id:submissions[0]}]);
});

test("a second tab cannot reuse an old rejection after a corrected response is lost", async ({page, context}) => {
  const base = "/api/hassio_ingress/catalogue-fixture/";
  const other = await context.newPage();
  await page.goto(base + "#/downloads");
  const buffer = Buffer.from("two tab recovery fixture");
  const sendFile = async (tab: typeof page, name: string) => {
    await tab.getByLabel("TMDB movie ID").fill("41");
    await tab.getByLabel("Video file").setInputFiles({name, mimeType:"video/mp4", buffer});
  };
  await sendFile(page, "two-tabs.txt");
  await page.getByRole("button",{name:"Import file",exact:true}).click();
  await page.getByRole("button",{name:"Correct rejected import"}).click();
  await sendFile(page, "stale-choice.mp4");
  await other.goto(base + "#/downloads");
  await other.getByRole("button",{name:"Correct rejected import"}).click();
  await other.route("**/api/library/import?*", route => route.abort("connectionreset"));
  await sendFile(other, "two-tabs-corrected.mp4");
  await other.getByRole("button",{name:"Submit corrected import"}).click();
  await expect(other.getByText(/Connection lost/)).toBeVisible();
  await expect(page.getByText("two-tabs-corrected.mp4", {exact:true})).toBeVisible();
  await expect(page.getByRole("button",{name:"Correct rejected import"})).toHaveCount(0);
  await expect(page.getByRole("button",{name:"Submit corrected import"})).toHaveCount(0);
  await page.getByRole("button",{name:"Retry this import ID"}).click();
  let stalePosts = 0;
  page.on("request", req => {
    if (req.method() === "POST" && new URL(req.url()).pathname.endsWith("/library/import")) stalePosts++;
  });
  await sendFile(page, "stale-choice.mp4");
  await page.getByRole("button",{name:"Retry original file"}).click();
  await expect(page.getByText(/Select the original file and exact movie/)).toBeVisible();
  expect(stalePosts).toBe(0);
});

test("links available ratings on Discover and refreshes the same title through Ingress", async ({ page, request, context }) => {
  const base = "/api/hassio_ingress/ratings-fixture/";
  const tmdb = await request.put(base + "api/settings/provider-keys/tmdb", { data: { key: "fixture-token" } });
  const omdb = await request.put(base + "api/settings/provider-keys/omdb", { data: { key: "fixture-omdb" } });
  expect(tmdb.ok() && omdb.ok()).toBe(true);

  await page.goto(base + "#/title/movie/41");
  await expect(page.getByRole("link", { name: "IMDb 8.3/10" })).toHaveAttribute(
    "href", "https://www.imdb.com/title/tt0000041/",
  );
  const metascore = page.getByRole("link", { name: "Metacritic 79/100" });
  const metacriticURL = "https://www.metacritic.com/search/Shared%20Name/";
  await expect(metascore).toHaveAttribute("href", metacriticURL);
  await expect(metascore.getByText("Metacritic")).toBeVisible();
  await expect(metascore.getByRole("img")).toHaveCount(0);
  await expect(page.locator(".rating-list")).not.toContainText(/N\/A|Unavailable|RT critics|CSM age/);
  await context.route(metacriticURL, route => route.fulfill({ body: "Metacritic search" }));
  const reviewPage = page.waitForEvent("popup");
  await metascore.click();
  const reviews = await reviewPage;
  await expect(reviews).toHaveURL(metacriticURL);
  await reviews.close();
  const lastFetched = page.locator("time");
  await expect(lastFetched).toBeVisible();
  const originalTime = await lastFetched.getAttribute("datetime");
  const refresh = page.getByRole("button", { name: "Refresh ratings" });
  await refresh.click();
  await expect(page.getByText(/OMDb could not be reached/)).toBeVisible();
  await expect(page.getByText("8.3/10", { exact: true })).toBeVisible();
  await expect(lastFetched).toHaveAttribute("datetime", originalTime!);

  await refresh.click();
  await expect(page.getByText("Ratings checked.")).toBeVisible();
  await expect(page.getByText("8.5/10", { exact: true })).toBeVisible();
  const tomatoURL = "https://www.rottentomatoes.com/search?search=Shared%20Name";
  await expect(page.getByRole("link", { name: "RT critics 92%" })).toHaveAttribute("href", tomatoURL);
  await expect(lastFetched).not.toHaveAttribute("datetime", originalTime!);

  await page.reload();
  await expect(page.getByRole("link", { name: "RT critics 92%" })).toBeVisible();
  await page.getByRole("link", { name: "Back to Discover" }).click();
  await openDiscoverGrid(page);
  const card = page.locator("article").filter({ has: page.getByRole("link", { name: "Shared Name (2001)" }) });
  await expect(card.getByRole("link", { name: "Metacritic 79/100" })).toHaveAttribute("href", metacriticURL);
  await expect(card.getByRole("link", { name: "RT critics 92%" })).toHaveAttribute("href", tomatoURL);
  await expect(card.locator(".discover-ratings")).not.toContainText(/N\/A|Unavailable|RT audience|CSM age/);
});

test("shows public guidance and adds partner review ages after setup", async ({ page, request }) => {
  const base = "/api/hassio_ingress/guidance-fixture/";
  expect((await request.put(base + "api/settings/provider-keys/tmdb", {
    data: { key: "fixture-token" },
  })).ok()).toBe(true);

  await page.goto(base + "#/title/movie/41");
  await expect(page.getByRole("link", { name: "Read Screenwise review" })).toHaveAttribute(
    "href", "https://screenwiseapp.com/media/shared-name-movie",
  );
  await expect(page.getByText("Ages 6–11")).toBeVisible();
  await expect(page.getByText("WISE score 85/100")).toBeVisible();
  await expect(page.getByRole("link", { name: "Search Common Sense Media" })).toHaveAttribute(
    "href", "https://www.commonsensemedia.org/search/Shared%20Name%20movie",
  );
  await expect(page.getByText("Common Sense Says")).toHaveCount(0);
  await page.getByRole("navigation").getByRole("link", { name: "Settings", exact: true }).click();
  const commonSense = page.getByRole("region", { name: "Common Sense Media" });
  await expect(commonSense.getByText("Not configured")).toBeVisible();
  await expect(page.getByRole("link", { name: "Request partner access" })).toBeVisible();
  await commonSense.getByLabel("New provider key").fill("fixture-partner");
  await commonSense.getByRole("button", { name: "Add key" }).click();
  await expect(commonSense.getByText("Configured", { exact: true })).toBeVisible();
  await expect(page.getByText(/Last synced/)).toBeVisible({ timeout: 10000 });
  await commonSense.getByRole("button", { name: "Test connection" }).click();
  await expect(page.getByText("Common Sense Media connection successful.")).toBeVisible();

  await page.goto(base + "#/title/movie/41");
  await expect(page.getByRole("link", { name: "Read Common Sense Media review" })).toHaveAttribute(
    "href", "https://www.commonsensemedia.org/movie-reviews/shared-name",
  );
  await expect(page.getByText("Common Sense Says")).toBeVisible();
  await expect(page.getByText("Age 8+")).toBeVisible();
  await expect(page.getByText("Age 9 average · 3 reviews")).toBeVisible();
  await expect(page.getByText("Age 7 average · 1 review")).toBeVisible();
  await expect(page.getByRole("link", { name: "Read Screenwise review" })).toBeVisible();

  await page.getByRole("link", { name: "Discover", exact: true }).click();
  await page.getByRole("button", { name: "Filters" }).click();
  const ageFilter = page.getByRole("combobox", { name: "Maximum recommended age" });
  await expect(ageFilter).toBeEnabled();
  const filtered = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return url.pathname === base + "api/catalogue" && url.searchParams.get("max_age") === "8";
  });
  await ageFilter.selectOption("8");
  expect((await filtered).ok()).toBe(true);
  await expect(page.getByRole("link", { name: "Shared Name (2001)" }).first()).toBeVisible();
  await expect(page.getByRole("link", { name: "Shared Name (2020)" })).toHaveCount(0);

  await page.getByRole("link", { name: "Settings" }).click();
  await commonSense.getByRole("button", { name: "Remove stored key" }).click();
  await expect(commonSense.getByText("Not configured")).toBeVisible();
  await expect(page.getByText("Credential removed.")).toBeVisible();
  await page.goto(base + "#/title/movie/41");
  await expect(page.getByRole("link", { name: "Search Common Sense Media" })).toBeVisible();
  await expect(page.getByText("Common Sense Says")).toHaveCount(0);
});
