import { expect, test } from "./fixture";

test("manages saved Flixtor credentials through Supervisor Ingress", async ({ page, context }) => {
  await context.route("**/*", route =>
    new URL(route.request().url()).origin === "http://127.0.0.1:8177" ? route.fallback() : route.abort());
  const settingsUrl = "/api/hassio_ingress/provider-fixture/#/settings";
  await page.goto(settingsUrl);
  const account = page.getByRole("region", { name: "Flixtor account" });
  const enabled = account.getByLabel("Enable Flixtor");
  const email = account.getByLabel("Email");
  const password = account.getByLabel("Password");
  const save = account.getByRole("button", { name: "Save Flixtor settings" });

  await enabled.check();
  await email.fill("flixtor-fixture@example.com");
  await expect(password).toHaveAttribute("type", "password");
  await password.fill("synthetic ingress password");
  await save.click();
  await expect(account.getByText("Saved for automatic title lookup")).toBeVisible();
  await expect(password).toHaveValue("");

  await page.reload();
  await expect(email).toHaveValue("flixtor-fixture@example.com");
  await expect(password).toHaveValue("");
  await expect(account.getByText("Last successful Flixtor sign-in · Never")).toBeVisible();

  const otherTab = await context.newPage();
  await otherTab.goto(settingsUrl);
  const otherAccount = otherTab.getByRole("region", { name: "Flixtor account" });
  await otherAccount.getByLabel("Email").fill("updated-fixture@example.com");
  await expect(otherAccount.getByLabel("Password")).toHaveAttribute("required", "");
  await otherAccount.getByLabel("Password").fill("synthetic replacement password");
  await otherAccount.getByRole("button", { name: "Save Flixtor settings" }).click();
  await expect(otherAccount.getByText("Flixtor settings saved.")).toBeVisible();

  const remove = account.getByRole("button", { name: "Remove credentials" });
  await remove.click();
  await expect(account.getByRole("alert")).toContainText("Reload Settings");
  await expect(email).toHaveValue("flixtor-fixture@example.com");
  await enabled.uncheck();
  await save.click();
  await expect(account.getByText("Leave blank to keep the saved password.")).toBeVisible();
  await expect(account.getByText("Disabled", { exact: true })).toBeVisible();
  await expect(email).toHaveValue("updated-fixture@example.com");

  await remove.click();
  await expect(account.getByText("Flixtor credentials removed.")).toBeVisible();
  await page.reload();
  await expect(email).toHaveValue("");
  await expect(account.getByRole("button", { name: "Remove credentials" })).toHaveCount(0);
});
