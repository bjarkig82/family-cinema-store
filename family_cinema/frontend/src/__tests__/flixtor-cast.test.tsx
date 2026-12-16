// @vitest-environment jsdom
import { fireEvent, waitFor, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { mount, receiver, screen, settings as appSettings, type Handler } from "./fixture";

const movieLink = { status: "found", url: "https://flixtor.vip/watch/movie/123/test-movie" };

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
    if (path === "settings/flixtor") return { enabled: true, can_manage: true };
  });
  const card = await openWatchPanel();
  expect(calls.some(call => call.path === "settings/flixtor")).toBe(false);
  fireEvent.change(card.getByLabelText("Streaming service"), { target: { value: "flixtor" } });
  const select = await card.findByLabelText("Playback target");
  return { calls, card, select };
}

it("requests a server-resolved movie cast only after an explicit click", async () => {
  const { calls, card, select } = await openCast(path => path === "flixtor/cast"
    ? { status: "requested" } : undefined);
  const button = card.getByRole("button", { name: "Cast movie (experimental)" }) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  fireEvent.change(select, { target: { value: receiver.registry_id } });
  await waitFor(() => expect(button.disabled).toBe(false));
  expect(calls.some(call => call.path === "flixtor/cast")).toBe(false);
  expect(window.location.hash).toBe("#/title/movie/42");

  fireEvent.click(button);
  await card.findByText("Cast requested. Check the TV for playback.");
  const request = calls.find(call => call.path === "flixtor/cast")!;
  expect(JSON.parse(String(request.init.body))).toEqual({
    kind: "movie", id: 42, receiver_id: receiver.entity_id, registry_id: receiver.registry_id,
  });
  expect(new Headers(request.init.headers).get("X-Family-Cinema-Streaming")).toBe("1");
  expect(button.disabled).toBe(true);
  expect(window.location.hash).toBe("#/title/movie/42");
});

it("uses the preferred receiver without auto-starting", async () => {
  const { calls, card } = await openCast(path => {
    if (path === "settings") return {
      ...appSettings,
      preferred_receiver: { entity_id: receiver.entity_id, registry_id: receiver.registry_id },
    };
  });
  const button = card.getByRole("button", { name: "Cast movie (experimental)" }) as HTMLButtonElement;
  await waitFor(() => expect(button.disabled).toBe(false));
  expect(calls.some(call => call.path === "flixtor/cast")).toBe(false);
});

it("opts in to native playback only for the current receiver selection", async () => {
  const other = { ...receiver, entity_id: "media_player.other", registry_id: "other-registry" };
  const { calls, card, select } = await openCast(path => {
    if (path === "receivers") return [receiver, other];
    if (path === "flixtor/cast") return { status: "requested" };
  });
  const label = "Receiver uses a native player (mpv or VLC)";
  fireEvent.change(select, { target: { value: receiver.registry_id } });
  fireEvent.click(card.getByLabelText(label));
  fireEvent.change(select, { target: { value: other.registry_id } });
  expect((card.getByLabelText(label) as HTMLInputElement).checked).toBe(false);

  fireEvent.change(select, { target: { value: receiver.registry_id } });
  fireEvent.click(card.getByLabelText(label));
  fireEvent.click(card.getByRole("button", { name: "Cast movie (experimental)" }));
  await card.findByRole("status");
  const request = calls.find(call => call.path === "flixtor/cast")!;
  expect(JSON.parse(String(request.init.body))).toMatchObject({
    receiver_id: receiver.entity_id, registry_id: receiver.registry_id, native_player: true,
  });
});

it.each([{ enabled: false, can_manage: true }, { enabled: true, can_manage: false }])(
  "keeps account and administrator gates free of direct receiver discovery", async account => {
    const calls = mount("/title/movie/42", path => {
      if (path === "flixtor/title/movie/42") return movieLink;
      if (path === "settings/flixtor") return account;
    });
    const card = await openWatchPanel();
    fireEvent.change(card.getByLabelText("Streaming service"), { target: { value: "flixtor" } });
    await card.findByText(account.can_manage
      ? "Save and enable a Flixtor account in Settings before casting."
      : "A Home Assistant administrator can request direct Cast.");
    expect(calls.some(call => call.path === "receivers")).toBe(false);
    expect(card.queryByRole("button", { name: "Cast movie (experimental)" })).toBeNull();
  });

it.each(["playing", "paused", "buffering"])("explicitly replaces %s playback", async state => {
  const { calls, card } = await openCast(path => {
    if (path === "receivers") return [{ ...receiver, state, supported_features: receiver.supported_features | 4096 }];
    if (path === "flixtor/cast") return { status: "requested" };
  });
  fireEvent.change(card.getByLabelText("Playback target"), { target: { value: receiver.registry_id } });
  const button = card.getByRole("button", { name: "Stop playback and cast" }) as HTMLButtonElement;
  expect(button.disabled).toBe(false);
  expect(calls.some(call => call.path === "flixtor/cast")).toBe(false);
  fireEvent.click(button);
  await card.findByText("Cast requested. Check the TV for playback.");
  const request = calls.find(call => call.path === "flixtor/cast")!;
  expect(JSON.parse(String(request.init.body))).toEqual({
    kind: "movie", id: 42, receiver_id: receiver.entity_id, registry_id: receiver.registry_id, replace_playback: true,
  });
});

it("blocks replacement when the busy receiver cannot stop playback", async () => {
  const { card } = await openCast(path => path === "receivers"
    ? [{ ...receiver, state: "playing", supported_features: 512 }] : undefined);
  fireEvent.change(card.getByLabelText("Playback target"), { target: { value: receiver.registry_id } });
  await card.findByText("Stop playback on the receiver before casting.");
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
  expect(card.queryByText(/Cast requested/)).toBeNull();
  expect(calls.filter(call => call.path === "flixtor/cast")).toHaveLength(1);
});
