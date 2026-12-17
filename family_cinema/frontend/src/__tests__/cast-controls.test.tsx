// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { fireEvent, render, waitFor } from "@testing-library/react";
import { PlaybackStatus, ReceiverPanel, type Cast } from "../components/ReceiverPicker";
import { item, mount, receiver, screen } from "./fixture";

const session = { id: "b".repeat(32), active: true, status: "playing", receiver_id: receiver.entity_id,
  registry_id: receiver.registry_id, ref: item.ref, position: 30, duration: 60, item_id: null, job_id: null, reason: null };

function castView(): Cast {
  return {
    receivers: { data: [receiver], loading: false, error: undefined, reload: vi.fn() },
    sessions: { data: [session], loading: false, error: undefined, reload: vi.fn() },
    selected: undefined, preferred: receiver, setChoice: vi.fn(), releaseIdle: vi.fn(),
    command: "", error: "", canStart: false, start: vi.fn(), control: vi.fn(), snapshot: undefined,
    statusError: undefined, statusLoading: false, checkStatus: vi.fn(), unverified: vi.fn(() => false),
  };
}

it("keeps verified idle recovery available after detached playback becomes unknown", () => {
  const cast = castView();
  const view = render(<PlaybackStatus cast={cast} />);
  fireEvent.click(screen.getByRole("button", { name: "Disconnect controls" }));
  const unknown = { ...cast, sessions: { ...cast.sessions, data: [{ ...session, status: "unknown" }] } };
  view.rerender(<PlaybackStatus cast={{ ...unknown, command: "Checking…" }} />);
  const recovery = () => screen.getByRole<HTMLButtonElement>("button", { name: "Verify idle receiver and release session" });
  expect(recovery().disabled).toBe(true);
  view.rerender(<PlaybackStatus cast={{ ...unknown, unverified: () => true }} />);
  expect(recovery().disabled).toBe(true);
  view.rerender(<PlaybackStatus cast={unknown} />);
  fireEvent.click(recovery());
  expect(cast.releaseIdle).toHaveBeenCalledExactlyOnceWith(session.id);
  expect(cast.control).not.toHaveBeenCalled();
});

it("guards library device selection during failed discovery and for unavailable devices", () => {
  const cast = castView();
  const offline = { ...receiver, registry_id: "offline", entity_id: "media_player.offline", name: "Offline TV", state: "unavailable" };
  const off = { ...receiver, state: "off" };
  const discovered = { ...cast, receivers: { ...cast.receivers, data: [off, offline] } };
  const view = render(<ReceiverPanel cast={{ ...discovered, receivers: { ...discovered.receivers, error: "Discovery failed" } }} />);
  const button = (name: RegExp) => screen.getByRole<HTMLButtonElement>("button", { name });
  expect(screen.getByRole("alert").textContent).toContain("Discovery failed");
  expect(button(/Lounge TV/).textContent).toContain("Last known");
  expect(button(/Lounge TV/).disabled).toBe(true);
  fireEvent.click(button(/Lounge TV/));
  expect(cast.setChoice).not.toHaveBeenCalled();
  view.rerender(<ReceiverPanel cast={discovered} />);
  expect(screen.getByRole("option", { name: /Lounge TV.*preferred/ })).toBeTruthy();
  expect(button(/Offline TV/).disabled).toBe(true);
  fireEvent.click(button(/Offline TV/));
  fireEvent.click(button(/Lounge TV/));
  expect(cast.setChoice).toHaveBeenCalledExactlyOnceWith(off);
});

it("sets volume only on the verified receiver and lets the viewer disconnect without sending a TV command", async () => {
  const calls = mount("/library", p => p === "playback" ? [session] :
    p === "receivers" ? [{...receiver, state: "playing", supported_features: 517}] :
    p.endsWith("/control") ? session : undefined);
  const level = await screen.findByLabelText("Volume (%)");
  fireEvent.change(level, {target: {value: "35"}});
  fireEvent.click(screen.getByRole("button", {name: "Set volume"}));
  await waitFor(() => expect(calls.find(c => c.path.endsWith("/control"))?.init.body)
    .toBe(JSON.stringify({ action: "volume", volume_level: 0.35 })));
  const disconnect = screen.getByRole("button", {name: "Disconnect controls"}) as HTMLButtonElement;
  await waitFor(() => expect(disconnect.disabled).toBe(false));
  fireEvent.click(disconnect);
  expect(screen.queryByLabelText("Volume (%)")).toBeNull();
  expect(screen.getByText(/does not stop playback/i)).toBeDefined();
  expect(calls.filter(c => c.init.method === "POST")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", {name: "Reconnect controls"}));
  expect(screen.getByLabelText("Volume (%)")).toBeDefined();
});

it("hides volume when the receiver capability or registry identity does not match", async () => {
  mount("/library", p => p === "playback" ? [session] :
    p === "receivers" ? [{...receiver, state: "playing", supported_features: 517, registry_id: "replacement"}] : undefined);
  await screen.findByText("Current playback unknown", {exact: true});
  expect(screen.queryByLabelText("Volume (%)")).toBeNull();
});
