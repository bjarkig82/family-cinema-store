import { expect, test } from "./fixture";

const viewer = "/api/hassio_ingress/profile-viewer/";
const admin = "/api/hassio_ingress/profile-admin/";
const receiver = { receiver_id: "media_player.screen", registry_id: "cast-registry" };
const movie = { kind: "movie", tmdb_id: 41 };
const episode = { series: { kind: "tv", tmdb_id: 41 }, season: 0, episode: 2 };
const media = [
  { ref: movie, title: "Shared Name", file: "Fixture movie.mp4", operation: "1".repeat(32), position: 28 },
  { ref: episode, title: "Shared Name · S0 E2", file: "Fixture episode.mp4", operation: "2".repeat(32), position: 54 },
];

test("resumes the viewer's exact movie and episode checkpoints from Discover and history", async ({ page }) => {
  // Two full Cast round trips, one through the title page; slow on a loaded CI runner.
  test.slow();
  const request = page.request;
  async function report(status: string, options: { filename?: string; position?: number; seek?: boolean } = {}) {
    const params = { status, ...options };
    await expect(await request.post("/test/profile-receiver", { params })).toBeOK();
  }
  async function session(id: string) {
    return (await request.get(viewer + "api/playback/" + id)).json();
  }

  await page.setViewportSize({ width: 370, height: 800 });
  await expect(await request.patch(admin + "api/settings", { data: { storage_selection: "family_cinema" } })).toBeOK();
  await expect(await request.get(viewer + "api/titles/movie/41")).toBeOK();
  const filenames = new Map<string, string>();
  for (const item of media) {
    const upload = await request.post(admin + "api/library/import", {
      params: { name: item.file, ref: JSON.stringify(item.ref), operation_id: item.operation },
      headers: { "content-type": "application/octet-stream" },
      data: Buffer.from("000000186674797069736f6d0000000069736f6d6d703432", "hex"),
    });
    expect(upload.status()).toBe(201);
    const file = await upload.json();
    filenames.set(item.file, file.relative_path);
    await report("idle", { filename: file.relative_path });
    const started = await request.post(viewer + "api/playback/start", { data: { item_id: file.id, ...receiver } });
    expect(started.status()).toBe(201);
    const { id } = await started.json();
    await report("playing", { position: item.position });
    await expect.poll(async () => (await session(id)).position).toBe(item.position);
    await report("idle");
    await expect.poll(async () => (await session(id)).status).toBe("ended");
  }

  await page.goto(viewer + "#/");
  // Continue watching is a row of posters that open the title page, which offers Resume on TV.
  const preview = page.getByRole("region", { name: "Continue watching" });
  const movieCard = preview.getByRole("link", { name: /^Shared Name(?!.*S0 E2)/ });
  await expect(movieCard).toBeVisible();
  await page.reload();
  await expect(preview.getByRole("link", { name: /S0 E2/ })).toBeVisible();
  await expect(preview.getByRole("button", { name: /^Resume/ })).toHaveCount(0);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(370);
  const titleResume = page.locator(".title-progress").getByRole("button", { name: "Resume on TV" });

  for (const item of media) {
    await report("idle", { filename: filenames.get(item.file), seek: item.ref !== movie });
    if (item.ref === movie) {
      await movieCard.click();
      await titleResume.click();
    } else {
      await page.getByRole("link", { name: "Watch history", exact: true }).click();
      await page.getByRole("button", { name: "Resume " + item.title, exact: true }).click();
    }
    const dialog = page.getByRole("dialog");
    const resume = dialog.getByRole("button", { name: "Resume on TV" });
    await dialog.getByLabel("Cast receiver").selectOption(receiver.registry_id);
    if (item.ref === movie) {
      await expect(resume).toBeDisabled();
      await expect(dialog.getByText(/cannot seek to a saved position/)).toBeVisible();
      await dialog.getByRole("button", { name: "Close" }).click();
      await report("idle");
      await titleResume.click();
      await dialog.getByLabel("Cast receiver").selectOption(receiver.registry_id);
    }
    const starting = page.waitForResponse(response => response.url().endsWith("/api/playback/start"));
    await resume.click();
    const response = await starting;
    expect(response.status()).toBe(201);
    expect(response.request().postDataJSON()).toMatchObject({ resume: true, ...receiver });
    const { id, ref } = await response.json();
    expect(ref).toEqual(item.ref);
    const remote = page.getByRole("region", { name: "Now Playing" });
    await expect(remote).toBeVisible();
    const playingTitle = item.ref === episode ? "Shared Name (2011) · S0 E2" : "Shared Name (2001)";
    await expect(remote.getByRole("link", { name: playingTitle, exact: true })).toBeVisible();
    await report("playing", { position: 0 });
    await expect(remote.getByText("Waiting for verified resume position", { exact: true })).toBeVisible();
    await report("playing", { position: item.position });
    await expect(remote.getByText("Resumed from saved position")).toBeVisible();
    await report("idle");
    await expect.poll(async () => (await session(id)).status).toBe("ended");
  }

  await page.goto(admin + "#/history");
  await expect(page.getByText("Your watch history is empty")).toBeVisible();
});
