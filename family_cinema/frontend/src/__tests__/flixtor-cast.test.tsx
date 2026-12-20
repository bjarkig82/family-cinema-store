// @vitest-environment jsdom
import { fireEvent, waitFor, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { item, mount, receiver, screen, settings as appSettings, type Handler } from "./fixture";

const movieLink = { status: "found", url: "https://flixtor.vip/watch/movie/123/test-movie" };
const launch = { status: "requested", session_id: "a".repeat(32) };
const newSession = {
  id: launch.session_id, ref: item.ref, receiver_name: receiver.name, status: "requested", controls: [],
  position: null, duration: null, volume: null, muted: null, message: null,
};

async function openWatchPanel() {
  fireEvent.click(await screen.findByRole("button", { name: "Watch on TV" }));
  const panel = within(await screen.findByRole("region", { name: "Watch on TV" }));
  await panel.findByRole("option", { name: "Flixtor" });
  return panel;
}

async function openCast(custom: Handler = () => undefined) {
  const calls = mount("/title/movie/42", (path, init) => {
    const result = custom(path, init);
    if (result !== undefined) return result;
    if (path === "flixtor/title/movie/42") return movieLink;
    if (path === "flixtor/now-playing") return [
      { ...newSession, id: "b".repeat(32), receiver_name: "Bedroom TV", status: "playing", controls: ["pause"] },
      newSession,
    ];
  });
  const card = await openWatchPanel();
  fireEvent.change(card.getByLabelText("Streaming service"), { target: { value: "flixtor" } });
  const select = await card.findByLabelText("Playback target");
  return { calls, card, select };
}

it("lets a regular user request a movie cast without opening administrator settings", async () => {
  const { calls, card, select } = await openCast(path => {
    if (path === "profile") return { id: "viewer", is_admin: false };
    if (path === "flixtor/cast") return launch;
  });
  const button = card.getByRole("button", { name: "Cast movie (experimental)" }) as HTMLButtonElement;
  expect(screen.queryByRole("link", { name: "Settings" })).toBeNull();
  expect(button.disabled).toBe(true);
  fireEvent.change(select, { target: { value: receiver.registry_id } });
  await waitFor(() => expect(button.disabled).toBe(false));
  expect(card.queryByRole("checkbox", { name: /uses a native player/ })).toBeNull();
  expect(calls.some(call => call.path === "flixtor/cast")).toBe(false);
  expect(window.location.hash).toBe("#/title/movie/42");

  fireEvent.click(button);
  expect(await screen.findByText("Lounge TV · Connecting")).toBeTruthy();
  expect((screen.getByLabelText("Playback target") as HTMLSelectElement).value).toBe(launch.session_id);
  const request = calls.find(call => call.path === "flixtor/cast")!;
  expect(JSON.parse(String(request.init.body))).toEqual({
    kind: "movie", id: 42, receiver_id: receiver.entity_id, registry_id: receiver.registry_id,
    native_player: true,
  });
  expect(new Headers(request.init.headers).get("X-Family-Cinema-Streaming")).toBe("1");
  expect(calls.some(call => call.path === "settings/flixtor")).toBe(false);
  expect(window.location.hash).toBe("#/now-playing?session=" + launch.session_id);
});

it("uses the preferred receiver without auto-starting", async () => {
  const { calls, card } = await openCast(path => {
    if (path === "settings") return {
      ...appSettings,
      preferred_receiver: { entity_id: receiver.entity_id, registry_id: receiver.registry_id },
    };
    if (path === "flixtor/cast") return launch;
  });
  const button = card.getByRole("button", { name: "Cast movie (experimental)" }) as HTMLButtonElement;
  await waitFor(() => expect(button.disabled).toBe(false));
  expect(calls.some(call => call.path === "flixtor/cast")).toBe(false);

  fireEvent.click(button);
  await screen.findByRole("heading", { name: "Now Playing" });
  const request = calls.find(call => call.path === "flixtor/cast")!;
  expect(JSON.parse(String(request.init.body))).toMatchObject({
    receiver_id: receiver.entity_id, registry_id: receiver.registry_id, native_player: true,
  });
});

it("lets the viewer start a partially watched cast from the beginning", async () => {
  const { calls, card, select } = await openCast(path => {
    if (path.startsWith("progress?")) return { status: "partial", position: 60, duration: 120 };
    if (path === "flixtor/cast") return launch;
  });
  const resume = await card.findByRole("checkbox", { name: "Resume from 1:00" }) as HTMLInputElement;
  expect(resume.checked).toBe(true);
  fireEvent.click(resume);
  fireEvent.change(select, { target: { value: receiver.registry_id } });
  fireEvent.click(card.getByRole("button", { name: "Cast movie (experimental)" }));
  await screen.findByRole("heading", { name: "Now Playing" });
  const request = calls.find(call => call.path === "flixtor/cast")!;
  expect(JSON.parse(String(request.init.body))).toMatchObject({ resume: false });
});

it.each(["playing", "paused", "buffering"])("explicitly replaces %s playback", async state => {
  const { calls, card } = await openCast(path => {
    if (path === "receivers") return [{ ...receiver, state, supported_features: receiver.supported_features | 4096 }];
    if (path === "flixtor/cast") return launch;
  });
  fireEvent.change(card.getByLabelText("Playback target"), { target: { value: receiver.registry_id } });
  const button = card.getByRole("button", { name: "Stop playback and cast" }) as HTMLButtonElement;
  expect(button.disabled).toBe(false);
  expect(calls.some(call => call.path === "flixtor/cast")).toBe(false);
  fireEvent.click(button);
  await screen.findByRole("heading", { name: "Now Playing" });
  const request = calls.find(call => call.path === "flixtor/cast")!;
  expect(JSON.parse(String(request.init.body))).toEqual({
    kind: "movie", id: 42, receiver_id: receiver.entity_id, registry_id: receiver.registry_id,
    native_player: true, replace_playback: true,
  });
});

it("blocks replacement when the busy receiver cannot stop playback", async () => {
  const { card } = await openCast(path => path === "receivers"
    ? [{ ...receiver, state: "playing", supported_features: 512 }] : undefined);
  fireEvent.change(card.getByLabelText("Playback target"), { target: { value: receiver.registry_id } });
  await card.findByText("Lounge TV is busy and can't be stopped from here. Stop it on the TV, then cast.");
  expect((card.getByRole("button", { name: "Cast movie (experimental)" }) as HTMLButtonElement).disabled).toBe(true);
});

it("shows a safe failure and permits an explicit retry", async () => {
  const { calls, card, select } = await openCast(path => path === "flixtor/cast"
    ? new Response(JSON.stringify({ detail: "Flixtor did not provide a compatible Cast-enabled stream. Use its own player." }), {
      status: 409, headers: { "Content-Type": "application/json" },
    }) : undefined);
  fireEvent.change(select, { target: { value: receiver.registry_id } });
  const button = card.getByRole("button", { name: "Cast movie (experimental)" }) as HTMLButtonElement;
  await waitFor(() => expect(button.disabled).toBe(false));
  fireEvent.click(button);
  await card.findByRole("alert");
  expect(card.getByRole("alert").textContent).toContain("compatible Cast-enabled stream");
  expect(button.disabled).toBe(false);
  expect(window.location.hash).toBe("#/title/movie/42");
  expect(calls.filter(call => call.path === "flixtor/cast")).toHaveLength(1);
});

const subtitleKey = "family-cinema:last-subtitles:fixture:true:";
const subtitlePath = "flixtor/subtitles/movie/42";
const offered = { available: true, choices: [{ label: "English", default: true }, { label: "French", default: false }] };

async function pickTv(card: ReturnType<typeof within>, select: HTMLElement) {
  fireEvent.change(select, { target: { value: receiver.registry_id } });
  const button = card.getByRole("button", { name: "Cast movie (experimental)" }) as HTMLButtonElement;
  await waitFor(() => expect(button.disabled).toBe(false));
  return button;
}

it("starts at the remembered subtitles and sends them", async () => {
  localStorage.setItem(subtitleKey, JSON.stringify("French"));
  const { calls, card, select } = await openCast(path => {
    if (path === subtitlePath) return offered;
    if (path === "flixtor/cast") return launch;
  });
  const picker = await card.findByLabelText("Subtitles") as HTMLSelectElement;
  await waitFor(() => expect(picker.value).toBe("French"));
  fireEvent.click(await pickTv(card, select));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(JSON.parse(String(calls.find(call => call.path === "flixtor/cast")!.init.body))).toMatchObject({
    subtitles: "French",
  });
});

it("falls back to Off when the remembered label isn't offered", async () => {
  localStorage.setItem(subtitleKey, JSON.stringify("German"));
  const { calls, card, select } = await openCast(path => {
    if (path === subtitlePath) return offered;
    if (path === "flixtor/cast") return launch;
  });
  const picker = await card.findByLabelText("Subtitles") as HTMLSelectElement;
  await card.findByRole("option", { name: "French" });
  expect(picker.value).toBe("");
  fireEvent.click(await pickTv(card, select));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(JSON.parse(String(calls.find(call => call.path === "flixtor/cast")!.init.body))).not.toHaveProperty("subtitles");
});

it("disables the picker with the relay hint when subtitles aren't available", async () => {
  const { card } = await openCast(path => path === subtitlePath ? { available: false, choices: [] } : undefined);
  const picker = await card.findByLabelText("Subtitles") as HTMLSelectElement;
  await card.findByText("Subtitles need the Cast media relay. Ask an administrator to set it up.");
  expect(picker.disabled).toBe(true);
});

it("shows No subtitles from Flixtor when the list is empty", async () => {
  const { card } = await openCast(path => path === subtitlePath ? { available: true, choices: [] } : undefined);
  await card.findByText("No subtitles from Flixtor");
});

it("remembers the choice after a successful cast", async () => {
  const { card, select } = await openCast(path => {
    if (path === subtitlePath) return offered;
    if (path === "flixtor/cast") return launch;
  });
  const picker = await card.findByLabelText("Subtitles");
  await card.findByRole("option", { name: "French" });
  fireEvent.change(picker, { target: { value: "English" } });
  fireEvent.click(await pickTv(card, select));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(localStorage.getItem(subtitleKey)).toBe(JSON.stringify("English"));
});

it("keeps Cast available while subtitles load and sends no subtitles", async () => {
  localStorage.setItem(subtitleKey, JSON.stringify("French"));
  const { calls, card, select } = await openCast(path => {
    if (path === subtitlePath) return new Promise(() => {});
    if (path === "flixtor/cast") return launch;
  });
  await card.findByText("Loading subtitles…");
  fireEvent.click(await pickTv(card, select));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(JSON.parse(String(calls.find(call => call.path === "flixtor/cast")!.init.body))).not.toHaveProperty("subtitles");
});

it("keeps the remembered choice when subtitles never load", async () => {
  localStorage.setItem(subtitleKey, JSON.stringify("French"));
  const { card, select } = await openCast(path => {
    if (path === subtitlePath) return new Promise(() => {});
    if (path === "flixtor/cast") return launch;
  });
  fireEvent.click(await pickTv(card, select));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(localStorage.getItem(subtitleKey)).toBe(JSON.stringify("French"));
});

it("keeps the remembered choice when this title doesn't offer it", async () => {
  localStorage.setItem(subtitleKey, JSON.stringify("French"));
  const { card, select } = await openCast(path => {
    if (path === subtitlePath) return { available: true, choices: [{ label: "English", default: true }] };
    if (path === "flixtor/cast") return launch;
  });
  await card.findByRole("option", { name: "English" });
  fireEvent.click(await pickTv(card, select));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(localStorage.getItem(subtitleKey)).toBe(JSON.stringify("French"));
});

it("remembers Off when the viewer explicitly picks it", async () => {
  localStorage.setItem(subtitleKey, JSON.stringify("French"));
  const { card, select } = await openCast(path => {
    if (path === subtitlePath) return offered;
    if (path === "flixtor/cast") return launch;
  });
  const picker = await card.findByLabelText("Subtitles") as HTMLSelectElement;
  await waitFor(() => expect(picker.value).toBe("French"));
  fireEvent.change(picker, { target: { value: "" } });
  fireEvent.click(await pickTv(card, select));
  await screen.findByRole("heading", { name: "Now Playing" });
  expect(localStorage.getItem(subtitleKey)).toBe("null");
});
