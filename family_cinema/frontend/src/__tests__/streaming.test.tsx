// @vitest-environment jsdom
import { expect, it } from "vitest";
import { cleanup, fireEvent, waitFor, within } from "@testing-library/react";
import { mount, movie, screen, settings, type Handler } from "./fixture";

const netflix = {
  provider_id: 8, name: "Netflix", service: "netflix", offer_types: ["flatrate"], scope: "title", app_name: "Netflix",
  accepts_title_link: true, configured: true, title_url: null, launch_kind: "app",
};
const rental = {
  ...netflix, provider_id: 337, name: "Disney Plus", service: "disney_plus", offer_types: ["rent", "buy"],
  app_name: "Disney+", accepts_title_link: false, configured: false,
};
const receiver = {entity_id: "media_player.tv", registry_id: "tv", platform: "androidtv_remote", name: "TV", state: "on", can_launch: true};
const cast = {...receiver, entity_id: "media_player.cast", registry_id: "cast", platform: "cast", name: "Cast receiver", can_launch: false};
const flixtorMovie = "https://flixtor.vip/watch/movie/123/test-movie";

async function openStreaming(admin = true, custom: Handler = () => undefined) {
  const calls = mount("/title/movie/42", (path, init) => {
    const result = custom(path, init);
    if (result !== undefined) return result;
    if (path === "availability/refresh") return [{
      region: "US", provider: "tmdb", status: "available", scope_status: "available", scope: "title",
      checked_at: new Date().toISOString(), expires_at: new Date(Date.now()+3600000).toISOString(),
      offers: [], link: "https://www.themoviedb.org/movie/42/watch?locale=US",
    }];
    if (path.startsWith("streaming/options?")) return {region: "US", choices: [rental, netflix], can_manage: admin};
    if (path === "streaming/receivers") return [cast, receiver, {...receiver, registry_id: "offline", state: "off", can_launch: false}];
  });
  fireEvent.click(await screen.findByRole("button", {name: "Watch on TV"}));
  const panel = within(screen.getByRole("region", {name: "Watch on TV"}));
  await panel.findByRole("option", {name: /^Netflix/});
  return {calls, select: panel.getByLabelText("Streaming service"), panel};
}
const choose = (element: HTMLElement, value: string) => fireEvent.change(element, {target: {value}});

it("adds a matched Flixtor movie alongside regional services without delaying their use", async () => {
  let finishLookup!: (value: unknown) => void;
  const lookup = new Promise(resolve => { finishLookup = resolve; });
  const {calls, select, panel} = await openStreaming(true, path => {
    if (path === "flixtor/title/movie/42") return lookup;
    if (path === "settings/flixtor") return {enabled: true, can_manage: true};
    if (path === "receivers") return [cast];
  });

  choose(select, "337");
  const target = await panel.findByLabelText("Playback target");
  await within(target).findByRole("option", {name: "TV - Android TV - Ready"});
  choose(target, "tv");
  expect(panel.getByRole("button", {name: "Open app on TV"})).toBeTruthy();
  expect(panel.queryByRole("option", {name: "Flixtor"})).toBeNull();
  finishLookup({status: "found", url: flixtorMovie});
  await panel.findByRole("option", {name: "Flixtor"});
  expect((select as HTMLSelectElement).value).toBe("337");
  choose(select, "flixtor");
  const link = panel.getByRole("link", {name: "Open on Flixtor"});
  expect(link.getAttribute("href")).toBe(flixtorMovie);
  expect(link.getAttribute("target")).toBe("_blank");
  const directTarget = await panel.findByLabelText("Playback target");
  expect(within(directTarget).queryByRole("option", {name: /^TV/})).toBeNull();
  choose(directTarget, "cast");
  expect((panel.getByRole("button", {name: "Cast movie (experimental)"}) as HTMLButtonElement).disabled).toBe(false);
  expect(calls.some(c => c.path === "streaming/launch" || c.path === "flixtor/cast")).toBe(false);
  choose(select, "337");
  const regionalTarget = await panel.findByLabelText("Playback target");
  await waitFor(() => expect((regionalTarget as HTMLSelectElement).value).toBe("tv"));
  expect(panel.getByRole("button", {name: "Open app on TV"})).toBeTruthy();
});

it("uses the series link everywhere and offers Cast only for an exact episode", async () => {
  const series = {kind: "tv", tmdb_id: 9};
  const url = "https://flixtor.example/watch/tv/9/test-series";
  const calls = mount("/title/tv/9", path => {
    if (path === "titles/tv/9") return {...movie, ref: series, seasons: [{season: 1, name: "Season 1"}]};
    if (path === "titles/tv/9/seasons/1") return [{ref: {series, season: 1, episode: 2}, title: "Episode two"}];
    if (path === "flixtor/title/tv/9") return {status: "found", url};
    if (path.startsWith("availability?")) return [{provider: "tmdb", status: "not_configured"}];
    if (path === "flixtor/cast") return {status: "requested", session_id: "c".repeat(32)};
  });
  await screen.findByRole("heading", {name: "Test movie"});
  expect(calls.some(c => c.path.startsWith("flixtor/title/"))).toBe(false);

  async function chooseFlixtor() {
    fireEvent.click(screen.getByRole("button", {name: "Watch on TV"}));
    const panel = within(screen.getByRole("region", {name: "Watch on TV"}));
    await panel.findByRole("option", {name: "Flixtor"});
    const select = panel.getByLabelText("Streaming service");
    expect(within(select).getAllByRole("option").map(o => o.textContent)).toEqual(["Choose a service", "Flixtor"]);
    choose(select, "flixtor");
    expect(panel.getByRole("link", {name: "Open series on Flixtor"}).getAttribute("href")).toBe(url);
    return panel;
  }

  const overview = await chooseFlixtor();
  expect(overview.getByText("Choose a season and episode to cast it from Flixtor.")).toBeTruthy();
  expect(overview.queryByLabelText("Playback target")).toBeNull();
  expect(overview.queryByRole("button", {name: /^Cast/})).toBeNull();

  choose(screen.getByLabelText("Season"), "1");
  await screen.findByRole("option", {name: /Episode two/});
  choose(screen.getByLabelText("Episode"), "2");
  // The panel stays open on the same source for the chosen episode.
  const panel = within(screen.getByRole("region", {name: "Watch on TV"}));
  await panel.findByRole("option", {name: "Flixtor"});
  expect((panel.getByLabelText("Streaming service") as HTMLSelectElement).value).toBe("flixtor");
  expect(panel.queryByText("Choose a season and episode to cast it from Flixtor.")).toBeNull();
  const target = await panel.findByLabelText("Playback target");
  const button = panel.getByRole("button", {name: "Cast episode (experimental)"}) as HTMLButtonElement;
  const registry = within(target).getAllByRole("option").map(o => (o as HTMLOptionElement).value).find(Boolean)!;
  choose(target, registry);
  await waitFor(() => expect(button.disabled).toBe(false));
  expect(calls.some(c => c.path === "flixtor/cast")).toBe(false);
  fireEvent.click(button);
  await waitFor(() => expect(calls.some(c => c.path === "flixtor/cast")).toBe(true));
  expect(JSON.parse(String(calls.find(c => c.path === "flixtor/cast")!.init.body))).toMatchObject({
    kind: "tv", id: 9, season: 1, episode: 2, registry_id: registry, native_player: true,
  });
  expect(calls.filter(c => c.path.startsWith("flixtor/title/")).map(c => c.path))
    .toEqual(["flixtor/title/tv/9", "flixtor/title/tv/9"]);
  expect(calls.some(c => c.path.startsWith("streaming/"))).toBe(false);
});

it("uses the selected Plex episode and never falls back to the series for a missing episode", async () => {
  const series = {kind: "tv", tmdb_id: 9};
  const seriesUrl = "https://app.plex.tv/desktop/#!/server/shared/details?key=%2Flibrary%2Fmetadata%2F502";
  const episodeUrl = seriesUrl.replace("502", "503");
  const calls = mount("/title/tv/9", path => {
    if (path === "titles/tv/9") return {...movie, ref: series, seasons: [{season: 1, name: "Season 1"}]};
    if (path === "titles/tv/9/seasons/1") return [
      {ref: {series, season: 1, episode: 2}, title: "Episode two"},
      {ref: {series, season: 1, episode: 3}, title: "Episode three"},
    ];
    if (path.startsWith("availability?")) return [{provider: "tmdb", status: "not_configured"}];
    if (path === "plex/title/tv/9" || path === "plex/title/tv/9/1/2") return {
      status: "found", matches: [{server: "Shared Plex", url: path.endsWith("/2") ? episodeUrl : seriesUrl}],
    };
    if (path === "plex/title/tv/9/1/3") return {status: "not_found", matches: []};
    if (path === "plex/cast-access") return {can_cast: true};
    if (path === "receivers") return [cast];
    if (path === "plex/cast") return {status: "requested", session_id: "a".repeat(32)};
  });

  async function openPlex() {
    fireEvent.click(await screen.findByRole("button", {name: "Watch on TV"}));
    await screen.findByRole("option", {name: "Plex"});
    choose(screen.getByLabelText("Streaming service"), "plex");
    return screen.getByRole("link", {name: "Open in Plex"}).getAttribute("href");
  }

  expect(await openPlex()).toBe(seriesUrl);
  expect(screen.getByText("Choose a season and episode to cast from Plex.")).toBeTruthy();
  expect(screen.queryByLabelText("Playback target")).toBeNull();
  choose(screen.getByLabelText("Season"), "1");
  await screen.findByRole("option", {name: /Episode three/});
  choose(screen.getByLabelText("Episode"), "3");
  // The panel stays open; an episode Plex doesn't have drops Plex from the list.
  expect(screen.getByRole("region", {name: "Watch on TV"})).toBeTruthy();
  await waitFor(() => expect(screen.queryByRole("option", {name: /Plex/})).toBeNull());
  expect(screen.queryByRole("link", {name: "Open in Plex"})).toBeNull();
  choose(screen.getByLabelText("Episode"), "2");
  await screen.findByRole("option", {name: "Plex"});
  // The earlier Plex choice comes back with the episode Plex has.
  expect((screen.getByLabelText("Streaming service") as HTMLSelectElement).value).toBe("plex");
  expect(screen.getByRole("link", {name: "Open in Plex"}).getAttribute("href")).toBe(episodeUrl);
  choose(await screen.findByLabelText("Playback target"), "cast");
  fireEvent.click(screen.getByRole("button", {name: "Cast episode"}));
  await screen.findByRole("heading", {name: "Now Playing"});
  const request = calls.find(call => call.path === "plex/cast");
  expect(JSON.parse(String(request?.init.body))).toEqual({
    ref: {series, season: 1, episode: 2}, server_id: "shared", rating_key: "503",
    receiver_id: "media_player.cast", registry_id: "cast", native_player: true,
  });
});

it("allows retrying a failed Plex access check to restore the device picker", async () => {
  let accessChecks = 0;
  const {calls, select, panel} = await openStreaming(true, path => {
    if (path === "library") return [];
    if (path === "plex/title/movie/42") return {status: "found", matches: [{
      server: "Shared Plex",
      url: "https://app.plex.tv/desktop/#!/server/shared/details?key=%2Flibrary%2Fmetadata%2F502",
    }]};
    if (path === "plex/cast-access")
      return ++accessChecks === 1 ? new Response(null, {status: 503}) : {can_cast: true};
    if (path === "receivers") return [cast];
  });

  await panel.findByRole("option", {name: "Plex"});
  choose(select, "plex");
  const failure = await panel.findByRole("alert");
  expect(panel.getByRole("link", {name: "Open in Plex"})).toBeTruthy();
  expect(panel.queryByLabelText("Playback target")).toBeNull();
  expect(calls.some(call => call.path === "receivers")).toBe(false);
  fireEvent.click(within(failure).getByRole("button", {name: "Try again"}));
  const device = await panel.findByLabelText("Playback target");
  choose(device, "cast");
  expect((panel.getByRole("button", {name: "Cast movie"}) as HTMLButtonElement).disabled).toBe(false);
});

it.each([
  ["relay_port_disabled", /Turn on the Cast media relay port under Network/],
  ["relay_unavailable", /couldn't find Home Assistant's local network address/],
])("tells an administrator what the Cast media relay needs instead of a device picker (%s)", async (reason, hint) => {
  const {select, panel} = await openStreaming(true, path => {
    if (path === "library") return [];
    if (path === "plex/title/movie/42") return {status: "found", matches: [{
      server: "Shared Plex",
      url: "https://app.plex.tv/desktop/#!/server/shared/details?key=%2Flibrary%2Fmetadata%2F502",
    }]};
    if (path === "plex/cast-access") return {can_cast: false, reason};
  });

  await panel.findByRole("option", {name: "Plex"});
  choose(select, "plex");
  await panel.findByText(hint);
  expect(panel.queryByLabelText("Playback target")).toBeNull();
  expect(panel.getByRole("link", {name: "Open in Plex"})).toBeTruthy();
});

it.each([
  {status: "not_configured"},
  {status: "not_found"},
  {status: "unavailable"},
  {status: "found", url: "https://flixtor.vip/watch/tv/123/wrong-kind"},
  new Response(null, {status: 503}),
])("keeps regional services available without a usable Flixtor match (%j)", async response => {
  const {select, panel} = await openStreaming(false, path =>
    path === "flixtor/title/movie/42" ? response : undefined);
  choose(select, "8");
  await panel.findByText(/An administrator can choose a playback target/);
  expect(panel.queryByRole("option", {name: "Flixtor"})).toBeNull();
});

it("saves household preferences explicitly and removes a saved link even without current offers", async () => {
  let enabled: string[] = [];
  let saved = true;
  const calls = mount("/settings", (path, init) => {
    if (path === "streaming/netflix-link") { saved = false; return new Response(null, {status: 204}); }
    if (path === "settings/streaming") {
      if (init.method === "PUT") enabled = JSON.parse(String(init.body)).enabled_services;
      return {services: [{id: "netflix", name: "Netflix"}], enabled_services: enabled, can_manage: true,
        saved_links: saved ? [{id: 42, kind: "movie", region: "US", url: "https://www.netflix.com/title/23"}] : []};
    }
  });
  fireEvent.click(await screen.findByRole("checkbox", {name: "Netflix"}));
  expect(calls.some(c => c.init.method === "PUT")).toBe(false);
  fireEvent.click(screen.getByRole("button", {name: "Save streaming services"}));
  await screen.findByText("Streaming services saved.");
  const put = calls.find(c => c.init.method === "PUT")!.init;
  expect(JSON.parse(String(put.body))).toEqual({enabled_services: ["netflix"]});
  expect(new Headers(put.headers).get("X-Family-Cinema-Streaming")).toBe("1");
  fireEvent.click(screen.getByRole("button", {name: "Remove Netflix link for movie 42 in US"}));
  await screen.findByText("Netflix title link removed.");
  expect(JSON.parse(String(calls.find(c => c.init.method === "DELETE")!.init.body))).toEqual({kind: "movie", id: 42, region: "US"});
});

it("compares offers, leaves selection manual, and dispatches an unmarked rental's app only on request", async () => {
  const {calls, select, panel} = await openStreaming(true, path => path === "streaming/launch" ? {status: "requested", launch_kind: "app"} : undefined);
  expect(within(select).getAllByRole("option").map(o => o.textContent)).toEqual([
    "Choose a service", "Netflix · Subscription · Household service", "Disney Plus · Rent / Buy",
  ]);
  choose(select, "337");
  const target = await panel.findByLabelText("Playback target");
  choose(target, "cast");
  expect(panel.getByText(/select the device again in the provider app/i)).toBeTruthy();
  expect(panel.queryByRole("button", {name: /Open .* on TV/})).toBeNull();
  choose(target, "offline");
  expect(panel.getByText(/cannot receive an app launch/)).toBeTruthy();
  choose(target, "tv");
  expect(calls.some(c => c.path === "streaming/launch")).toBe(false);
  fireEvent.click(panel.getByRole("button", {name: "Open app on TV"}));
  await panel.findByText(/App launch requested/);
  const launch = calls.find(c => c.path === "streaming/launch")!.init;
  expect(JSON.parse(String(launch.body))).toEqual({kind: "movie", id: 42, region: "US", provider_id: 337,
    receiver_id: receiver.entity_id, registry_id: receiver.registry_id, launch_kind: "app"});
  expect(new Headers(launch.headers).get("X-Family-Cinema-Streaming")).toBe("1");
  choose(select, "8");
  expect(panel.queryByText(/App launch requested/)).toBeNull();
});

it("validates the Netflix link before saving, removes tracking and labels the household link at launch", async () => {
  let url: string | null = null;
  const {calls, select, panel} = await openStreaming(true, (path, init) => {
    if (path.startsWith("streaming/options?")) return {region: "US", choices: [{...netflix, title_url: url, title_version: url ? "a".repeat(64) : null, launch_kind: url ? "title" : "app"}], can_manage: true};
    if (path === "streaming/netflix-link") { url = JSON.parse(String(init.body)).url; return new Response(null, {status: 204}); }
    if (path === "streaming/launch") return new Response(null, {status: 502});
  });
  choose(select, "8");
  fireEvent.click(panel.getByText("Netflix title link", {selector: "summary"}));
  const input = await panel.findByLabelText("Netflix title URL");
  choose(input, "https://example.invalid/title/12");
  fireEvent.click(panel.getByRole("button", {name: "Save Netflix title link"}));
  await panel.findByText("Enter a public Netflix title URL.");
  expect(calls.some(c => c.path === "streaming/netflix-link")).toBe(false);
  choose(input, "https://www.netflix.com/is/title/12?trkid=fixture");
  fireEvent.click(panel.getByRole("button", {name: "Save Netflix title link"}));
  expect((await panel.findByRole("link", {name: "Open household-supplied Netflix title link"})).getAttribute("href")).toBe("https://www.netflix.com/title/12");
  expect(JSON.parse(String(calls.find(c => c.path === "streaming/netflix-link")!.init.body)).url).toBe("https://www.netflix.com/title/12");
  choose(await panel.findByLabelText("Playback target"), "tv");
  expect(panel.getByText(/cannot verify its title match/)).toBeTruthy();
  fireEvent.click(panel.getByRole("button", {name: "Open title on TV"}));
  await panel.findByText(/Check the TV before trying again/);
  expect(calls.filter(c => c.path === "streaming/launch")).toHaveLength(1);
  expect(JSON.parse(String(calls.find(c => c.path === "streaming/launch")!.init.body)).title_version).toBe("a".repeat(64));
});

it("lets a viewer inspect the offer without requesting administrative controls or device discovery", async () => {
  const {calls, select, panel} = await openStreaming(false);
  choose(select, "8");
  await panel.findByText(/An administrator can choose a playback target/);
  expect(panel.queryByLabelText("Netflix title URL")).toBeNull();
  expect(calls.some(c => c.path === "streaming/receivers")).toBe(false);
});

it("avoids showing a service selector for an expired regional result", async () => {
  const calls = mount("/title/movie/42", path => path === "availability/refresh" ? [{
    provider: "tmdb", region: "US", status: "stale", scope: "title", scope_status: "available",
    observed_status: "available", offers: [{name: "Netflix", type: "flatrate"}],
  }] : undefined);
  fireEvent.click(await screen.findByRole("button", {name: "Watch on TV"}));
  await screen.findByText("No current streaming listing in US for this selection.");
  expect(screen.queryByLabelText("Streaming service")).toBeNull();
  expect(calls.some(c => c.path.startsWith("streaming/options"))).toBe(false);
});

it("preserves the exact episode selection but labels a season-only listing", async () => {
  const series = {kind: "tv", tmdb_id: 9};
  const calls = mount("/title/tv/9", path => {
    if (path === "titles/tv/9") return {...movie, ref: series, seasons: [{season: 0, name: "Specials"}]};
    if (path.endsWith("seasons/0")) return [{ref: {series, season: 0, episode: 2}, title: "B"}];
    if (path === "availability/refresh") return [{provider: "tmdb", region: "US", status: "unknown", scope_status: "available",
      scope: "season", checked_at: new Date().toISOString(), expires_at: new Date(Date.now() + 3600000).toISOString(), offers: []}];
    if (path.startsWith("streaming/options?")) return {region: "US", can_manage: true, choices: [{...netflix, scope: "season", accepts_title_link: false}]};
    if (path === "streaming/receivers") return [];
  });
  choose(await screen.findByLabelText("Season"), "0");
  choose(await screen.findByLabelText("Episode"), "2");
  fireEvent.click(screen.getByRole("button", {name: "Watch on TV"}));
  await screen.findByRole("option", {name: /^Netflix/});
  choose(screen.getByLabelText("Streaming service"), "8");
  await screen.findByText(/season listing does not confirm availability of the selected episode/i);
  expect(screen.queryByLabelText("Netflix title URL")).toBeNull();
  expect(calls.some(c => c.path === "streaming/options?kind=tv&id=9&season=0&episode=2&region=US")).toBe(true);
});

it("opens a current listing without a provider refresh and shows both selectors before making a choice", async () => {
  const record = {provider: "tmdb", region: "US", status: "available", scope: "title", scope_status: "available",
    checked_at: new Date().toISOString(), expires_at: new Date(Date.now() + 3600000).toISOString(), offers: []};
  const calls = mount("/title/movie/42", path => {
    if (path.startsWith("availability?")) return [record];
    if (path.startsWith("streaming/options?")) return {region: "US", choices: [rental, netflix], can_manage: true};
    if (path === "streaming/receivers") return [receiver];
  });
  const entry = await screen.findByRole("button", {name: "Watch on TV"});
  await waitFor(() => expect((entry as HTMLButtonElement).disabled).toBe(false));
  expect(entry.getAttribute("aria-expanded")).toBe("false");
  expect(calls.some(c => c.path.startsWith("streaming/"))).toBe(false);
  fireEvent.click(entry);
  const panel = within(await screen.findByRole("region", {name: "Watch on TV"}));
  expect(await panel.findByLabelText("Streaming service")).toBeTruthy();
  choose(await panel.findByLabelText("Playback target"), "tv");
  expect(panel.queryByRole("button", {name: /open .* on TV/i})).toBeNull();
  choose(panel.getByLabelText("Streaming service"), "337");
  expect(panel.getByRole("button", {name: "Open app on TV"})).toBeTruthy();
  expect(calls.some(c => c.path === "availability/refresh" || c.path === "streaming/launch")).toBe(false);
  fireEvent.click(entry);
  expect(screen.queryByRole("region", {name: "Watch on TV"})).toBeNull();
});

it("keeps acquisition and general availability behind their own disclosure", async () => {
  const calls = mount("/title/movie/42");
  await screen.findByRole("button", {name: "Watch on TV"});
  const details = screen.getByText("Viewing options & download sources").closest("details")!;
  expect(details.open).toBe(false);
  expect(within(details).getByText("Check availability", {selector: "button"})).toBeTruthy();
  expect(calls.some(c => c.init.method === "POST")).toBe(false);
});

it("offers to resume a Plex movie from its saved Plex position", async () => {
  const url = "https://app.plex.tv/desktop/#!/server/shared/details?key=%2Flibrary%2Fmetadata%2F502";
  const calls = mount("/title/movie/42", path => {
    if (path.startsWith("availability?")) return [{provider: "tmdb", status: "not_configured"}];
    if (path === "plex/title/movie/42") return {status: "found", matches: [{server: "Shared Plex", url}]};
    if (path === "plex/cast-access") return {can_cast: true};
    if (path.startsWith("progress?")) return {status: "partial", position: 4000, duration: 6000, source: "plex"};
    if (path === "receivers") return [cast];
    if (path === "plex/cast") return {status: "requested", session_id: "a".repeat(32)};
  });
  fireEvent.click(await screen.findByRole("button", {name: "Watch on TV"}));
  await screen.findByRole("option", {name: "Plex"});
  choose(screen.getByLabelText("Streaming service"), "plex");
  choose(await screen.findByLabelText("Playback target"), "cast");
  expect((await screen.findByLabelText("Resume from 1:06:40") as HTMLInputElement).checked).toBe(true);
  fireEvent.click(screen.getByRole("button", {name: "Cast movie"}));
  await screen.findByRole("heading", {name: "Now Playing"});
  expect(JSON.parse(String(calls.find(call => call.path === "plex/cast")?.init.body))).toMatchObject({resume: true});
});

it("does not preselect the household TV while it is offline", async () => {
  const url = "https://app.plex.tv/desktop/#!/server/shared/details?key=%2Flibrary%2Fmetadata%2F502";
  mount("/title/movie/42", path => {
    if (path === "settings")
      return {...settings, preferred_receiver: {entity_id: cast.entity_id, registry_id: cast.registry_id}};
    if (path.startsWith("availability?")) return [{provider: "tmdb", status: "not_configured"}];
    if (path === "plex/title/movie/42") return {status: "found", matches: [{server: "Shared Plex", url}]};
    if (path === "plex/cast-access") return {can_cast: true};
    if (path === "receivers") return [{...cast, state: "unavailable", supported_features: 0}];
  });
  fireEvent.click(await screen.findByRole("button", {name: "Watch on TV"}));
  await screen.findByRole("option", {name: "Plex"});
  choose(screen.getByLabelText("Streaming service"), "plex");
  expect(await screen.findByText("Cast receiver is offline. Turn it on or choose another device.")).toBeTruthy();
  expect((screen.getByLabelText("Playback target") as HTMLSelectElement).value).toBe("");
  expect((screen.getByRole("button", {name: "Cast movie"}) as HTMLButtonElement).disabled).toBe(true);
});

it("offers the household's own copy first and casts it from Watch on TV", async () => {
  const calls = mount("/title/movie/42", path => {
    if (path.startsWith("availability?")) return [{provider: "tmdb", status: "not_configured"}];
    if (path === "playback/start") return {id: "b".repeat(32), ref: movie.ref, receiver_id: "media_player.lounge",
      status: "starting", active: true, position: null, duration: null, item_id: "a".repeat(32)};
  });
  fireEvent.click(await screen.findByRole("button", {name: "Watch on TV"}));
  const copy = within(await screen.findByRole("region", {name: "In your library"}));
  choose(await copy.findByLabelText("Cast receiver"), "lounge-registry");
  const button = copy.getByRole("button", {name: "Cast from library"}) as HTMLButtonElement;
  await waitFor(() => expect(button.disabled).toBe(false));
  fireEvent.click(button);
  await waitFor(() => expect(calls.some(call => call.path === "playback/start")).toBe(true));
  expect(JSON.parse(String(calls.find(call => call.path === "playback/start")?.init.body))).toMatchObject({
    item_id: "a".repeat(32), registry_id: "lounge-registry", resume: false,
  });
  expect(JSON.parse(localStorage.getItem("family-cinema:last-tv:fixture:true:") ?? "null"))
    .toEqual({entity_id: "media_player.lounge", registry_id: "lounge-registry"});
});

it("starts from the TV this profile last cast to on this browser", async () => {
  localStorage.setItem("family-cinema:last-tv:fixture:true:",
    JSON.stringify({entity_id: "media_player.lounge", registry_id: "lounge-registry"}));
  mount("/title/movie/42", path => path.startsWith("availability?") ? [{provider: "tmdb", status: "not_configured"}] : undefined);
  fireEvent.click(await screen.findByRole("button", {name: "Watch on TV"}));
  const copy = within(await screen.findByRole("region", {name: "In your library"}));
  await waitFor(() => expect((copy.getByLabelText("Cast receiver") as HTMLSelectElement).value).toBe("lounge-registry"));
});

it("never starts from a busy TV and falls back to the free household TV", async () => {
  localStorage.setItem("family-cinema:last-tv:fixture:true:",
    JSON.stringify({entity_id: "media_player.den", registry_id: "den"}));
  const url = "https://app.plex.tv/desktop/#!/server/shared/details?key=%2Flibrary%2Fmetadata%2F502";
  const busy = {...cast, entity_id: "media_player.den", registry_id: "den", name: "Den TV", state: "playing", supported_features: 4096};
  mount("/title/movie/42", path => {
    if (path === "settings")
      return {...settings, preferred_receiver: {entity_id: cast.entity_id, registry_id: cast.registry_id}};
    if (path === "library") return [];
    if (path.startsWith("availability?")) return [{provider: "tmdb", status: "not_configured"}];
    if (path === "plex/title/movie/42") return {status: "found", matches: [{server: "Shared Plex", url}]};
    if (path === "plex/cast-access") return {can_cast: true};
    if (path === "receivers") return [busy, {...cast, state: "idle", supported_features: 0}];
  });
  fireEvent.click(await screen.findByRole("button", {name: "Watch on TV"}));
  await screen.findByRole("option", {name: "Plex"});
  choose(screen.getByLabelText("Streaming service"), "plex");
  const target = await screen.findByLabelText("Playback target") as HTMLSelectElement;
  await waitFor(() => expect(target.value).toBe("cast"));
  choose(target, "den");
  expect(await screen.findByText("Den TV is playing now. Casting stops what's on that TV now.")).toBeTruthy();
});

it("opens a title linked from Watch history with its episode selected", async () => {
  const series = {kind: "tv", tmdb_id: 9};
  mount("/title/tv/9?season=2&episode=3", path => {
    if (path === "titles/tv/9") return {...movie, ref: series,
      seasons: [{season: 1, name: "Season 1"}, {season: 2, name: "Season 2"}]};
    if (path === "titles/tv/9/seasons/2") return [
      {ref: {series, season: 2, episode: 3}, title: "Episode three"},
    ];
  });
  expect(await screen.findByRole("heading", {name: "Episode three"})).toBeTruthy();
  expect((screen.getByLabelText("Season") as HTMLSelectElement).value).toBe("2");
});

it("selects the only season of a series but leaves a choice of several to the viewer", async () => {
  const series = {kind: "tv", tmdb_id: 9};
  mount("/title/tv/9", path => path === "titles/tv/9" ? {...movie, ref: series, seasons: [{season: 1, name: "Season 1"}]} : undefined);
  await waitFor(() => expect((screen.getByLabelText("Season") as HTMLSelectElement).value).toBe("1"));
  cleanup();
  mount("/title/tv/9", path => path === "titles/tv/9"
    ? {...movie, ref: series, seasons: [{season: 1, name: "Season 1"}, {season: 2, name: "Season 2"}]} : undefined);
  expect(((await screen.findByLabelText("Season")) as HTMLSelectElement).value).toBe("");
});

it("lists Jellyfin and links each copy", async () => {
  const id = (char: string) => char.repeat(32);
  const copy = (char: string, library: string) => ({
    item_id: id(char), library,
    url: "https://media.example.test/jf/web/#/details?id=" + id(char) + "&serverId=" + id("9"),
  });
  const matches = [copy("a", "Movies"), copy("b", "Family")];
  const {panel, select} = await openStreaming(true, path => {
    if (path === "jellyfin/title/movie/42") return {status: "found", matches};
    if (path === "jellyfin/cast-access") return {can_cast: true};
  });
  await panel.findByRole("option", {name: "Jellyfin"});
  choose(select, "jellyfin");
  expect(panel.getByText("Plays from your Jellyfin server on a Cast device on your network.")).toBeTruthy();
  const links = panel.getAllByRole("link", {name: /^Open in Jellyfin/});
  expect(links.map(link => link.textContent)).toEqual(["Open in Jellyfin · Movies", "Open in Jellyfin · Family"]);
  expect(links.map(link => link.getAttribute("href"))).toEqual(matches.map(match => match.url));
  expect(links.every(link => link.getAttribute("target") === "_blank"
    && link.getAttribute("rel") === "noopener noreferrer")).toBe(true);
});

it("says when Jellyfin couldn't finish checking its libraries", async () => {
  await openStreaming(true, path => path === "jellyfin/title/movie/42" ? {status: "unavailable", matches: []} : undefined);
  expect(await screen.findByText("Jellyfin couldn’t finish checking its libraries.")).toBeTruthy();
});
