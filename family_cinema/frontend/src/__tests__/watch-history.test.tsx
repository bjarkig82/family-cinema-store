// @vitest-environment jsdom
import { fireEvent, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { item, mount, receiver, screen, settings } from "./fixture";

const partial = {
  ref: item.ref, status: "partial", position: 60, duration: 600,
  updated_at: "2026-12-01T16:00:00Z", manual: false, title: "Fixture movie",
};
const launch = { status: "requested", session_id: "b".repeat(32) };

it("loads paged history and distinguishes manual marks from unfinished playback", async () => {
  mount("/history", path => {
    if (path === "progress/history") return { items: [partial], next_cursor: "next" };
    if (path === "progress/history?cursor=next") return {
      items: [{ ...partial, title: "Completed movie", status: "watched", manual: true, position: null, duration: null }],
      next_cursor: null,
    };
  });
  expect(await screen.findByRole("link", { name: "Fixture movie" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Next" }));
  expect(await screen.findByText(/Marked watched/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Resume/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Previous" }));
  expect(await screen.findByRole("button", { name: "Resume Fixture movie" })).toBeTruthy();
});

it("keeps the checkpoint visible when the exact episode has no available local file", async () => {
  const entry = { ...partial, ref: { series: { kind: "tv", tmdb_id: 42 }, season: 1, episode: 2 }, title: null };
  mount("/history", path => {
    if (path === "progress/history") return { items: [entry], next_cursor: null };
    if (path === "library") return [{ ...item, ref: { ...entry.ref, episode: 1 } }];
  });
  fireEvent.click(await screen.findByRole("button", { name: "Resume TV #42 · S1 E2" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(await dialog.findByText(/No Cast-compatible local file/)).toBeTruthy();
  expect(dialog.getByText(/Saved position/)).toBeTruthy();
  expect(dialog.queryByRole("button", { name: "Resume on TV" })).toBeNull();
});

it("asks which compatible copy to play and uses the eligible preferred receiver", async () => {
  const copy = { ...item, id: "b".repeat(32), name: "Second copy.mp4" };
  const calls = mount("/history", path => {
    if (path === "progress/history") return { items: [partial], next_cursor: null };
    if (path === "library") return [item, copy];
    if (path === "settings") return { ...settings, preferred_receiver: receiver };
    if (path === "playback/start" || path === "playback/" + launch.session_id) return {
      id: launch.session_id, ref: item.ref, receiver_id: receiver.entity_id,
      active: true, status: "starting", reason: "Waiting for the receiver",
    };
  });
  fireEvent.click(await screen.findByRole("button", { name: "Resume Fixture movie" }));
  const dialog = within(screen.getByRole("dialog"));
  const chooseFile = await dialog.findByLabelText("Local file");
  expect((dialog.getByRole("button", { name: "Resume on TV" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(chooseFile, { target: { value: copy.id } });
  fireEvent.click(dialog.getByRole("button", { name: "Resume on TV" }));
  expect(JSON.parse(String(calls.find(call => call.path === "playback/start")?.init.body))).toEqual({
    item_id: copy.id, receiver_id: receiver.entity_id, registry_id: receiver.registry_id, resume: true,
  });
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(await screen.findByText("Waiting for the receiver")).toBeTruthy();
});

it("resumes a Flixtor checkpoint without checking the local library", async () => {
  const calls = mount("/history", path => {
    if (path === "progress/history") return { items: [{ ...partial, source: "flixtor" }], next_cursor: null };
    if (path === "settings") return { ...settings, preferred_receiver: receiver };
    if (path === "flixtor/cast") return launch;
  });
  fireEvent.click(await screen.findByRole("button", { name: "Resume Fixture movie" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByText("Saved position · 1:00")).toBeTruthy();
  await dialog.findByRole("option", { name: /Lounge TV/ });
  fireEvent.click(dialog.getByRole("button", { name: "Resume on Flixtor" }));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(JSON.parse(String(calls.find(call => call.path === "flixtor/cast")?.init.body))).toMatchObject({
    kind: "movie", id: item.ref.tmdb_id, resume: true, registry_id: receiver.registry_id,
  });
  expect(calls.some(call => ["library", "playback/start"].includes(call.path))).toBe(false);
});

it("resumes the exact Flixtor episode rather than the series", async () => {
  const ref = { series: { kind: "tv", tmdb_id: 42 }, season: 2, episode: 6 };
  const calls = mount("/history", path => {
    if (path === "progress/history") {
      return { items: [{ ...partial, ref, title: "Fixture series", source: "flixtor" }], next_cursor: null };
    }
    if (path === "settings") return { ...settings, preferred_receiver: receiver };
    if (path === "flixtor/cast") return launch;
  });
  fireEvent.click(await screen.findByRole("button", { name: "Resume Fixture series · S2 E6" }));
  const dialog = within(screen.getByRole("dialog"));
  await dialog.findByRole("option", { name: /Lounge TV/ });
  fireEvent.click(dialog.getByRole("button", { name: "Resume on Flixtor" }));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(JSON.parse(String(calls.find(call => call.path === "flixtor/cast")?.init.body))).toMatchObject({
    kind: "tv", id: 42, season: 2, episode: 6, resume: true, registry_id: receiver.registry_id,
  });
  expect(calls.some(call => call.path.startsWith("flixtor/title/"))).toBe(false);
});

it.each([false, true])("offers Flixtor for an older movie checkpoint (local copy: %s)", async hasLocal => {
  const calls = mount("/history", path => {
    if (path === "progress/history") return { items: [partial], next_cursor: null };
    if (path === "library") return hasLocal ? [item] : [];
    if (path === "flixtor/title/movie/42") return { status: "found", url: "https://flixtor.vip/watch/movie/42/fixture" };
    if (path === "settings") return { ...settings, preferred_receiver: receiver };
    if (path === "flixtor/cast") return launch;
  });
  fireEvent.click(await screen.findByRole("button", { name: "Resume Fixture movie" }));
  const dialog = within(screen.getByRole("dialog"));
  if (hasLocal) {
    const source = await dialog.findByLabelText("Playback source");
    expect(dialog.queryByRole("button", { name: /^Resume on/ })).toBeNull();
    fireEvent.change(source, { target: { value: "flixtor" } });
  }
  await dialog.findByRole("option", { name: /Lounge TV/ });
  fireEvent.click(dialog.getByRole("button", { name: "Resume on Flixtor" }));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(calls.some(call => call.path === "playback/start")).toBe(false);
});

it("resumes the exact Plex episode from Continue watching", async () => {
  const ref = { series: { kind: "tv", tmdb_id: 42 }, season: 1, episode: 2 };
  const calls = mount("/", path => {
    if (path === "progress/history?status=partial&limit=6") {
      return { items: [{ ...partial, ref, title: "Fixture series", source: "plex" }], next_cursor: null };
    }
    if (path === "plex/title/tv/42/1/2") return { status: "found", matches: [
      { url: "https://app.plex.tv/desktop/#!/server/demo/details?key=%2Flibrary%2Fmetadata%2F83", server: "Fixture" },
    ] };
    if (path === "plex/cast-access") return { can_cast: true };
    if (path === "settings") return { ...settings, preferred_receiver: receiver };
    if (path === "plex/cast") return launch;
  });
  const shelf = within(await screen.findByRole("region", { name: "Continue watching" }));
  fireEvent.click(shelf.getByRole("button", { name: "Resume Fixture series · S1 E2" }));
  const dialog = within(screen.getByRole("dialog"));
  await dialog.findByRole("option", { name: /Lounge TV/ });
  expect(dialog.getByRole("link", { name: "Choose another way to watch" }).getAttribute("href"))
    .toMatch(/\/title\/tv\/\d+\?season=1&episode=2$/);
  fireEvent.click(dialog.getByRole("button", { name: "Resume on Plex" }));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(JSON.parse(String(calls.find(call => call.path === "plex/cast")?.init.body))).toMatchObject({
    ref, server_id: "demo", rating_key: "83", resume: true,
  });
});
