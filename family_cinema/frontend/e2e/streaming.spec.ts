import { expect, test } from "./fixture";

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
  await page.getByRole("link", { name: "Shared Name (2001)" }).click();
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
