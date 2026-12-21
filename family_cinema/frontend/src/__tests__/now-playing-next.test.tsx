// @vitest-environment jsdom
import { fireEvent, waitFor } from "@testing-library/react";
import { expect, it } from "vitest";
import { item, mount, receiver, screen } from "./fixture";

const id = "c".repeat(32);
const nextId = "d".repeat(32);
const episode = { series: { kind: "tv", tmdb_id: 42 }, season: 2, episode: 6 };
const following = { series: { kind: "tv", tmdb_id: 42 }, season: 2, episode: 7 };
const cast = (over: object = {}) => ({
  id, ref: episode, receiver_name: receiver.name, status: "playing", controls: ["pause", "stop"],
  position: 30, duration: 2600, volume: 0.5, muted: false, message: null, subtitles: null, ...over,
});
const nextPath = "next-episode?" + new URLSearchParams({ ref: JSON.stringify(episode) });

function open(sessions: () => unknown[], custom: (path: string, init: RequestInit) => unknown = () => undefined) {
  return mount("/now-playing?session=" + id, (path, init) => {
    const result = custom(path, init);
    if (result !== undefined) return result;
    if (path === "flixtor/now-playing") return sessions();
    if (path === nextPath) return { ref: following, title: "Seven", reason: null };
    if (path === "profile/autoplay") return { enabled: false };
    if (path === "titles/tv/42") return { ...item, title: "Fixture series" };
  });
}

it("shows Up next only in the last few minutes of an episode", async () => {
  const calls = open(() => [cast()]);
  await screen.findByLabelText("Auto-play next episode");
  expect(screen.queryByText("Up next")).toBeNull();
  expect(calls.some(call => call.path === nextPath)).toBe(false);
});

it.each([
  ["three minutes left", { position: 2430 }],
  ["past 95% of a short episode", { position: 590, duration: 610 }],
  ["after the episode ended", { status: "ended", position: null, duration: null }],
])("shows Up next %s", async (_, over) => {
  open(() => [cast(over)]);
  expect(await screen.findByText("Up next")).toBeTruthy();
  expect(await screen.findByText("S2 E7 · Seven")).toBeTruthy();
});

it("Play next episode posts to the session and opens the next cast", async () => {
  let started = false;
  const calls = open(() => started
    ? [cast({ id: nextId, ref: following, position: 3, previous_id: id })]
    : [cast({ position: 2500 })], path => {
    if (path === "flixtor/now-playing/" + id + "/next") {
      started = true;
      return { status: "requested", session_id: nextId };
    }
  });
  fireEvent.click(await screen.findByRole("button", { name: /Play next episode/ }));
  await waitFor(() => expect(window.location.hash).toContain("session=" + nextId));
  const request = calls.find(call => call.path.endsWith("/next"))!;
  expect(request.init.method).toBe("POST");
  expect(JSON.parse(String(request.init.body))).toEqual({});
  expect(new Headers(request.init.headers).get("X-Family-Cinema-Streaming")).toBe("1");
});

it("shows why there is no next episode instead of the button", async () => {
  open(() => [cast({ position: 2500 })], path =>
    path === nextPath ? { ref: null, title: null, reason: "This is the latest episode." } : undefined);
  expect(await screen.findByText("This is the latest episode.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Play next episode/ })).toBeNull();
});

it("follows an episode that auto-play started after the selected one", async () => {
  open(() => [cast({ id: nextId, ref: following, position: 3, previous_id: id })]);
  expect(await screen.findByText(/S2 E7/)).toBeTruthy();
  expect(screen.queryByText("That cast has finished")).toBeNull();
});

it("shows why auto-play could not start the next episode", async () => {
  open(() => [cast({ status: "ended", position: null, duration: null,
    autoplay_message: "Couldn't start the next episode. Try again." })]);
  expect(await screen.findByText("Couldn't start the next episode. Try again.")).toBeTruthy();
});

it("the auto-play checkbox loads and saves the profile setting", async () => {
  const calls = open(() => [cast()], path =>
    path === "profile/autoplay" ? { enabled: false } : undefined);
  const box = await screen.findByLabelText("Auto-play next episode") as HTMLInputElement;
  await waitFor(() => expect(box.disabled).toBe(false));
  expect(box.checked).toBe(false);
  fireEvent.click(box);
  await waitFor(() => expect(calls.some(call => call.path === "profile/autoplay" && call.init.method === "PUT")).toBe(true));
  const request = calls.find(call => call.init.method === "PUT")!;
  expect(JSON.parse(String(request.init.body))).toEqual({ enabled: true });
  expect(box.checked).toBe(true);
});

it("movies have no Up next card or auto-play checkbox", async () => {
  open(() => [cast({ ref: item.ref, position: 2590 })]);
  await screen.findByRole("button", { name: /Stop/ });
  expect(screen.queryByText("Up next")).toBeNull();
  expect(screen.queryByLabelText("Auto-play next episode")).toBeNull();
});

it("shows a Jellyfin cast and sends controls to the Jellyfin route", async () => {
  const calls = mount("/now-playing?session=" + id, path => {
    if (path === "jellyfin/now-playing") return [cast({ position: 2500 })];
    if (path === "flixtor/now-playing" || path === "plex/now-playing") return [];
    if (path === nextPath) return { ref: following, title: "Seven", reason: null };
    if (path === "profile/autoplay") return { enabled: false };
    if (path === "titles/tv/42") return { ...item, title: "Fixture series" };
    if (path === "jellyfin/now-playing/" + id + "/control" || path === "jellyfin/now-playing/" + id + "/next")
      return { status: "requested", session_id: id };
  });
  await screen.findByText("Lounge TV · Playing");
  fireEvent.click(screen.getByRole("button", { name: "Pause" }));
  await waitFor(() => expect(calls.some(call => call.path === "jellyfin/now-playing/" + id + "/control")).toBe(true));
  expect(JSON.parse(String(calls.find(call => call.path.endsWith("/control"))!.init.body))).toEqual({ action: "pause" });
  fireEvent.click(await screen.findByRole("button", { name: /Play next episode/ }));
  await waitFor(() => expect(calls.some(call => call.path === "jellyfin/now-playing/" + id + "/next")).toBe(true));
});
