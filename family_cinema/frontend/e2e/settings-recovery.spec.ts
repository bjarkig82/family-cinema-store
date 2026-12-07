import { expect, test } from "./fixture";

test("Settings recovers from a gateway timeout after an explicit retry through Ingress", async ({ page }) => {
  const base = "/api/hassio_ingress/fake-session/";
  const attempts: string[] = [];
  let gatewayAvailable = false;
  await page.route("**/fake-session/api/settings", route => {
    attempts.push(route.request().method());
    if (gatewayAvailable) return route.continue();
    return route.fulfill({
      status: 524, contentType: "text/html",
      body: "<html><body>Fixture gateway diagnostic detail</body></html>",
    });
  });

  await page.goto(base + "#/settings");
  const notice = page.getByRole("alert").filter({ hasText: /HTTP 524/ });
  await expect(notice).toBeVisible();
  await expect(notice).toContainText(/timed out/i);
  await expect(page.getByText("Fixture gateway diagnostic detail")).toHaveCount(0);
  await expect(page.getByLabel("Appearance", { exact: true })).toHaveCount(0);
  expect(attempts).toEqual(["GET"]);

  gatewayAvailable = true;
  await notice.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByLabel("Appearance", { exact: true })).toBeVisible();
  await expect(notice).toHaveCount(0);
  expect(attempts).toEqual(["GET", "GET"]);
});
