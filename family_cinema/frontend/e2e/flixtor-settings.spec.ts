import { expect, test } from "./fixture";

test("manages saved Flixtor credentials through Supervisor Ingress", async ({ page }) => {
  await page.goto("/api/hassio_ingress/provider-fixture/#/settings");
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
  await expect(account.getByText("Saved, connection unverified")).toBeVisible();
  await expect(password).toHaveValue("");

  await page.reload();
  await expect(email).toHaveValue("flixtor-fixture@example.com");
  await expect(password).toHaveValue("");
  await expect(account.getByText("Last successful connection · Never")).toBeVisible();
  await enabled.uncheck();
  await save.click();
  await expect(account.getByText("Leave blank to keep the saved password.")).toBeVisible();
  await expect(account.getByText("Disabled", { exact: true })).toBeVisible();

  await account.getByRole("button", { name: "Remove credentials" }).click();
  await expect(account.getByText("Flixtor credentials removed.")).toBeVisible();
  await page.reload();
  await expect(email).toHaveValue("");
  await expect(account.getByRole("button", { name: "Remove credentials" })).toHaveCount(0);
});
