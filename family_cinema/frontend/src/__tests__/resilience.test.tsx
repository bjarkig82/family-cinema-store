// @vitest-environment jsdom
import { act, fireEvent, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { mount, screen, settings } from "./fixture";

function visit(hash: string) {
  // Editing the address bar leaves no history state, so hash history keys every such entry "default".
  act(() => {
    window.history.pushState(null, "", hash);
    window.dispatchEvent(new PopStateEvent("popstate", { state: null }));
  });
}

it("keeps each page's saved controls to its own route after hash edits", async () => {
  mount("/library");
  await screen.findByRole("heading", { name: /Local library/ });
  visit("#/now-playing");
  await screen.findByRole("heading", { name: /Now Playing/ });
  visit("#/history");
  await screen.findByRole("heading", { name: /Watch history/ });
  visit("#/");
  expect(await screen.findByRole("heading", { name: /Discover/ })).toBeTruthy();
  expect(screen.getByRole("searchbox", { name: /Search/ })).toBeTruthy();
});

it("shows a recoverable message and keeps navigation when a page fails to render", async () => {
  const error = vi.spyOn(console, "error").mockImplementation(() => {});
  try {
    mount("/watchlist", path => path === "watchlist" ? [{ title: "Broken" }] : undefined);
    await screen.findByRole("heading", { name: "This page couldn't be shown" });
    expect(screen.getByRole("button", { name: "Reload page" })).toBeTruthy();
    const nav = screen.getByRole("navigation", { name: "Main navigation" });
    fireEvent.click(within(nav).getByRole("link", { name: /Discover/ }));
    expect(await screen.findByRole("heading", { name: /Discover/ })).toBeTruthy();
  } finally {
    error.mockRestore();
  }
});

it("keeps the app open when a later profile check fails", async () => {
  let reachable = true;
  mount("/watchlist", path => path === "profile" && !reachable ? new Response("{}", { status: 503 }) : undefined);
  await screen.findByRole("heading", { name: /Watchlist/ });
  reachable = false;
  act(() => { window.dispatchEvent(new Event("focus")); });
  expect(await screen.findByText("Lost connection to Home Assistant. Retrying…")).toBeTruthy();
  expect(screen.getByRole("heading", { name: /Watchlist/ })).toBeTruthy();
  expect(screen.getByRole("navigation", { name: "Main navigation" })).toBeTruthy();
});

it("tells household members who can finish setup instead of linking to admin settings", async () => {
  mount("/", path => path === "profile" ? { id: "viewer", is_admin: false }
    : path === "settings" ? { ...settings, provider_keys: { tmdb: false } } : undefined);
  expect(await screen.findByText(/Ask a household admin to add a TMDB credential/)).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Settings" })).toBeNull();
});

it("shows non-admins a friendly settings page without loading settings code", async () => {
  const calls = mount("/settings", path => path === "profile" ? { id: "viewer", is_admin: false } : undefined);
  await screen.findByRole("heading", { name: "Settings are managed by your household admin" });
  expect(calls.some(({ path }) => path.startsWith("settings/"))).toBe(false);
});
