// @vitest-environment jsdom
import { expect, it } from "vitest";
import { fireEvent, waitFor, within } from "@testing-library/react";
import { createJellyfinCache } from "../components/JellyfinDirectCast";
import { mount, screen, receiver as lounge, type Handler } from "./fixture";

const first = "a".repeat(32);
const second = "b".repeat(32);
const match = (id: string, library: string) => ({
  item_id: id, library, url: "http://192.0.2.10:8096/jf/web/#/details?id=" + id + "&serverId=" + "c".repeat(32),
});
const found = {status: "found", matches: [match(first, "Movies"), match(second, "4K Movies")]};

function openJellyfin(custom: Handler = () => undefined) {
  const calls = mount("/title/movie/42", (path, init) => {
    const result = custom(path, init);
    if (result !== undefined) return result;
    if (path.startsWith("availability?")) return [{provider: "tmdb", status: "not_configured"}];
    if (path === "jellyfin/title/movie/42") return found;
    if (path === "jellyfin/cast-access") return {can_cast: true};
    if (path === "jellyfin/cast") return {status: "requested", session_id: "d".repeat(32)};
  });
  return calls;
}

async function chooseJellyfin() {
  fireEvent.click(await screen.findByRole("button", {name: "Watch on TV"}));
  await screen.findByRole("option", {name: "Jellyfin"});
  fireEvent.change(screen.getByLabelText("Streaming service"), {target: {value: "jellyfin"}});
}

async function pickTv() {
  const target = await screen.findByLabelText("Playback target");
  await within(target).findByRole("option", {name: /Lounge TV/});
  fireEvent.change(target, {target: {value: lounge.registry_id}});
}

it("casts the chosen copy with its item id", async () => {
  const calls = openJellyfin();
  await chooseJellyfin();
  fireEvent.change(await screen.findByLabelText("Jellyfin copy"), {target: {value: match(second, "").url}});
  await pickTv();
  fireEvent.click(screen.getByRole("button", {name: "Cast movie"}));
  await screen.findByRole("heading", {name: "Now Playing"});
  const request = calls.find(call => call.path === "jellyfin/cast");
  expect(JSON.parse(String(request?.init.body))).toEqual({
    ref: {kind: "movie", tmdb_id: 42}, item_id: second,
    receiver_id: lounge.entity_id, registry_id: lounge.registry_id, native_player: true,
  });
});

it("shows the transcoding error from the server", async () => {
  const detail = "This file needs converting, and the Jellyfin user isn't allowed transcoding. Turn it on in Jellyfin or use Open in Jellyfin.";
  openJellyfin(path => path === "jellyfin/cast" ? new Response(JSON.stringify({detail}), {status: 409}) : undefined);
  await chooseJellyfin();
  await pickTv();
  fireEvent.click(await screen.findByRole("button", {name: "Cast movie"}));
  expect(await screen.findByText(detail)).toBeTruthy();
  expect(screen.getAllByRole("link", {name: /Open in Jellyfin/})).toHaveLength(2);
});

it("ignores tampered cached matches", () => {
  const cache = createJellyfinCache("profile");
  cache.set("movie/42", [match(first, "Movies")]);
  expect(cache.get("movie/42")).toEqual([match(first, "Movies")]);
  const key = Object.keys(window.sessionStorage).find(name => name.startsWith("family-cinema.jellyfin.v1."))!;
  window.sessionStorage.setItem(key, JSON.stringify([
    match(first, "Movies"),
    {...match(second, "Other"), url: "javascript:alert(1)//web/#/details?id=" + second + "&serverId=x"},
    {...match(second, "Other"), item_id: "NOT-HEX"},
    {...match(first, "Other"), url: match(second, "").url},
    {...match(first, "Other"), url: "http://host/web/#/details?id=" + first + "&serverId=a&x=1"},
    {item_id: first},
  ]));
  expect(createJellyfinCache("profile").get("movie/42")).toEqual([match(first, "Movies")]);
});

it("shows a connection hint to admins when casting needs Jellyfin", async () => {
  openJellyfin(path => path === "jellyfin/cast-access"
    ? {can_cast: false, reason: "jellyfin_connection_required"} : undefined);
  await chooseJellyfin();
  expect(await screen.findByText((_, element) => element?.tagName === "P"
    && element.textContent === "Connect a Jellyfin server in Settings to cast from it.")).toBeTruthy();
  await waitFor(() => expect(screen.queryByRole("button", {name: "Cast movie"})).toBeNull());
});

it("numbers copies whose libraries share a name", async () => {
  const third = "e".repeat(32);
  openJellyfin(path => path === "jellyfin/title/movie/42"
    ? {status: "found", matches: [match(first, "Movies"), match(second, "Movies"), match(third, "Movies")]} : undefined);
  await chooseJellyfin();
  const copies = within(await screen.findByLabelText("Jellyfin copy")).getAllByRole("option");
  expect(copies.map(option => option.textContent)).toEqual(["Movies", "Movies (2)", "Movies (3)"]);
  expect(screen.getAllByRole("link", {name: /^Open in Jellyfin/}).map(link => link.textContent)).toEqual([
    "Open in Jellyfin · Movies", "Open in Jellyfin · Movies (2)", "Open in Jellyfin · Movies (3)",
  ]);
});
