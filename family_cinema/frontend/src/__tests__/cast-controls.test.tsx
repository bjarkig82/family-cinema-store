// @vitest-environment jsdom
import { expect, it } from "vitest";
import { fireEvent, waitFor } from "@testing-library/react";
import { mount, receiver, screen } from "./fixture";

const session = { id: "b".repeat(32), active: true, status: "playing", receiver_id: receiver.entity_id,
  registry_id: receiver.registry_id, position: 30, duration: 60 };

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
