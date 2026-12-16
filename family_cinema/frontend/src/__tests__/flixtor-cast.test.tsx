// @vitest-environment jsdom
import { fireEvent, waitFor, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { mount, receiver, screen, settings as appSettings, type Handler } from "./fixture";

async function openCast(custom: Handler = () => undefined) {
  const calls = mount("/title/movie/42", (path, init) => {
    const result = custom(path, init);
    if (result !== undefined) return result;
    if (path === "settings/flixtor") return { enabled: true, can_manage: true };
  });
  const card = within(await screen.findByRole("region", { name: "Flixtor" }));
  const summary = card.getByText("Experimental direct Cast", { selector: "summary" });
  expect(calls.some(call => call.path === "settings/flixtor")).toBe(false);
  fireEvent.click(summary);
  const select = await card.findByLabelText("Cast receiver");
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
  await card.findByText("Cast requested. Check the TV; playback is not confirmed.");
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
    const calls = mount("/title/movie/42", path => path === "settings/flixtor" ? account : undefined);
    const card = within(await screen.findByRole("region", { name: "Flixtor" }));
    await waitFor(() => expect(calls.some(call => call.path === "receivers")).toBe(true));
    const before = calls.filter(call => call.path === "receivers").length;
    fireEvent.click(card.getByText("Experimental direct Cast", { selector: "summary" }));
    await card.findByText(account.can_manage
      ? "Save and enable a Flixtor account in Settings before casting."
      : "A Home Assistant administrator can request direct Cast.");
    expect(calls.filter(call => call.path === "receivers")).toHaveLength(before);
    expect(card.queryByRole("button", { name: "Cast movie (experimental)" })).toBeNull();
  });

it("refuses a busy receiver and recovers from a resolver failure", async () => {
  const { card } = await openCast(path => path === "receivers"
    ? [{ ...receiver, state: "playing" }] : undefined);
  fireEvent.change(card.getByLabelText("Cast receiver"), { target: { value: receiver.registry_id } });
  await card.findByText("The selected receiver is already in use.");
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
