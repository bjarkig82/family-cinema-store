// @vitest-environment jsdom
import { fireEvent, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { mount, screen, settings } from "./fixture";

const keys = {tmdb: true, omdb: true, common_sense_media: true};

it("tests configured TMDB and Common Sense credentials without sending typed replacements", async () => {
  const calls = mount("/settings", path => {
    if (path === "settings") return {...settings, provider_keys: keys};
    if (path === "settings/providers") return [{id: "mock", name: "Demo", status: "disconnected", can_manage: true}];
    if (path === "settings/tmdb/test") return {status: "connected", message: "TMDB connection successful."};
    if (path === "settings/common_sense_media/test") return {status: "timeout", message: "Common Sense Media timed out."};
  });
  for (const [name, message] of [["TMDB", "TMDB connection successful."], ["Common Sense Media", "Common Sense Media timed out."]]) {
    const card = within(await screen.findByRole("region", {name}));
    fireEvent.change(card.getByLabelText("New provider key"), {target: {value: "unsaved-synthetic-key"}});
    fireEvent.click(await card.findByRole("button", {name: "Test connection"}));
    await card.findByText(message);
  }
  const checks = calls.filter(call => call.path.endsWith("/test"));
  expect(checks.map(call => call.path)).toEqual(["settings/tmdb/test", "settings/common_sense_media/test"]);
  expect(checks.every(call => call.init.method === "POST" && call.init.body === undefined)).toBe(true);
  expect(checks.every(call => new Headers(call.init.headers).get("X-Family-Cinema-Check") === "1")).toBe(true);
  expect(calls.some(call => call.path.includes("/provider-keys/"))).toBe(false);
});

it("shows no test buttons when admin access is absent", async () => {
  mount("/settings", path => {
    if (path === "settings") return {...settings, provider_keys: keys};
    if (path === "settings/providers") return [{id: "mock", name: "Demo", status: "disconnected", can_manage: false}];
  });
  await screen.findByRole("region", {name: "TMDB"});
  expect(screen.queryByRole("button", {name: "Test connection"})).toBeNull();
});
