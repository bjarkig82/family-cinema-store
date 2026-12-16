// @vitest-environment jsdom
import { fireEvent, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { item, mount, receiver, screen, settings } from "./fixture";

const partial = {
  ref: item.ref, status: "partial", position: 60, duration: 600,
  updated_at: "2026-12-01T16:00:00Z", manual: false, title: "Fixture movie",
};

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
    if (path === "playback/start") return { id: "session", active: true, status: "starting" };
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
  expect(await dialog.findByText(/Waiting for the receiver/)).toBeTruthy();
});
