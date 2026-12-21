// @vitest-environment jsdom
import { fireEvent, waitFor, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { mount, screen } from "./fixture";

const path = "settings/jellyfin";
const disconnected = {
  status: "disconnected", can_manage: true, server_url: null, browser_url: null, server_name: null,
  user_name: null, encrypted: null, administrator: false, transcoding_allowed: true,
  checked_at: null, quick_connect_code: null,
};
const connected = {
  ...disconnected, status: "connected", server_url: "https://jellyfin.example.test",
  server_name: "Synthetic Jellyfin", user_name: "synthetic-viewer", encrypted: true,
  checked_at: "2026-12-21T10:00:00Z",
};
const headerOf = (init: RequestInit) => new Headers(init.headers).get("X-Family-Cinema-Jellyfin");

async function card() {
  return within(await screen.findByRole("region", { name: "Jellyfin server" }));
}

it("signs in with a password and shows the connected card", async () => {
  const calls = mount("/settings", (url) => {
    if (url === path + "/sign-in") return connected;
    if (url === path) return disconnected;
  });
  const jellyfin = await card();
  fireEvent.change(await jellyfin.findByLabelText("Server address"), { target: { value: "  https://jellyfin.example.test " } });
  fireEvent.change(jellyfin.getByLabelText("Address for browsers (optional)"), { target: { value: "" } });
  fireEvent.change(jellyfin.getByLabelText("Username"), { target: { value: " synthetic-viewer " } });
  const password = jellyfin.getByLabelText<HTMLInputElement>("Password");
  fireEvent.change(password, { target: { value: "synthetic password" } });
  fireEvent.click(jellyfin.getByRole("button", { name: "Sign in" }));
  await jellyfin.findByText("Synthetic Jellyfin");
  expect(jellyfin.getByText(/synthetic-viewer/)).toBeTruthy();
  expect(jellyfin.getByText(/Last checked/)).toBeTruthy();
  expect(jellyfin.getByRole("button", { name: "Disconnect Jellyfin" })).toBeTruthy();
  const write = calls.find(({ path: p }) => p === path + "/sign-in")!;
  expect(write.init.method).toBe("POST");
  expect(headerOf(write.init)).toBe("1");
  expect(JSON.parse(String(write.init.body))).toEqual({
    server_url: "https://jellyfin.example.test", username: "synthetic-viewer", password: "synthetic password",
  });
});

it("clears the password after a failed sign-in and shows the reason", async () => {
  mount("/settings", (url) => {
    if (url === path + "/sign-in") return Response.json({ detail: "Jellyfin rejected that username or password." }, { status: 422 });
    if (url === path) return disconnected;
  });
  const jellyfin = await card();
  fireEvent.change(await jellyfin.findByLabelText("Server address"), { target: { value: "http://192.168.1.5:8096" } });
  fireEvent.change(jellyfin.getByLabelText("Username"), { target: { value: "someone" } });
  const password = jellyfin.getByLabelText<HTMLInputElement>("Password");
  fireEvent.change(password, { target: { value: "wrong" } });
  fireEvent.click(jellyfin.getByRole("button", { name: "Sign in" }));
  expect((await jellyfin.findByRole("alert")).textContent).toContain("rejected that username");
  expect(password.value).toBe("");
});

it("shows the Quick Connect code and finishes when approved", async () => {
  let polls = 0;
  const calls = mount("/settings", (url, init) => {
    if (url === path + "/quick-connect") {
      if (init.method === "POST") return { ...disconnected, quick_connect_code: "123456" };
      if (init.method === "PUT") return ++polls < 2 ? { ...disconnected, quick_connect_code: "123456" } : connected;
    }
    if (url === path) return disconnected;
  });
  const jellyfin = await card();
  fireEvent.change(await jellyfin.findByLabelText("Server address"), { target: { value: " http://192.168.1.5:8096 " } });
  fireEvent.click(jellyfin.getByRole("button", { name: "Use Quick Connect" }));
  const code = await jellyfin.findByText("123456");
  expect(code.closest("p")?.textContent).toBe("Enter code 123456 in Jellyfin under your user's Quick Connect page.");
  expect(jellyfin.getByRole("button", { name: "Cancel" })).toBeTruthy();
  await jellyfin.findByText("Synthetic Jellyfin", {}, { timeout: 9000 });
  expect(polls).toBe(2);
  const start = calls.find(({ init }) => init.method === "POST")!;
  expect(headerOf(start.init)).toBe("1");
  expect(JSON.parse(String(start.init.body))).toEqual({ server_url: "http://192.168.1.5:8096" });
  expect(headerOf(calls.find(({ init }) => init.method === "PUT")!.init)).toBe("1");
}, 15000);

it("cancels Quick Connect", async () => {
  const calls = mount("/settings", (url, init) => {
    if (url === path + "/quick-connect" && init.method === "DELETE") return disconnected;
    if (url === path) return { ...disconnected, quick_connect_code: "654321" };
  });
  const jellyfin = await card();
  await jellyfin.findByText("654321");
  fireEvent.click(jellyfin.getByRole("button", { name: "Cancel" }));
  await jellyfin.findByRole("button", { name: "Use Quick Connect" });
  expect(jellyfin.queryByText("654321")).toBeNull();
  expect(headerOf(calls.find(({ init }) => init.method === "DELETE")!.init)).toBe("1");
});

it("warns about administrator accounts and missing transcoding permission", async () => {
  mount("/settings", (url) => {
    if (url === path) return { ...connected, administrator: true, transcoding_allowed: false };
  });
  const jellyfin = await card();
  await jellyfin.findByText("This is a Jellyfin administrator account. Everyone who uses Family Cinema casts through it, and it can manage your whole Jellyfin server. Sign in with an ordinary Jellyfin user instead.");
  expect(jellyfin.getByText("This Jellyfin user isn't allowed playback that requires transcoding, so files your TV can't play directly won't cast. Turn it on for this user in Jellyfin.")).toBeTruthy();
});

it("shows the unencrypted badge only for http", async () => {
  mount("/settings", (url) => {
    if (url === path) return { ...connected, server_url: "http://192.168.1.5:8096", encrypted: false };
  });
  expect(await (await card()).findByText("Not encrypted (local network)")).toBeTruthy();
});

it("hides the unencrypted badge for https and omits the warnings for an ordinary user", async () => {
  mount("/settings", (url) => { if (url === path) return connected; });
  const jellyfin = await card();
  await jellyfin.findByText("Synthetic Jellyfin");
  expect(jellyfin.queryByText("Not encrypted (local network)")).toBeNull();
  expect(jellyfin.queryByText(/administrator account/)).toBeNull();
  expect(jellyfin.queryByText(/transcoding/)).toBeNull();
});

it("saves the address for browsers", async () => {
  const calls = mount("/settings", (url, init) => {
    if (url === path + "/browser-url") return { ...connected, browser_url: JSON.parse(String(init.body)).browser_url };
    if (url === path) return connected;
  });
  const jellyfin = await card();
  fireEvent.change(await jellyfin.findByLabelText("Address for browsers"), { target: { value: " https://watch.example.test " } });
  fireEvent.click(jellyfin.getByRole("button", { name: "Save" }));
  await jellyfin.findByText("Address for browsers saved.");
  const write = calls.find(({ path: p }) => p === path + "/browser-url")!;
  expect(write.init.method).toBe("PUT");
  expect(headerOf(write.init)).toBe("1");
  expect(JSON.parse(String(write.init.body))).toEqual({ browser_url: "https://watch.example.test" });
});

it.each([
  ["ok", "Jellyfin is connected."],
  ["rejected", "Jellyfin no longer accepts this sign-in. Sign in again."],
  ["unreachable", "Family Cinema couldn't reach Jellyfin. Check the address and that the server is running."],
  ["timeout", "Jellyfin took too long to answer. Try again."],
  ["different_server", "A different Jellyfin server answered at this address. Sign in again."],
  ["outdated", "This Jellyfin server is too old. Update Jellyfin."],
  ["address_refused", "Use a secure https address for a Jellyfin server outside your local network."],
])("maps each check result to its message (%s)", async (result, message) => {
  const calls = mount("/settings", (url) => {
    if (url === path + "/check") return { result, view: connected };
    if (url === path) return connected;
  });
  const jellyfin = await card();
  fireEvent.click(await jellyfin.findByRole("button", { name: "Check Jellyfin connection" }));
  await jellyfin.findByText(message);
  const check = calls.find(({ path: p }) => p === path + "/check")!;
  expect(check.init.method).toBe("POST");
  expect(headerOf(check.init)).toBe("1");
});

it("asks to sign in again and shows the form", async () => {
  mount("/settings", (url) => {
    if (url === path) return { ...disconnected, status: "reauthorization_required", server_url: "https://jellyfin.example.test" };
  });
  const jellyfin = await card();
  await jellyfin.findByText("Jellyfin needs you to sign in again.");
  expect(jellyfin.getByLabelText<HTMLInputElement>("Server address").value).toBe("https://jellyfin.example.test");
  expect(jellyfin.getByRole("button", { name: "Sign in" })).toBeTruthy();
});

it("disconnects Jellyfin", async () => {
  const calls = mount("/settings", (url, init) => {
    if (url === path) return init.method === "DELETE" ? disconnected : connected;
  });
  const jellyfin = await card();
  fireEvent.click(await jellyfin.findByRole("button", { name: "Disconnect Jellyfin" }));
  await jellyfin.findByRole("button", { name: "Sign in" });
  expect(headerOf(calls.find(({ init }) => init.method === "DELETE")!.init)).toBe("1");
});

it("non-administrators see status only", async () => {
  mount("/settings", (url) => {
    if (url === path) return { ...disconnected, status: "connected", can_manage: false };
  });
  const jellyfin = await card();
  await jellyfin.findByText("Connected");
  expect(jellyfin.queryByRole("button")).toBeNull();
  expect(jellyfin.queryByLabelText("Server address")).toBeNull();
});

it("shows the address refusal from a failed sign-in", async () => {
  mount("/settings", (url) => {
    if (url === path + "/sign-in")
      return Response.json({ detail: "Use a secure https address for a Jellyfin server outside your local network." }, { status: 422 });
    if (url === path) return disconnected;
  });
  const jellyfin = await card();
  fireEvent.change(await jellyfin.findByLabelText("Server address"), { target: { value: "http://media.example.test" } });
  fireEvent.change(jellyfin.getByLabelText("Username"), { target: { value: "someone" } });
  fireEvent.click(jellyfin.getByRole("button", { name: "Sign in" }));
  expect((await jellyfin.findByRole("alert")).textContent)
    .toBe("Use a secure https address for a Jellyfin server outside your local network.");
});

it("keeps the check message when the check turns the account into a sign-in again", async () => {
  mount("/settings", (url) => {
    if (url === path + "/check")
      return { result: "different_server", view: { ...disconnected, status: "reauthorization_required", server_url: connected.server_url } };
    if (url === path) return connected;
  });
  const jellyfin = await card();
  fireEvent.click(await jellyfin.findByRole("button", { name: "Check Jellyfin connection" }));
  await jellyfin.findByText("A different Jellyfin server answered at this address. Sign in again.");
  expect(jellyfin.getByText("Jellyfin needs you to sign in again.")).toBeTruthy();
  expect(jellyfin.getByRole("button", { name: "Sign in" })).toBeTruthy();
});

it("clears a Quick Connect poll error once a later poll succeeds", async () => {
  let polls = 0;
  mount("/settings", (url, init) => {
    if (url === path + "/quick-connect" && init.method === "PUT")
      return ++polls === 1
        ? Response.json({ detail: "Family Cinema couldn't reach Jellyfin." }, { status: 503 })
        : { ...disconnected, quick_connect_code: "123456" };
    if (url === path) return { ...disconnected, quick_connect_code: "123456" };
  });
  const jellyfin = await card();
  await jellyfin.findByText("123456");
  expect((await jellyfin.findByRole("alert", {}, { timeout: 5000 })).textContent).toContain("couldn't reach Jellyfin");
  await waitFor(() => expect(jellyfin.queryByRole("alert")).toBeNull(), { timeout: 5000 });
  expect(polls).toBeGreaterThanOrEqual(2);
}, 15000);
