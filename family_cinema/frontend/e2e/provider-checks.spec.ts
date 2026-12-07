import { expect, test } from "./fixture";

test("tests each configured provider from its own Settings card without submitting a replacement key", async ({ page }) => {
  const base = "/api/hassio_ingress/fake-session/";
  const providers = { tmdb: "TMDB", omdb: "OMDb", common_sense_media: "Common Sense Media" } as const;
  const checked: string[] = [];
  await page.route("**/fake-session/api/settings", async route => {
    const response = await route.fetch();
    const settings = await response.json();
    await route.fulfill({ json: { ...settings, provider_keys: { tmdb: true, omdb: true, common_sense_media: true } } });
  });
  await page.route("**/fake-session/api/settings/providers", route => route.fulfill({
    json: [{ id: "mock", name: "Demo provider", status: "disconnected", can_manage: true }],
  }));
  await page.route("**/fake-session/api/settings/imdb-cache", route => route.fulfill({
    json: { enabled: false, status: "disabled", rows: 0, can_manage: true },
  }));
  await page.route("**/fake-session/api/settings/*/test", async route => {
    const req = route.request();
    const key = new URL(req.url()).pathname.split("/").at(-2) as keyof typeof providers;
    expect(providers).toHaveProperty(key);
    expect(req.method()).toBe("POST");
    expect(await req.headerValue("x-family-cinema-check")).toBe("1");
    expect(req.postData()).toBeNull();
    checked.push(key);
    await route.fulfill({ json: { status: "connected", message: providers[key] + " connection successful." } });
  });
  await page.goto(base + "#/settings");
  for (const name of Object.values(providers)) {
    const card = page.getByRole("region", { name, exact: true });
    await card.getByLabel("New provider key").fill("unsaved-synthetic-value");
    await card.getByRole("button", { name: "Test connection" }).click();
    await expect(card.getByText(name + " connection successful.")).toBeVisible();
    await expect(card.getByLabel("New provider key")).toHaveValue("unsaved-synthetic-value");
  }
  expect(checked).toEqual(Object.keys(providers));
});
