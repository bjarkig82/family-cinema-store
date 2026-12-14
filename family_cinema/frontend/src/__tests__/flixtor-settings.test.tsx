// @vitest-environment jsdom
import { fireEvent, waitFor, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { mount, screen } from "./fixture";

const path = "settings/flixtor";
const empty = { enabled: false, email: null, password_saved: false, status: "disabled",
  last_successful_connection_at: null, can_manage: true, credential_revision: '"none"' };
const saved = { ...empty, enabled: true, email: "viewer@example.com", password_saved: true,
  status: "unverified", credential_revision: '"synthetic-revision"' };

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
  await card.findByText("Saved for automatic title lookup");
  expect(password.value).toBe("");
  expect(card.getByText("Last successful Flixtor sign-in · Never")).toBeTruthy();
  expect(card.queryByRole("button", { name: "Test Connection" })).toBeNull();
  fireEvent.click(toggle);
  fireEvent.click(save);
  await card.findByText("Disabled");
  const writes = calls.filter(({ init }) => init.method === "PUT");
  expect(writes.map(({ init }) => JSON.parse(String(init.body)))).toEqual([
    { enabled: true, email: saved.email, password: "synthetic password" },
    { enabled: false },
  ]);
  expect(new Headers(writes[0].init.headers).get("X-Family-Cinema-Flixtor")).toBe("1");
  expect(new Headers(writes[0].init.headers).get("If-Match")).toBe(empty.credential_revision);
  expect(new Headers(writes[1].init.headers).get("If-Match")).toBeNull();
  fireEvent.click(card.getByRole("button", { name: "Remove credentials" }));
  await waitFor(() => expect(email.value).toBe(""));
  const removal = calls.find(({ init }) => init.method === "DELETE");
  expect(new Headers(removal?.init.headers).get("If-Match")).toBe(saved.credential_revision);
  expect(calls.filter(({ init }) => String(init.body).includes("synthetic password")).map(({ path }) => path)).toEqual([path]);
});

it("requires a fresh password for an email change and surfaces stale edits safely", async () => {
  const calls = mount("/settings", (url, init) => {
    if (url !== path) return;
    if (init.method === "PUT" || init.method === "DELETE")
      return Response.json({ detail: "untrusted detail" }, { status: 412 });
    return saved;
  });
  const card = within(await screen.findByRole("region", { name: "Flixtor account" }));
  const email = await card.findByLabelText<HTMLInputElement>("Email");
  const password = card.getByLabelText<HTMLInputElement>("Password");
  const save = card.getByRole("button", { name: "Save Flixtor settings" });
  fireEvent.change(email, { target: { value: "changed@example.com" } });
  expect(password.required).toBe(true);
  fireEvent.click(save);
  expect(calls.some(({ init }) => init.method === "PUT")).toBe(false);
  fireEvent.change(password, { target: { value: "synthetic replacement" } });
  fireEvent.click(save);
  expect((await card.findByRole("alert")).textContent).toContain("Reload Settings");
  expect(password.value).toBe("");
  const write = calls.find(({ init }) => init.method === "PUT");
  expect(new Headers(write?.init.headers).get("If-Match")).toBe(saved.credential_revision);
  fireEvent.click(card.getByRole("button", { name: "Remove credentials" }));
  await waitFor(() => expect(calls.some(({ init }) => init.method === "DELETE")).toBe(true));
  expect((await card.findByRole("alert")).textContent).toContain("Reload Settings");
  expect(card.getByText("Saved for automatic title lookup")).toBeTruthy();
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
  expect(card.getByText("Saved for automatic title lookup")).toBeTruthy();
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
