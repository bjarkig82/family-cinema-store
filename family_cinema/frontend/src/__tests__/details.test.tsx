// @vitest-environment jsdom
import { expect, it } from "vitest";
import { fireEvent, waitFor } from "@testing-library/react";
import { mount, screen, movie, openSourceDetails } from "./fixture";
it("requests an exact episode and reports stale availability", async () => {
  const series = { kind: "tv", tmdb_id: 9 };
  const episode = { series, season: 0, episode: 2 };
  const calls = mount("/title/tv/9", (p) =>
    p === "titles/tv/9"
      ? { ...movie, ref: series, seasons: [{ season: 0, name: "Specials" }] }
      : p.endsWith("seasons/0")
        ? [{ ref: episode, title: "Winter special" }]
        : p === "availability/refresh"
          ? [
              {
                provider: "tmdb",
                region: "US",
                status: "stale",
                observed_status: "available",
                last_error: "provider_error",
                qualities: null,
                offers: [],
              },
            ]
          : undefined,
  );
  fireEvent.change(await screen.findByLabelText("Season"), {
    target: { value: "0" },
  });
  fireEvent.change(await screen.findByLabelText("Episode"), {
    target: { value: "2" },
  });
  await openSourceDetails();
  fireEvent.click(screen.getByRole("button", { name: "Check availability" }));
  await waitFor(() =>
    expect(
      JSON.parse(
        String(calls.find((c) => c.path === "availability/refresh")?.init.body),
      ),
    ).toEqual({ kind: "tv", id: 9, season: 0, episode: 2 }),
  );
  expect(await screen.findByText("Out of date")).toBeTruthy();
  expect(screen.queryByText(/quality unknown/i)).toBeNull();
  expect(screen.getByText(/provider error/i)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Download and keep" })).toBeNull();
});
it("saves a title and sends the selected local item and receiver from Library", async () => {
  const calls = mount("/title/movie/42", (p) =>
    p === "playback/start"
      ? {
          id: "b".repeat(32),
          receiver_id: "media_player.lounge",
          status: "unknown",
          reason: "Receiver disconnected",
        }
      : undefined,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Add to Watchlist" }),
  );
  await waitFor(() =>
    expect(
      calls.some(
        (c) => c.path === "watchlist/movie/42" && c.init.method === "PUT",
      ),
    ).toBe(true),
  );
  expect(screen.queryByLabelText("Cast receiver")).toBeNull();
  fireEvent.click(screen.getByRole("link", {name: "Local library"}));
  await screen.findByRole("option", {name: /Lounge TV/});
  fireEvent.change(await screen.findByLabelText("Cast receiver"), {
    target: { value: "lounge-registry" },
  });
  fireEvent.click(await screen.findByRole("button", { name: "Cast" }));
  await waitFor(() =>
    expect(
      JSON.parse(
        String(calls.find((c) => c.path === "playback/start")?.init.body),
      ),
    ).toMatchObject({
      item_id: "a".repeat(32),
      receiver_id: "media_player.lounge",
      registry_id: "lounge-registry",
    }),
  );
  expect(await screen.findByText("Receiver disconnected")).toBeTruthy();
});

it("resumes from Library only after a known partial checkpoint and explicit receiver selection", async () => {
  const calls = mount("/library", (path) =>
    path === "playback/start" || path === "playback/" + "b".repeat(32)
      ? {
          id: "b".repeat(32),
          ref: movie.ref,
          active: true,
          receiver_id: "media_player.lounge",
          status: "starting",
          reason: "Awaiting verified playback before seek",
        }
      : undefined,
  );
  fireEvent.click(await screen.findByText("Watch status & protection"));
  const resume = (await screen.findByRole("button", {
    name: "Resume",
  })) as HTMLButtonElement;
  expect(resume.disabled).toBe(true);
  await screen.findByRole("option", {name: /Lounge TV/});
  fireEvent.change(screen.getByLabelText("Cast receiver"), {
    target: { value: "lounge-registry" },
  });
  await waitFor(() => expect(resume.disabled).toBe(false));
  fireEvent.click(resume);
  await screen.findByText("Awaiting verified playback before seek");
  expect(
    JSON.parse(
      String(calls.find((c) => c.path === "playback/start")?.init.body),
    ),
  ).toMatchObject({ resume: true, item_id: "a".repeat(32) });
  expect(calls.filter((c) => c.path === "playback/start")).toHaveLength(1);
});

it("expires the manually refreshed snapshot without a second provider refresh", async () => {
  const calls = mount("/title/movie/42", (p) =>
    p === "availability/refresh"
      ? [
          {
            provider: "tmdb",
            region: "US",
            status: "available",
            observed_status: "available",
            expires_at: new Date(Date.now() + 180).toISOString(),
            offers: [],
          },
        ]
      : undefined,
  );
  await openSourceDetails();
  fireEvent.click(await screen.findByRole("button", { name: "Check availability" }));
  await screen.findByText("Listed in US", { exact: true });
  await screen.findByText("Out of date", { exact: true });
  expect(calls.filter((c) => c.init.method === "POST")).toHaveLength(1);
});

it("labels last-known playback, blocks controls on polling loss and restores controls on recovery", async () => {
  const session = {
    id: "b".repeat(32),
    active: true,
    status: "playing",
    receiver_id: "media_player.lounge",
    position: 30,
    duration: 60,
  };
  let offline = false;
  const calls = mount("/library", (p) =>
    p === "playback"
      ? offline
        ? Response.json({ detail: "Playback offline" }, { status: 503 })
        : [session]
      : p === "receivers"
        ? [
            {
              entity_id: session.receiver_id,
          registry_id: "lounge-registry",
              name: "Lounge",
              state: "playing",
              supported_features: 20995,
            },
          ]
        : undefined,
  );
  const pause = (await screen.findByRole("button", {
    name: "Pause",
  })) as HTMLButtonElement;
  expect(pause.disabled).toBe(false);
  offline = true;
  await screen.findByText("Playback offline", {}, { timeout: 6500 });
  expect(screen.getByText(/current playback unknown/i)).toBeTruthy();
  expect(screen.getByText(/last known.*playing/i)).toBeTruthy();
  expect(pause.disabled).toBe(true);
  fireEvent.click(pause);
  expect(calls.some((c) => c.path.endsWith("/control"))).toBe(false);
  offline = false;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(pause.disabled).toBe(false));
}, 10000);

it("treats a failed individual session GET as unknown even when session-list polling works", async () => {
  const session = {
    id: "c".repeat(32),
    ref: movie.ref,
    receiver_id: "media_player.lounge",
    active: true,
    status: "playing",
  };
  let lost = true;
  let started = false;
  const calls = mount("/library", (p) => {
    if (p === "receivers")
      return [
        {
          entity_id: session.receiver_id,
          registry_id: "lounge-registry",
          name: "Lounge",
          state: "idle",
          supported_features: 515,
        },
      ];
    if (p === "playback/start") {
      started = true;
      return session;
    }
    if (p === "playback" && started) return [session];
    if (p === "playback/" + session.id)
      return lost
        ? Response.json({ detail: "Session offline" }, { status: 503 })
        : session;
  });
  const select = await screen.findByLabelText("Cast receiver");
  await screen.findByRole("option",{name:/Lounge.*Ready/});
  fireEvent.change(select, { target: { value: "lounge-registry" } });
  const cast = screen.getByRole("button", {
    name: "Cast",
  }) as HTMLButtonElement;
  await waitFor(() => expect(cast.disabled).toBe(false));
  fireEvent.click(cast);
  await screen.findByRole("heading", { name: "Now Playing" });
  await screen.findByText("Session offline");
  expect(screen.getByText(/Current playback unknown/)).toBeTruthy();
  const pause = screen.getByRole("button", {
    name: "Pause",
  }) as HTMLButtonElement;
  expect(pause.disabled).toBe(true);
  expect(screen.queryByRole("button", { name: "Cast" })).toBeNull();
  lost = false;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() => expect(pause.disabled).toBe(false));
  expect(calls.filter((c) => c.init.method === "POST")).toHaveLength(1);
});

it("shows Screenwise alongside a title-specific Common Sense Media search without a key", async () => {
  mount("/title/movie/42", (path) => path.endsWith("/screenwise") ? {
    age_low: 6, age_high: 11, wise_score: 85,
    source_url: "https://screenwiseapp.com/media/test-movie", fetched_at: "2026-12-02T00:00:00Z",
  } : undefined);
  expect((await screen.findByRole("link", { name: "Read Screenwise review" })).getAttribute("href"))
    .toBe("https://screenwiseapp.com/media/test-movie");
  expect(screen.getByText("Ages 6–11")).toBeTruthy();
  expect(screen.getByText("WISE score 85/100")).toBeTruthy();
  const search = screen.getByRole("link", { name: "Search Common Sense Media" });
  expect(decodeURIComponent(search.getAttribute("href") ?? ""))
    .toBe("https://www.commonsensemedia.org/search/Test movie movie");
  expect(screen.queryByText("Common Sense Says")).toBeNull();
});

it("shows the available Common Sense Media ages and verified review link", async () => {
  mount("/title/movie/42", (path) => path.endsWith("/ratings") ? [{
    source: "common_sense_media", kind: "age_guidance", status: "known", recommended_age: 8,
    parents_age: 9.4, parents_count: 3, descriptors: [],
    source_url: "https://www.commonsensemedia.org/movie-reviews/test-movie",
  }] : undefined);
  expect((await screen.findByRole("link", { name: "Read Common Sense Media review" })).getAttribute("href"))
    .toBe("https://www.commonsensemedia.org/movie-reviews/test-movie");
  expect(screen.getByText("Common Sense Says")).toBeTruthy();
  expect(screen.getByText("Parents Say")).toBeTruthy();
  expect(screen.getByText("Age 9.4 average · 3 reviews")).toBeTruthy();
  expect(screen.queryByText("Kids Say")).toBeNull();
});
