// @vitest-environment jsdom
import { fireEvent, waitFor, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { item, mount, movie, receiver, screen, settings } from "./fixture";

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
  const resume = dialog.getByRole("button", { name: "Resume on TV" }) as HTMLButtonElement;
  await waitFor(() => expect(resume.disabled).toBe(false));
  fireEvent.click(resume);
  await waitFor(() => expect(calls.some(call => call.path === "playback/start")).toBe(true));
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

it("shows Continue watching as posters and resumes the exact Plex episode from its title page", async () => {
  const ref = { series: { kind: "tv", tmdb_id: 42 }, season: 1, episode: 2 };
  const series = { ...movie, ref: ref.series, title: "Fixture series", seasons: [{ season: 1, name: "Season 1" }],
    poster_url: "https://image.tmdb.org/t/p/w500/series.jpg" };
  const calls = mount("/", path => {
    if (path === "progress/history?status=partial&limit=20") return { items: [
      { ...partial, ref, title: "Fixture series", source: "plex" },
      { ...partial, ref: { ...ref, episode: 1 }, title: "Fixture series", source: "plex" },
      partial,
    ], next_cursor: null };
    if (path === "titles/tv/42") return series;
    if (path === "titles/tv/42/seasons/1") return [
      { ref: { ...ref, episode: 1 }, title: "Pilot", overview: "", runtime_minutes: 30 },
      { ref, title: "Second", overview: "", runtime_minutes: 30 },
    ];
    if (path.startsWith("progress?")) return { status: "partial", position: 60, duration: 600, source: "plex" };
    if (path === "plex/title/tv/42/1/2") return { status: "found", matches: [
      { url: "https://app.plex.tv/desktop/#!/server/demo/details?key=%2Flibrary%2Fmetadata%2F83", server: "Fixture" },
    ] };
    if (path === "plex/cast-access") return { can_cast: true };
    if (path === "settings") return { ...settings, preferred_receiver: receiver };
    if (path === "plex/cast") return launch;
  });
  const shelf = within(await screen.findByRole("region", { name: "Continue watching" }, { timeout: 3000 }));
  // One card per title, newest episode first, with no Resume button of its own.
  const links = await shelf.findAllByRole("link", { name: /^Fixture/ });
  expect(links.map(link => link.getAttribute("aria-label"))).toEqual([
    "Fixture series · S1 E2 · 9:00 left", "Fixture movie · 9:00 left",
  ]);
  expect(shelf.queryByRole("button", { name: /^Resume/ })).toBeNull();
  await waitFor(() => expect(links[0].querySelector("img")?.getAttribute("src"))
    .toBe("https://image.tmdb.org/t/p/w500/series.jpg"));
  expect(links[0].getAttribute("href")).toMatch(/\/title\/tv\/42\?season=1&episode=2$/);
  expect(shelf.getByRole("link", { name: "See all watch history" }).getAttribute("href")).toMatch(/\/history$/);
  // Like the other rows, the card shows only the name; the episode and time left show on hover.
  expect(shelf.queryByText("S1 E2 · 9:00 left")).toBeNull();
  fireEvent.mouseEnter(links[0].closest("li")!);
  expect(shelf.getByText("S1 E2 · 9:00 left")).toBeTruthy();

  fireEvent.click(links[0]);
  fireEvent.click(await screen.findByRole("button", { name: "Resume on TV" }, { timeout: 3000 }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByRole("heading", { name: "Resume Fixture series · S1 E2" })).toBeTruthy();
  await dialog.findByRole("option", { name: /Lounge TV/ });
  fireEvent.click(dialog.getByRole("button", { name: "Resume on Plex" }));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(JSON.parse(String(calls.find(call => call.path === "plex/cast")?.init.body))).toMatchObject({
    ref, server_id: "demo", rating_key: "83", resume: true,
  });
});

it("shows saved progress on the title page and resumes from there", async () => {
  mount("/title/movie/42");
  expect(await screen.findByText("Watched 1:00 of 10:00")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Resume on TV" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByRole("heading", { name: "Resume Test movie" })).toBeTruthy();
  expect(dialog.getByText("Saved position · 1:00")).toBeTruthy();
});

it("plays from the start on a TV that can't seek, and offers the title's own choices", async () => {
  const calls = mount("/title/movie/42", path => {
    if (path === "receivers") return [{ ...receiver, supported_features: 512 }];
    if (path === "playback/start") return { id: "c".repeat(32), ref: item.ref, receiver_id: receiver.entity_id,
      status: "starting", active: false, position: null, duration: null, item_id: item.id };
  });
  fireEvent.click(await screen.findByRole("button", { name: "Resume on TV" }));
  const dialog = within(await screen.findByRole("dialog"));
  fireEvent.change(await dialog.findByLabelText("Cast receiver"), { target: { value: receiver.registry_id } });
  expect(await dialog.findByText(/cannot seek to a saved position/)).toBeTruthy();
  const start = dialog.getByRole("button", { name: "Play from start" }) as HTMLButtonElement;
  await waitFor(() => expect(start.disabled).toBe(false));
  fireEvent.click(start);
  await waitFor(() => expect(calls.some(call => call.path === "playback/start")).toBe(true));
  expect(JSON.parse(String(calls.find(call => call.path === "playback/start")?.init.body)))
    .toMatchObject({ item_id: item.id, resume: false });
  fireEvent.click(dialog.getByRole("button", { name: "Choose another way to watch" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByRole("region", { name: "Watch on TV" })).toBeTruthy();
});

it("Flixtor resume sends the remembered subtitles as optional", async () => {
  localStorage.setItem("family-cinema:last-subtitles:fixture:true:", JSON.stringify("English"));
  const calls = mount("/history", path => {
    if (path === "progress/history") return { items: [{ ...partial, source: "flixtor" }], next_cursor: null };
    if (path === "settings") return { ...settings, preferred_receiver: receiver };
    if (path === "flixtor/cast") return launch;
  });
  fireEvent.click(await screen.findByRole("button", { name: "Resume Fixture movie" }));
  const dialog = within(screen.getByRole("dialog"));
  await dialog.findByRole("option", { name: /Lounge TV/ });
  expect(dialog.queryByLabelText("Subtitles")).toBeNull();
  fireEvent.click(dialog.getByRole("button", { name: "Resume on Flixtor" }));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(JSON.parse(String(calls.find(call => call.path === "flixtor/cast")?.init.body))).toMatchObject({
    subtitles: "English", subtitles_optional: true,
  });
});

it("offers Jellyfin resume for jellyfin progress", async () => {
  const jellyfinId = "a".repeat(32);
  const calls = mount("/history", path => {
    if (path === "progress/history") return { items: [{ ...partial, source: "jellyfin" }], next_cursor: null };
    if (path === "jellyfin/title/movie/42") return { status: "found", matches: [{
      item_id: jellyfinId, library: "Movies",
      url: "http://192.0.2.10:8096/web/#/details?id=" + jellyfinId + "&serverId=" + "b".repeat(32),
    }] };
    if (path === "jellyfin/cast-access") return { can_cast: true };
    if (path === "jellyfin/cast") return launch;
    if (path === "settings") return { ...settings, preferred_receiver: receiver };
  });
  fireEvent.click(await screen.findByRole("button", { name: "Resume Fixture movie" }));
  const dialog = within(await screen.findByRole("dialog"));
  await dialog.findByRole("option", { name: /Lounge TV/ });
  fireEvent.click(dialog.getByRole("button", { name: "Resume on Jellyfin" }));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(JSON.parse(String(calls.find(call => call.path === "jellyfin/cast")?.init.body))).toMatchObject({
    ref: item.ref, item_id: jellyfinId, resume: true,
  });
});

it("explains when no Jellyfin stream matches a Jellyfin resume", async () => {
  mount("/history", path => {
    if (path === "progress/history") return { items: [{ ...partial, source: "jellyfin" }], next_cursor: null };
    if (path === "jellyfin/title/movie/42") return { status: "not_found", matches: [] };
  });
  fireEvent.click(await screen.findByRole("button", { name: "Resume Fixture movie" }));
  expect(await screen.findByText("A matching Jellyfin stream is currently unavailable.")).toBeTruthy();
});
