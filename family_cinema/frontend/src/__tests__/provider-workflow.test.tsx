// @vitest-environment jsdom
import { expect, it } from "vitest";
import { fireEvent, waitFor, within } from "@testing-library/react";
import { mount, movie, openSourceDetails, ref, screen } from "./fixture";

const connection = { id: "fixture", name: "Fixture provider", can_manage: true };
const demo = { id: "mock", name: "Demo provider", status: "connected", can_manage: true };
const source = { provider: "mock", source_id: "mock", region: "US", status: "available", offers: [] };

it("manages other provider connections without showing Demo or collecting credentials", async () => {
  let status = "reauthorization_required";
  const calls = mount("/settings", path => {
    if (path === "settings/providers/fixture/connect") status = "connected";
    if (path === "settings/providers/fixture/disconnect") status = "disconnected";
    if (path === "settings/providers") return [{ ...connection, status }, demo];
    if (path.startsWith("settings/providers/fixture/")) return { ...connection, status };
  });
  const card = within(await screen.findByRole("region", { name: "Fixture provider" }));
  expect(screen.queryByRole("region", { name: "Demo provider" })).toBeNull();
  expect(card.getByText("Reauthorization required")).toBeTruthy();
  expect(card.queryByLabelText(/key|password|token/i)).toBeNull();
  fireEvent.click(card.getByRole("button", { name: "Reauthorize" }));
  await card.findByText("Connected");
  fireEvent.click(card.getByRole("button", { name: "Disconnect" }));
  await card.findByText("Disconnected");
  fireEvent.click(card.getByRole("button", { name: "Connect" }));
  await card.findByText("Connected");
  expect(calls.filter(c => c.init.method === "POST").map(c => [c.path, c.init.body])).toEqual([
    ["settings/providers/fixture/connect", undefined],
    ["settings/providers/fixture/disconnect", undefined],
    ["settings/providers/fixture/connect", undefined],
  ]);
});

it("shows provider connection status without controls for a household viewer", async () => {
  mount("/settings", path => path === "settings/providers"
    ? [{ ...connection, status: "connected", can_manage: false }] : undefined);
  const card = within(await screen.findByRole("region", { name: "Fixture provider" }));
  expect(card.getByText("Connected")).toBeTruthy();
  expect(card.queryByRole("button")).toBeNull();
});

it.each([
  ["auth_required", "Needs sign-in"],
  ["ambiguous", "Multiple provider listings match this selection."],
  ["stale", "Out of date"],
  ["unknown", "Not confirmed"],
])("shows %s without queuing an acquisition", async (status, label) => {
  const calls = mount("/title/movie/42", path => path === "availability/refresh" ? [{ ...source, status }] : undefined);
  await openSourceDetails();
  fireEvent.click(await screen.findByRole("button", { name: "Check availability" }));
  const row = within(await screen.findByRole("region", { name: "Demo provider" }));
  expect(row.getByText(label)).toBeTruthy();
  expect(row.queryByRole("link", { name: "Settings" })).toBeNull();
  expect(row.queryByRole("button")).toBeNull();
  expect(calls.some(c => c.path === "jobs" && c.init.method === "POST")).toBe(false);
});

it("opens Downloads after queuing a synthetic movie clip", async () => {
  const calls = mount("/title/movie/42", path => path === "availability/refresh" ? [source] : undefined);
  await openSourceDetails();
  fireEvent.click(await screen.findByRole("button", { name: "Check availability" }));
  expect(await screen.findByText(/transfer contains a synthetic demo clip/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Save for later" }));
  await screen.findByRole("heading", { name: "Downloads" });
  const posts = calls.filter(c => c.path === "jobs" && c.init.method === "POST");
  expect(posts).toHaveLength(1);
  expect(JSON.parse(String(posts[0].init.body))).toEqual({ ref, source_id: "mock", intent: "save_for_later" });
});

it("sends the selected episode and keeps a rejected acquisition on Title Details", async () => {
  const series = { kind: "tv", tmdb_id: 9 };
  const episode = { series, season: 0, episode: 2 };
  const calls = mount("/title/tv/9", (path, init) => {
    if (path === "titles/tv/9") return { ...movie, ref: series, seasons: [{ season: 0, name: "Specials" }] };
    if (path.endsWith("seasons/0")) return [{ ref: episode, title: "Winter special" }];
    if (path === "availability/refresh") return [source];
    if (path === "jobs" && init.method === "POST")
      return new Response(JSON.stringify({ detail: "Copy authorization not confirmed" }), { status: 409 });
  });
  await openSourceDetails();
  fireEvent.click(await screen.findByRole("button", { name: "Check availability" }));
  await screen.findByRole("region", { name: "Demo provider" });
  expect(screen.queryByRole("button", { name: "Download and keep" })).toBeNull();
  fireEvent.change(screen.getByLabelText("Season"), { target: { value: "0" } });
  await screen.findByRole("option", { name: /Winter special/ });
  fireEvent.change(screen.getByLabelText("Episode"), { target: { value: "2" } });
  await openSourceDetails();
  fireEvent.click(screen.getByRole("button", { name: "Check availability" }));
  fireEvent.click(await screen.findByRole("button", { name: "Download and keep" }));
  await screen.findByText("Copy authorization not confirmed");
  expect(screen.getByRole("link", { name: "Check Downloads" })).toBeTruthy();
  await waitFor(() => expect(JSON.parse(String(calls.find(c => c.path === "jobs" && c.init.method === "POST")?.init.body)))
    .toEqual({ ref: episode, source_id: "mock", intent: "watch_and_save" }));
});
