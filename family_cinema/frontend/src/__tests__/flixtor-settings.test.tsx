// @vitest-environment jsdom
import { fireEvent, waitFor, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { mount, screen } from "./fixture";

const path = "settings/flixtor";
const empty = { enabled: false, email: null, password_saved: false, status: "disabled",
  last_successful_connection_at: null, can_manage: true };
const saved = { ...empty, enabled: true, email: "viewer@example.com", password_saved: true, status: "unverified" };

it("saves a masked password, omits it from later updates and removes the account", async () => {
  const calls = mount("/settings", (url, init) => {
    if (url !== path) return;
    if (init.method === "PUT") return JSON.parse(String(init.body)).enabled ? saved : { ...saved, enabled: false, status: "disabled" };
    return empty;
  });
  const card = within(await screen.findByRole("region", { name: "Flixtor account" }));
  const email = await card.findByLabelText<HTMLInputElement>("Email");
  const password = card.getByLabelText<HTMLInputElement>("Password");
  const toggle = card.getByLabelText("Enable Flixtor");
  const save = card.getByRole("button", { name: "Save Flixtor settings" });
  expect(password.type).toBe("password");
  fireEvent.click(toggle);
  expect(password.required).toBe(true);
  fireEvent.change(email, { target: { value: "invalid" } });
  expect(email.validity.typeMismatch).toBe(true);
  fireEvent.change(email, { target: { value: saved.email } });
  fireEvent.change(password, { target: { value: "synthetic password" } });
  fireEvent.click(save);
  await card.findByText("Saved, connection unverified");
  expect(password.value).toBe("");
  expect(card.getByText("Last successful connection · Never")).toBeTruthy();
  expect(card.queryByRole("button", { name: "Test Connection" })).toBeNull();
  fireEvent.click(toggle);
  fireEvent.click(save);
  await card.findByText("Disabled");
  const writes = calls.filter(({ init }) => init.method === "PUT");
  expect(writes.map(({ init }) => JSON.parse(String(init.body)))).toEqual([
    { enabled: true, email: saved.email, password: "synthetic password" },
    { enabled: false, email: saved.email },
  ]);
  expect(new Headers(writes[0].init.headers).get("X-Family-Cinema-Flixtor")).toBe("1");
  fireEvent.click(card.getByRole("button", { name: "Remove credentials" }));
  await waitFor(() => expect(email.value).toBe(""));
  expect(calls.some(({ init }) => init.method === "DELETE")).toBe(true);
  expect(calls.filter(({ init }) => String(init.body).includes("synthetic password")).map(({ path }) => path)).toEqual([path]);
});

it("shows a sanitized save failure and keeps the existing account status", async () => {
  mount("/settings", (url, init) => {
    if (url !== path) return;
    return init.method === "PUT"
      ? Response.json({ detail: "synthetic response detail" }, { status: 503 }) : saved;
  });
  const card = within(await screen.findByRole("region", { name: "Flixtor account" }));
  const password = await card.findByLabelText<HTMLInputElement>("Password");
  fireEvent.change(password, { target: { value: "synthetic response detail" } });
  fireEvent.click(card.getByRole("button", { name: "Save Flixtor settings" }));
  expect((await card.findByRole("alert")).textContent).toContain("Flixtor credential storage is unavailable");
  expect(card.getByText("Saved, connection unverified")).toBeTruthy();
  expect(password.value).toBe("");
});

it("renders a recorded connection timestamp in the browser's locale", async () => {
  const timestamp = "2026-12-08T15:00:00Z";
  mount("/settings", url => url === path ? { ...saved, last_successful_connection_at: timestamp } : undefined);
  const card = within(await screen.findByRole("region", { name: "Flixtor account" }));
  const date = await card.findByText(new Date(timestamp).toLocaleString(), { selector: "time" });
  expect(date.getAttribute("datetime")).toBe(timestamp);
});

it("shows the read error, retries and renders administrator-only settings read-only", async () => {
  let reads = 0;
  mount("/settings", url => {
    if (url === path) return ++reads === 1 ? new Response(null, { status: 500 }) : { ...empty, can_manage: false };
  });
  const card = within(await screen.findByRole("region", { name: "Flixtor account" }));
  expect(await card.findByRole("alert")).toBeTruthy();
  fireEvent.click(card.getByRole("button", { name: "Try again" }));
  expect(await card.findByText(/administrator can manage/i)).toBeTruthy();
  expect(card.queryByLabelText("Password")).toBeNull();
});
