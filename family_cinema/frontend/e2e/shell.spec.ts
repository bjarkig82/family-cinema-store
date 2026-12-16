import { expect, test } from "@playwright/test";
test("built app loads assets and local API under nested Ingress with no provider or receiver", async ({
  page,
  request,
}) => {
  const failed: string[] = [];
  page.on("response", (r) => {
    if (
      r.status() >= 400 &&
      !(r.status() === 503 && r.url().endsWith("/api/receivers"))
    )
      failed.push(r.url());
  });
  page.on("requestfailed", (r) => {
    if (r.failure()?.errorText !== "net::ERR_ABORTED") failed.push(r.url());
  });
  const settings = page.waitForResponse(
    (r) => r.url().endsWith("/api/settings") && r.ok(),
  );
  const stylesheet = page.waitForResponse(
    (r) =>
      r.request().resourceType() === "stylesheet" &&
      new URL(r.url()).pathname.startsWith(
        "/api/hassio_ingress/fake-session/assets/",
      ) &&
      r.ok(),
  );
  await page.goto("/api/hassio_ingress/fake-session/");
  await Promise.all([settings, stylesheet]);
  await expect(
    page.getByRole("heading", { name: "Connect your catalogue" }),
  ).toBeVisible();
  for (const label of [
    "Watchlist",
    "Watch history",
    "Downloads",
    "Local library",
    "Settings",
    "Discover",
  ]) {
    await page
      .getByRole("navigation")
      .getByRole("link", { name: label, exact: true })
      .click();
    await expect(
      page.getByRole("heading", { name: label, exact: true }),
    ).toBeVisible();
    if (label === "Settings") {
      const credits = page.getByRole("region", { name: "Credits" });
      await expect(credits.getByRole("link", { name: "TMDB" })).toHaveText("TMDB");
      await expect(credits.getByRole("img")).toHaveCount(0);
      for (const [link, notice] of [
        ["SIL Open Font License 1.1", "Inter Project Authors"],
        ["Frontend dependency licenses", "MIT"],
      ]) {
        const url = await credits.getByRole("link", { name: link }).evaluate((a: HTMLAnchorElement) => a.href);
        expect(new URL(url).pathname).toMatch(/^\/api\/hassio_ingress\/fake-session\/licenses\//);
        const resource = await request.get(url);
        expect(resource.ok()).toBe(true);
        expect(await resource.text()).toContain(notice);
      }
    }
    expect(new URL(page.url()).pathname).toBe(
      "/api/hassio_ingress/fake-session/",
    );
  }
  expect(failed).toEqual([]);
});
