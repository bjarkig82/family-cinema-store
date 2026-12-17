// @vitest-environment jsdom
import { fireEvent, waitFor, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { mount, screen } from "./fixture";

const id = "b".repeat(32);
const path = "settings/age-limits";

it("lets an administrator save and clear the limit on an existing Home Assistant account", async () => {
  let ageLimit: number | null = null;
  const calls = mount("/settings", (url, init) => {
    if (url === path) return { roster_available: true, accounts: [{ id, name: "Child account", age_limit: ageLimit }] };
    if (url === `${path}/${id}` && init.method === "PUT") {
      ageLimit = JSON.parse(String(init.body)).age_limit;
      return {};
    }
  });
  const panel = within(await screen.findByRole("region", { name: "Age limits" }));
  await panel.findByRole("option", { name: /Child account/ });
  fireEvent.change(panel.getByLabelText("Home Assistant account"), { target: { value: id } });
  fireEvent.change(panel.getByLabelText("Maximum age"), { target: { value: "12" } });
  fireEvent.click(panel.getByRole("button", { name: "Save age limit" }));
  await panel.findByText("Age limit saved.");
  await waitFor(() => expect(calls.filter(({ path: url }) => url === path)).toHaveLength(2));
  fireEvent.change(panel.getByLabelText("Maximum age"), { target: { value: "" } });
  fireEvent.click(panel.getByRole("button", { name: "Save age limit" }));
  await panel.findByText("Age limit cleared.");
  expect(calls.filter(({ path: url }) => url === `${path}/${id}`).map(({ init }) => JSON.parse(String(init.body))))
    .toEqual([{ age_limit: 12 }, { age_limit: null }]);
});

it("keeps the page and roster request away from non-admin accounts", async () => {
  const calls = mount("/settings", url => url === "profile" ? { id, is_admin: false } : undefined);
  await screen.findByRole("heading", { name: "Settings are managed by your household admin" });
  expect(screen.queryByLabelText("Home Assistant account")).toBeNull();
  expect(calls.some(({ path: url }) => url === path)).toBe(false);
});
