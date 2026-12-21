import { expect, test } from "./fixture";

test("takes over when an external Cast app acknowledges Stop but stays paused", async ({page, context, request}) => {
  const base = "/api/hassio_ingress/flixtor-fixture/";
  const url = "https://flixtor.vip/watch/movie/123/test-movie";
  await context.route(url, route => route.fulfill({body: "Flixtor movie fixture"}));
  async function receiverHistory() {
    const response = await request.get("/test/flixtor/receiver-calls");
    expect(response.ok()).toBe(true);
    return response.json();
  }
  expect((await request.put(base + "api/settings/provider-keys/tmdb", {
    data: {key: "fixture-token"},
  })).ok()).toBe(true);

  await page.goto(base + "#/title/movie/41");
  await expect(page.getByRole("heading", {name: "Shared Name"})).toBeVisible();
  for (const name of ["Cast local media", "Flixtor", "Provider website"]) {
    await expect(page.getByRole("heading", {name, exact: true})).toHaveCount(0);
  }
  const lookup = page.waitForResponse(response => response.url().endsWith(base + "api/flixtor/title/movie/41"));
  await page.getByRole("button", {name: "Watch on TV", exact: true}).click();
  expect(await (await lookup).json()).toEqual({status: "found", url});
  const panel = page.getByRole("region", {name: "Watch on TV"});
  const services = panel.getByRole("combobox", {name: "Streaming service"});
  await expect(services.getByRole("option", {name: /^Netflix/})).toBeAttached();
  await services.selectOption({label: "Flixtor"});
  const target = panel.getByRole("combobox", {name: "Playback target"});
  await expect(panel.getByRole("button", {name: "Cast movie (experimental)"})).toBeDisabled();
  await expect(target.getByRole("option", {name: /Paused/})).toBeAttached();
  await target.selectOption("cast-registry");
  await expect(panel.getByRole("checkbox", {name: /uses a native player/})).toHaveCount(0);
  const cast = panel.getByRole("button", {name: "Stop playback and cast"});
  await expect(cast).toBeEnabled();
  expect((await receiverHistory()).service_calls).toEqual([]);

  const popup = page.waitForEvent("popup");
  await panel.getByRole("link", {name: "Open on Flixtor"}).click();
  const external = await popup;
  await expect(external).toHaveURL(url);
  await external.close();

  const castResponse = page.waitForResponse(response => response.url().endsWith(base + "api/flixtor/cast"));
  await cast.click();
  const launch = await (await castResponse).json();
  expect(launch).toEqual({status: "requested", session_id: expect.stringMatching(/^[0-9a-f]{32}$/)});
  await expect(page).toHaveURL(new RegExp("#/now-playing\\?session=" + launch.session_id + "$"));
  const history = await receiverHistory();
  expect(history.service_calls).toEqual([
    {path: "/core/api/services/media_player/media_stop", body: {entity_id: "media_player.screen"}},
    {path: "/core/api/services/media_player/play_media", body: {
      entity_id: "media_player.screen", media_content_type: "video", media_content_id: history.expected_media_url,
    }},
  ]);
  await expect(page.getByRole("heading", { name: "Now Playing" })).toBeVisible();
  const phoneContext = await page.context().browser()!.newContext({ viewport: { width: 390, height: 844 } });
  try {
    await phoneContext.route(url => url.origin !== new URL(page.url()).origin, route => route.abort());
    const phone = await phoneContext.newPage();
    await phone.goto(base + "#/now-playing");
    const remote = phone.getByRole("region", { name: "Now Playing" });
    await expect(remote.getByRole("link", { name: /Shared Name/ })).toHaveAttribute("href", "#/title/movie/41");
    await expect(remote.getByRole("button", { name: "Pause" })).toBeEnabled();
    await expect(remote.getByRole("slider", { name: "Playback position" })).toBeEnabled();
    expect(await phone.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
    const pause = remote.getByRole("button", { name: "Pause" });
    expect((await pause.boundingBox())?.height).toBeGreaterThanOrEqual(60);
    await pause.click();
    await expect(page.getByRole("button", { name: "Play" })).toBeEnabled();
    await expect(remote.getByRole("button", { name: "Play" })).toBeEnabled();

    const position = remote.getByRole("slider", { name: "Playback position" });
    const paused = Number(await position.inputValue());
    await remote.getByRole("button", { name: "Back 10s" }).click();
    await expect.poll(async () => Number(await position.inputValue())).toBeCloseTo(paused - 10, 2);
    await remote.getByRole("button", { name: "Forward 30s" }).click();
    await expect.poll(async () => Number(await position.inputValue())).toBeCloseTo(paused + 20, 2);
    await position.press("Home");
    await expect(page.getByRole("slider", { name: "Playback position" })).toHaveValue("0");
    const track = (await position.boundingBox())!;
    await phone.mouse.move(track.x + 9, track.y + track.height / 2);
    await phone.mouse.down();
    await phone.mouse.move(track.x + track.width / 2, track.y + track.height / 2, { steps: 10 });
    await phone.mouse.up();
    await expect.poll(async () => Number(await page.getByRole("slider", { name: "Playback position" }).inputValue()))
      .toBeGreaterThan(4000);

    await remote.getByRole("button", { name: "Volume up" }).click();
    await expect(remote.getByText("45%")).toBeVisible();
    await remote.getByRole("button", { name: "Mute", exact: true }).click();
    await expect(page.getByRole("button", { name: "Unmute" })).toBeEnabled();
    await remote.getByRole("button", { name: "Unmute" }).click();
    await expect(remote.getByRole("button", { name: "Mute", exact: true })).toBeEnabled();
    await remote.getByRole("button", { name: "Play" }).click();
    await expect(remote.getByRole("button", { name: "Pause" })).toBeEnabled();
    await remote.getByRole("button", { name: "Stop" }).click();
    await expect(remote.getByText("The TV is no longer playing this cast.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Stop" })).toBeDisabled();
  } finally {
    await phoneContext.close();
  }

  await page.getByRole("link", { name: "Watch history", exact: true }).click();
  const progress = page.getByRole("progressbar", { name: "Playback progress for Shared Name" });
  await expect(progress).toBeVisible();
  const savedPosition = Number(await progress.getAttribute("value"));
  expect(savedPosition).toBeGreaterThan(4000);
  await page.getByRole("button", { name: "Resume Shared Name" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText(/Saved position/)).toBeVisible();
  await dialog.getByRole("combobox", { name: "Playback target" }).selectOption("cast-registry");
  const resumeResponse = page.waitForResponse(response => response.url().endsWith(base + "api/flixtor/cast"));
  await dialog.getByRole("button", { name: "Resume on Flixtor" }).click();
  const resumed = await resumeResponse;
  expect(resumed.status()).toBe(200);
  expect(resumed.request().postDataJSON()).toMatchObject({ kind: "movie", id: 41, resume: true });
  await expect.poll(async () => (await receiverHistory()).service_calls.at(-1)).toEqual({
    path: "/core/api/services/media_player/media_seek",
    body: { entity_id: "media_player.screen", seek_position: savedPosition },
  });
  await expect(page.getByRole("heading", { name: "Now Playing" })).toBeVisible();
  await expect.poll(async () => Number(await page.getByRole("slider", { name: "Playback position" }).inputValue()))
    .toBeGreaterThanOrEqual(savedPosition);

  await page.getByRole("navigation").getByRole("link", {name: "Settings", exact: true}).click();
  await expect(page.getByRole("heading", {name: "Flixtor account"})).toBeVisible();
  await expect(page.getByRole("heading", {name: "Provider website", exact: true})).toHaveCount(0);
});

test("casts a Flixtor movie with subtitles and changes them in Now Playing", async ({page, context, request}) => {
  const base = "/api/hassio_ingress/flixtor-fixture/";
  await context.route("https://flixtor.vip/watch/movie/123/test-movie", route => route.fulfill({body: "Flixtor movie fixture"}));
  async function playCalls() {
    const response = await request.get("/test/flixtor/receiver-calls");
    expect(response.ok()).toBe(true);
    const calls: {path: string, body: {media_content_id?: string}}[] = (await response.json()).service_calls;
    return calls.filter(call => call.path.endsWith("/play_media"));
  }
  expect((await request.put(base + "api/settings/provider-keys/tmdb", {
    data: {key: "fixture-token"},
  })).ok()).toBe(true);

  await page.goto(base + "#/title/movie/41");
  await expect(page.getByRole("heading", {name: "Shared Name"})).toBeVisible();
  await page.getByRole("button", {name: "Watch on TV", exact: true}).click();
  const panel = page.getByRole("region", {name: "Watch on TV"});
  await panel.getByRole("combobox", {name: "Streaming service"}).selectOption({label: "Flixtor"});
  await panel.getByRole("combobox", {name: "Playback target"}).selectOption("cast-registry");
  const picker = panel.getByRole("combobox", {name: "Subtitles"});
  await expect(picker.getByRole("option", {name: "French"})).toBeAttached();
  await picker.selectOption({label: "English"});
  const before = (await playCalls()).length;
  await panel.getByRole("button", {name: /^(Stop playback and cast|Cast movie)/}).click();
  await expect(page).toHaveURL(/#\/now-playing\?session=/, {timeout: 20_000});
  await expect.poll(async () => (await playCalls()).length).toBe(before + 1);
  expect((await playCalls()).at(-1)!.body.media_content_id).toContain("/cast-hls/");

  const nowPlaying = page.getByRole("region", {name: "Now Playing"});
  const change = nowPlaying.getByRole("combobox", {name: "Subtitles"});
  await expect(change).toBeEnabled();
  await expect(change).toHaveValue("English");
  await change.selectOption({label: "French"});
  await expect.poll(async () => (await playCalls()).length).toBe(before + 2);
  expect((await playCalls()).at(-1)!.body.media_content_id).toContain("/cast-hls/");
  await expect(change).toHaveValue("French");
});

test("Watch on TV sends a title or app request only after the household confirms its choice", async ({
  page, context, request, baseURL,
}) => {
  const base = "/api/hassio_ingress/streaming-fixture/";
  const origin = new URL(baseURL!).origin;
  const externalNavigations: string[] = [];
  let availabilityRefreshes = 0;
  page.on("request", req => {
    if (req.method() === "POST" && req.url().endsWith("/api/availability/refresh")) availabilityRefreshes++;
  });
  await context.route(url => url.origin !== origin, async route => {
    if (route.request().isNavigationRequest()) externalNavigations.push(route.request().url());
    if (route.request().url().startsWith("https://www.themoviedb.org/assets/v4/logos/")) return route.fallback();
    return route.abort();
  });
  async function receiverHistory() {
    const response = await request.get("/test/streaming/receiver-calls");
    expect(response.ok()).toBe(true);
    return response.json();
  }

  expect((await request.put(base + "api/settings/provider-keys/tmdb", {
    data: { key: "fixture-token" },
  })).ok()).toBe(true);
  await page.goto(base + "#/settings");
  const household = page.getByRole("region", { name: "Streaming services" });
  const netflix = household.getByRole("checkbox", { name: /Netflix/ });
  const disney = household.getByRole("checkbox", { name: /Disney/ });
  await expect(netflix).not.toBeChecked();
  await netflix.check();
  await disney.check();
  const saved = page.waitForResponse(res => res.request().method() === "PUT" &&
    res.url().endsWith("/api/settings/streaming"));
  await household.getByRole("button", { name: "Save streaming services" }).click();
  expect((await saved).ok()).toBe(true);
  await page.reload();
  await expect(netflix).toBeChecked();
  await expect(disney).toBeChecked();

  await page.getByRole("navigation").getByRole("link", { name: "Discover" }).click();
  await page.getByRole("link", { name: "Shared Name (2001)" }).first().click();
  const watch = page.getByRole("button", { name: "Watch on TV", exact: true });
  const choices = page.getByRole("region", { name: "Watch on TV", exact: true });
  await expect(choices).toBeHidden();
  expect(availabilityRefreshes).toBe(0);
  await watch.click();
  const service = choices.getByRole("combobox", { name: "Streaming service" });
  const receiver = choices.getByRole("combobox", { name: "Playback target" });
  const openTitle = choices.getByRole("button", { name: "Open title on TV" });
  const openApp = choices.getByRole("button", { name: "Open app on TV" });
  await expect(service.getByRole("option", { name: /^Netflix\b/ })).toHaveCount(1);
  expect(availabilityRefreshes).toBe(1);
  await watch.click();
  await expect(choices).toBeHidden();
  await watch.click();
  await expect(service.getByRole("option", { name: /^Disney/ })).toHaveCount(1);
  expect(availabilityRefreshes).toBe(1);
  await service.selectOption("337");
  await receiver.selectOption("cast-registry");
  await expect(choices).toContainText("use its Cast button to choose Cinema there");
  await expect(openTitle).toHaveCount(0);
  await expect(openApp).toHaveCount(0);
  expect((await receiverHistory()).service_calls).toEqual([]);

  await service.selectOption("8");
  const titleUrl = "https://www.netflix.com/title/81234567";
  await choices.getByText("Netflix title link", { exact: true }).click();
  await choices.getByLabel("Netflix title URL").fill(titleUrl);
  const linkSaved = page.waitForResponse(res => res.request().method() === "PUT" &&
    res.url().endsWith("/api/streaming/netflix-link"));
  await choices.getByRole("button", { name: "Save Netflix title link" }).click();
  expect((await linkSaved).ok()).toBe(true);
  await receiver.selectOption("fixture-android");
  await expect(openTitle).toBeEnabled();
  const before = await receiverHistory();
  expect(before.registry_reads).toBeGreaterThan(0);
  expect(before.service_calls).toEqual([]);

  await openTitle.click();
  await expect(choices.getByRole("status")).toHaveText("Title launch requested. Check the TV for playback.");
  const titleCall = {
    path: "/core/api/services/media_player/play_media",
    body: {
      entity_id: "media_player.fixture_android_tv",
      media_content_type: "url",
      media_content_id: titleUrl + "?source=30",
    },
  };
  expect((await receiverHistory()).service_calls).toEqual([titleCall]);

  await service.selectOption("337");
  await receiver.selectOption("fixture-android");
  await expect(openApp).toBeEnabled();
  expect((await receiverHistory()).service_calls).toEqual([titleCall]);
  await openApp.click();
  await expect(choices.getByRole("status")).toHaveText("App launch requested. Check the TV for playback.");
  await page.reload();
  expect((await receiverHistory()).service_calls).toEqual([titleCall, {
    path: "/core/api/services/media_player/play_media",
    body: {
      entity_id: "media_player.fixture_android_tv",
      media_content_type: "url",
      media_content_id: "https://www.disneyplus.com",
    },
  }]);
  expect(externalNavigations).toEqual([]);
});

test("plays the next Flixtor episode from Up next in Now Playing", async ({page}) => {
  const base = "/api/hassio_ingress/flixtor-series-fixture/";
  await page.goto(base + "#/");
  const launched = await page.request.post(base + "api/flixtor/cast", {
    headers: {"X-Family-Cinema-Streaming": "1"},
    data: {kind: "tv", id: 42, season: 2, episode: 6, receiver_id: "media_player.screen",
      registry_id: "cast-registry", native_player: true},
  });
  expect(launched.ok()).toBe(true);
  const first = (await launched.json()).session_id;

  await page.goto(base + "#/now-playing?session=" + first);
  const remote = page.getByRole("region", {name: "Now Playing"});
  await expect(remote.getByRole("link", {name: /S2 E6/})).toBeVisible();
  await expect(remote.getByRole("checkbox", {name: "Auto-play next episode"})).not.toBeChecked();
  const upNext = remote.getByRole("region", {name: "Up next"});
  await expect(upNext.getByText("S2 E7 · Seven")).toBeVisible();

  const next = page.waitForResponse(response => response.url().endsWith("/now-playing/" + first + "/next"));
  await upNext.getByRole("button", {name: /Play next episode/}).click();
  const started = await (await next).json();
  expect(started.session_id).not.toBe(first);
  await expect(page).toHaveURL(new RegExp("#/now-playing\\?session=" + started.session_id + "$"));
  await expect(remote.getByRole("link", {name: /S2 E7/})).toBeVisible();
  await expect(remote.getByRole("region", {name: "Up next"}).getByText("This is the latest episode.")).toBeVisible();

  await remote.getByRole("checkbox", {name: "Auto-play next episode"}).check();
  await page.reload();
  await expect(remote.getByRole("checkbox", {name: "Auto-play next episode"})).toBeChecked();
});
