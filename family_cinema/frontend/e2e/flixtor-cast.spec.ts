import { expect, test } from "./fixture";

test("casts a resolved Flixtor movie without leaving nested Home Assistant Ingress", async ({
  page, context, request, baseURL,
}) => {
  const base = "/api/hassio_ingress/remote-cast-fixture/";
  const origin = new URL(baseURL!).origin;
  const externalNavigations: string[] = [];
  await context.route(url => url.origin !== origin, async route => {
    if (route.request().isNavigationRequest()) externalNavigations.push(route.request().url());
    return route.abort();
  });
  async function receiverHistory() {
    const response = await request.get("/test/remote-cast/receiver-calls");
    expect(response.ok()).toBe(true);
    return response.json();
  }

  expect((await request.put(base + "api/settings/provider-keys/tmdb", {
    data: { key: "fixture-token" },
  })).ok()).toBe(true);
  await page.goto(base + "#/title/movie/42");
  const card = page.getByRole("region", { name: "Flixtor", exact: true });
  await card.getByText("Experimental direct Cast", { exact: true }).click();
  const receiver = card.getByRole("combobox", { name: "Cast receiver" });
  const cast = card.getByRole("button", { name: "Cast movie (experimental)" });
  await expect(cast).toBeDisabled();
  await receiver.selectOption("cast-registry");
  await expect(cast).toBeEnabled();
  expect((await receiverHistory()).service_calls).toEqual([]);

  await cast.click();
  await expect(card.getByRole("status")).toHaveText("Cast requested. Check the TV; playback is not confirmed.");
  await expect(cast).toBeDisabled();
  const history = await receiverHistory();
  expect(history.service_calls).toEqual([{
    path: "/core/api/services/media_player/play_media",
    body: {
      entity_id: "media_player.screen",
      media_content_type: "application/x-mpegURL",
      media_content_id: history.expected_media_url,
    },
  }]);
  expect(history.expected_media_url).toContain("vp=1");
  expect(page.url()).toContain(base + "#/title/movie/42");

  await page.reload();
  expect((await receiverHistory()).service_calls).toHaveLength(1);
  expect(externalNavigations).toEqual([]);
});
