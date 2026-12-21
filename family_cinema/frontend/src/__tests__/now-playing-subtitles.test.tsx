// @vitest-environment jsdom
import { fireEvent, waitFor } from "@testing-library/react";
import { expect, it } from "vitest";
import { item, mount, receiver, screen } from "./fixture";

const id = "c".repeat(32);
const base = {
  id, ref: item.ref, receiver_name: receiver.name, status: "playing", controls: ["pause", "stop"],
  position: 30, duration: 600, volume: 0.5, muted: false, message: null,
};
const withSubtitles = (over: object = {}, subtitles: object | null = {
  available: true, active: null, choices: ["English", "French"],
}) => [{ ...base, subtitles, ...over }];
const remembered = () => {
  const key = Object.keys(localStorage).find(k => k.startsWith("family-cinema:last-subtitles:"));
  return key ? JSON.parse(localStorage.getItem(key)!) : undefined;
};

function open(sessions: unknown[], custom: (path: string, init: RequestInit) => unknown = () => undefined) {
  return mount("/now-playing?session=" + id, (path, init) => {
    const result = custom(path, init);
    if (result !== undefined) return result;
    if (path === "flixtor/now-playing") return sessions;
  });
}

it("changing subtitles posts to the session and remembers it", async () => {
  const calls = open(withSubtitles(), path =>
    path === "flixtor/now-playing/" + id + "/subtitles" ? { status: "requested", session_id: id } : undefined);
  const select = await screen.findByLabelText("Subtitles") as HTMLSelectElement;
  expect(screen.getByText("Changing subtitles restarts playback on the TV at the current spot.")).toBeTruthy();
  expect(screen.getByText("Original audio (Flixtor offers one)")).toBeTruthy();
  fireEvent.change(select, { target: { value: "French" } });
  await waitFor(() => expect(calls.some(call => call.path === "flixtor/now-playing/" + id + "/subtitles")).toBe(true));
  const request = calls.find(call => call.path.endsWith("/subtitles"))!;
  expect(request.init.method).toBe("POST");
  expect(JSON.parse(String(request.init.body))).toEqual({ subtitles: "French" });
  expect(new Headers(request.init.headers).get("X-Family-Cinema-Streaming")).toBe("1");
  await waitFor(() => expect(remembered()).toBe("French"));
});

it("the picker is disabled while connecting", async () => {
  open(withSubtitles({ status: "requested", controls: [] }));
  const connecting = await screen.findByLabelText("Subtitles") as HTMLSelectElement;
  expect(connecting.disabled).toBe(true);
  expect(connecting.value).toBe("");
});

it("the picker is disabled while a change is in flight", async () => {
  let release: (value: unknown) => void = () => {};
  const gate = new Promise(resolve => { release = resolve; });
  open(withSubtitles({}, { available: true, active: "English", choices: ["English", "French"] }),
    path => path.endsWith("/subtitles") ? gate.then(() => ({ status: "requested", session_id: id })) : undefined);
  const select = await screen.findByLabelText("Subtitles") as HTMLSelectElement;
  expect(select.value).toBe("English");
  expect(select.disabled).toBe(false);
  fireEvent.change(select, { target: { value: "French" } });
  await waitFor(() => expect(select.disabled).toBe(true));
  release(undefined);
  await waitFor(() => expect(select.disabled).toBe(false));
});

it("the picker stays disabled until the reloaded session arrives", async () => {
  let changed = false;
  let release: (value: unknown) => void = () => {};
  const reloaded = new Promise(resolve => { release = resolve; });
  const english = { available: true, active: "English", choices: ["English", "French"] };
  const calls = open(withSubtitles({}, english), path => {
    if (path.endsWith("/subtitles")) {
      changed = true;
      return { status: "requested", session_id: id };
    }
    if (path === "flixtor/now-playing" && changed) {
      return reloaded.then(() => withSubtitles({}, { ...english, active: "French" }));
    }
  });
  const select = await screen.findByLabelText("Subtitles") as HTMLSelectElement;
  expect(select.disabled).toBe(false);
  fireEvent.change(select, { target: { value: "French" } });
  await waitFor(() => expect(calls.filter(call => call.path === "flixtor/now-playing").length).toBeGreaterThan(1));
  await new Promise(resolve => setTimeout(resolve, 50));
  expect(select.disabled).toBe(true);
  release(undefined);
  await waitFor(() => expect(select.disabled).toBe(false));
  expect(select.value).toBe("French");
});

it("Plex casts keep the unavailable rows", async () => {
  mount("/now-playing?session=" + id, path => {
    if (path === "plex/now-playing") return [{ ...base, subtitles: null }];
    if (path === "flixtor/now-playing") return [];
  });
  await screen.findByText("Lounge TV · Playing");
  expect(screen.getAllByText("Unavailable on this Cast connection")).toHaveLength(2);
  expect(screen.queryByLabelText("Subtitles")).toBeNull();
});

it("a Flixtor cast without subtitle data keeps the unavailable rows", async () => {
  open(withSubtitles({}, null));
  await screen.findByText("Lounge TV · Playing");
  expect(screen.getAllByText("Unavailable on this Cast connection")).toHaveLength(2);
});

it("shows an error notice when the change is refused", async () => {
  open(withSubtitles(), path => path.endsWith("/subtitles") ? new Response(
    JSON.stringify({ detail: "These subtitles are no longer offered. Choose again." }), { status: 409 }) : undefined);
  fireEvent.change(await screen.findByLabelText("Subtitles"), { target: { value: "French" } });
  expect(await screen.findByText("These subtitles are no longer offered. Choose again.")).toBeTruthy();
  expect(remembered()).toBeUndefined();
});
