// @vitest-environment jsdom
import { expect, it } from "vitest";
import { fireEvent, waitFor, within } from "@testing-library/react";
import { mount, screen, settings } from "./fixture";

const adminConnections = [{ id: "mock", name: "Demo provider", status: "disconnected", can_manage: true }];

it("keeps TMDB attribution available if the approved remote logo cannot load", async () => {
  mount("/settings");
  const credits = within(await screen.findByRole("region", { name: "Credits" }));
  const logo = await credits.findByRole("img", { name: "TMDB" });
  expect(logo.getAttribute("src")).toBe("https://www.themoviedb.org/assets/v4/logos/v2/blue_short-8e7b30f73a4020692ccca9c88bafe5dcb6f8a62a4c6bc55cd9ba82bb2cd95f6c.svg");
  expect(logo.getAttribute("referrerpolicy")).toBe("no-referrer");
  fireEvent.error(logo);
  expect(credits.getByRole("link", { name: "TMDB" }).textContent).toBe("TMDB");
  expect(credits.getByText("This product uses the TMDB API but is not endorsed or certified by TMDB.")).toBeTruthy();
});

it("warns before changing root and saves deliberate retention choice", async () => {
  const calls = mount("/settings");
  const root = await screen.findByLabelText("Storage root");
  await waitFor(() => expect(root.querySelectorAll("option").length).toBe(2));
  fireEvent.change(root, { target: { value: "disk/family_cinema" } });
  expect(screen.getByText(/Transferred read-only references stay available/i)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Retention policy"), {
    target: { value: "watched" },
  });
  expect(calls.some((c) => c.init.method === "PATCH")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
  await waitFor(() =>
    expect(
      JSON.parse(
        String(calls.find((c) => c.init.method === "PATCH")?.init.body),
      ),
    ).toMatchObject({
      storage_selection: "disk/family_cinema",
      retention_kind: "watched",
    }),
  );
  expect(
    (within(screen.getByRole("region", { name: "TMDB" })).getByLabelText("New provider key") as HTMLInputElement).value,
  ).toBe("");
  expect(settings.theme).toBe("auto");
});

it("submits a new credential only to the write-only endpoint and clears the field", async () => {
  const calls = mount("/settings", (p) =>
    p === "settings/provider-keys/tmdb" ? { configured: true } : undefined,
  );
  const tmdb = within(await screen.findByRole("region", { name: "TMDB" }));
  const input = tmdb.getByLabelText("New provider key") as HTMLInputElement;
  expect(input.type).toBe("password");
  fireEvent.change(input, { target: { value: "synthetic-test-value" } });
  fireEvent.click(tmdb.getByRole("button", { name: "Replace key" }));
  await screen.findByText("Credential saved.");
  expect(input.value).toBe("");
  expect(
    calls
      .filter((c) => String(c.init.body).includes("synthetic-test-value"))
      .map((c) => c.path),
  ).toEqual(["settings/provider-keys/tmdb"]);
  expect(document.body.textContent).not.toContain("synthetic-test-value");
});

it("saves the receiver entity and registry identity together", async () => {
  const calls = mount("/settings");
  const select = await screen.findByLabelText("Preferred receiver");
  await screen.findByRole("option", {name:"Lounge TV"});
  fireEvent.change(select, {target:{value:"lounge-registry"}});
  fireEvent.click(screen.getByRole("button", {name:"Save settings"}));
  await waitFor(() => expect(
    JSON.parse(String(calls.find(c => c.init.method === "PATCH")?.init.body))
  ).toEqual({preferred_receiver:{entity_id:"media_player.lounge", registry_id:"lounge-registry"}}));
});

it("configures OMDb for both ratings without a dataset refresh", async () => {
  const calls = mount("/settings", path => {
    if (path === "settings/providers") return adminConnections;
    if (path === "settings/provider-keys/omdb") return {configured: true};
    if (path === "settings/omdb/test") return {status: "connected", message: "OMDb connection successful.", sample_title: "The Shawshank Redemption", imdb: 9.3, rotten_tomatoes: 89};
  });
  const omdb = within(await screen.findByRole("region", { name: "OMDb" }));
  expect(within(screen.getByRole("region", { name: "TMDB" })).getByText("Configured")).toBeTruthy();
  expect(omdb.getByText("Not configured")).toBeTruthy();
  expect(within(screen.getByRole("region", { name: "Common Sense Media" })).getByText("Not configured")).toBeTruthy();
  expect(within(screen.getByRole("region", { name: "Screenwise" })).getByText("No key required")).toBeTruthy();
  expect(screen.getByRole("link", {name:"Get an OMDb API key"})).toBeTruthy();
  expect(screen.queryByRole("button", {name:"Refresh IMDb ratings"})).toBeNull();
  await within(screen.getByRole("region", {name: "TMDB"})).findByRole("button", {name: "Test connection"});
  expect(screen.queryByRole("heading", { name: "Media providers" })).toBeNull();
  fireEvent.change(omdb.getByLabelText("New provider key"), {target:{value:"synthetic-omdb"}});
  fireEvent.click(omdb.getByRole("button", {name:"Add key"}));
  await screen.findByText(/OMDb connection successful.*The Shawshank Redemption/);
  expect(calls.some(c => c.path === "settings/omdb/test" && c.init.method === "POST")).toBe(true);
  expect(calls.filter(c => String(c.init.body).includes("synthetic-omdb")).map(c => c.path)).toEqual(["settings/provider-keys/omdb"]);
});


it("tests a previously stored OMDb key and displays a rejected-key diagnostic", async () => {
  const calls = mount("/settings", path => {
    if (path === "settings/providers") return adminConnections;
    if (path === "settings") return {...settings, provider_keys: {tmdb: true, omdb: true}};
    if (path === "settings/omdb/test") return {status: "invalid_key", message: "OMDb rejected the key. Check activation."};
  });
  const omdb = within(await screen.findByRole("region", {name: "OMDb"}));
  fireEvent.click(await omdb.findByRole("button", {name: "Test connection"}));
  await screen.findByText("OMDb rejected the key. Check activation.");
  expect(calls.some(c => c.path === "settings/omdb/test" && c.init.method === "POST")).toBe(true);
  expect(calls.some(c => c.path === "settings/provider-keys/omdb")).toBe(false);
});

it.each([
  ["relay_port_disabled", /Under Network, give the/, false],
  ["relay_unavailable", /couldn't find this machine's local network address/, true],
])("explains the Cast media relay step Plex casting is waiting for (%s)", async (relay_problem, step, override) => {
  mount("/settings", path => {
    if (path === "settings/plex") return { status: "connected", can_manage: true, authorization_url: null };
    if (path === "settings/plex/cast")
      return { configured: false, relay_problem, enabled: false, assigned: false, authorization_url: null };
  });
  await screen.findByText(step);
  expect(!!screen.queryByText("plex_cast_url")).toBe(override);
});
