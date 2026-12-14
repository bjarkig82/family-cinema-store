// @vitest-environment jsdom
import { act, fireEvent, render, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { removeProviderHomepage, saveProviderHomepage } from "../api/providerNavigation";
import ProviderWebsite, { FlixtorTitleLinks } from "../components/ProviderWebsite";
import { mount, screen } from "./fixture";

const home = "https://provider.example/";
const movie = { kind: "movie", tmdb_id: 42 } as const;

function panel() {
  return within(screen.getByRole("region", { name: "Provider website" }));
}

function submit(label: string, value: string, button: string) {
  fireEvent.change(panel().getByRole("textbox", { name: label }), { target: { value } });
  fireEvent.click(panel().getByRole("button", { name: button }));
}

it("saves, revises and removes a homepage from Settings without a server write or automatic navigation", async () => {
  const calls = mount("/settings", path => path === "settings" ? new Response(null, { status: 503 }) : undefined);
  await screen.findByRole("region", { name: "Provider website" });
  expect(panel().queryByRole("link", { name: "Open homepage" })).toBeNull();
  submit("Provider homepage URL", home, "Save homepage");
  const link = panel().getByRole("link", { name: "Open homepage" });
  expect(link.getAttribute("href")).toBe(home);
  expect(link.getAttribute("target")).toBe("_blank");
  expect(link.getAttribute("rel")?.split(" ")).toEqual(expect.arrayContaining(["noopener", "noreferrer"]));
  expect(panel().getByText("provider.example")).toBeTruthy();
  submit("Provider homepage URL", home + "?private=do-not-echo", "Save homepage");
  expect(panel().getByRole("alert").textContent).not.toContain("do-not-echo");
  expect(link.getAttribute("href")).toBe(home);
  fireEvent.click(panel().getByRole("button", { name: "Remove homepage" }));
  expect(panel().queryByRole("link", { name: "Open homepage" })).toBeNull();
  expect(window.location.hash).toBe("#/settings");
  expect(calls.some(({ init }) => init.method && init.method !== "GET")).toBe(false);
});

it("changes the saved title link without leaking a draft to another title or provider", () => {
  saveProviderHomepage(home);
  const view = render(<MemoryRouter><ProviderWebsite title={movie} /></MemoryRouter>);
  submit("Title page URL", home + "movies/family", "Save title page");
  expect(panel().getByRole("link", { name: "Open title page" }).getAttribute("href")).toBe(home + "movies/family");
  fireEvent.change(panel().getByLabelText("Title page URL"), { target: { value: home + "draft" } });
  view.rerender(<MemoryRouter><ProviderWebsite title={{ ...movie, kind: "tv" }} /></MemoryRouter>);
  expect((panel().getByLabelText("Title page URL") as HTMLInputElement).value).toBe("");
  expect(panel().queryByRole("link", { name: "Open title page" })).toBeNull();
  view.rerender(<MemoryRouter><ProviderWebsite title={movie} /></MemoryRouter>);
  expect((panel().getByLabelText("Title page URL") as HTMLInputElement).value).toBe(home + "movies/family");
  fireEvent.click(panel().getByRole("button", { name: "Remove title page" }));
  expect(panel().queryByRole("link", { name: "Open title page" })).toBeNull();
  submit("Title page URL", home + "movies/family", "Save title page");
  act(() => {
    saveProviderHomepage("https://second.example/");
    window.dispatchEvent(new StorageEvent("storage"));
  });
  expect(panel().getByRole("link", { name: "Open homepage" }).getAttribute("href")).toBe("https://second.example/");
  expect(panel().queryByRole("link", { name: "Open title page" })).toBeNull();
  expect((panel().getByLabelText("Title page URL") as HTMLInputElement).value).toBe("");
  act(() => {
    removeProviderHomepage();
    window.dispatchEvent(new StorageEvent("storage"));
  });
  expect(panel().getByRole("link", { name: /in Settings/ })).toBeTruthy();
  expect(panel().queryByRole("textbox")).toBeNull();
});

it("offers recovery from a blocked storage read and reports a failed save without showing an unsaved link", () => {
  const read = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("private detail"); });
  try {
    render(<MemoryRouter><ProviderWebsite /></MemoryRouter>);
    expect(panel().getByRole("alert").textContent).toContain("Browser storage is unavailable");
    expect(panel().queryByRole("textbox")).toBeNull();
  } finally {
    read.mockRestore();
  }
  fireEvent.click(panel().getByRole("button", { name: "Try again" }));
  const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("private detail"); });
  try {
    submit("Provider homepage URL", home, "Save homepage");
    expect(panel().getByRole("alert").textContent).not.toContain("private detail");
    expect(panel().queryByRole("link", { name: "Open homepage" })).toBeNull();
  } finally {
    write.mockRestore();
  }
});

it("offers Flixtor search on the title page, then opens only the exact page the user saved", async () => {
  const calls = mount("/title/movie/42");
  const card = within(await screen.findByRole("region", { name: "Flixtor" }));
  const search = card.getByRole("link", { name: "Search on Flixtor" });
  expect(search.getAttribute("href")).toBe("https://flixtor.vip/search/Test%20movie");
  expect(search.getAttribute("target")).toBe("_blank");
  expect(search.getAttribute("referrerpolicy")).toBe("no-referrer");
  expect(card.queryByRole("link", { name: "Open in Flixtor" })).toBeNull();

  const input = card.getByRole("textbox", { name: "Title page URL" });
  const save = card.getByRole("button", { name: "Save title page" });
  for (const invalid of [
    "https://flixtor.vip.example/watch/movie/123/test-movie",
    "https://flixtor.vip/search/Test%20movie",
    "https://flixtor.vip/watch/movie/123/test-movie?token=example",
    "https://flixtor.vip/watch/movie/123/test-movie.mp4",
  ]) {
    fireEvent.change(input, { target: { value: invalid } });
    fireEvent.click(save);
    expect(card.getByRole("alert")).toBeTruthy();
    expect(card.queryByRole("link", { name: "Open in Flixtor" })).toBeNull();
  }

  const exact = "https://flixtor.vip/watch/movie/123/test-movie";
  fireEvent.change(input, { target: { value: exact } });
  fireEvent.click(save);
  const open = card.getByRole("link", { name: "Open in Flixtor" });
  expect(open.getAttribute("href")).toBe(exact);
  expect(open.getAttribute("rel")).toBe("noopener noreferrer");
  expect(card.queryByRole("link", { name: "Search on Flixtor" })).toBeNull();
  expect(calls.every(({ init }) => !init.method || init.method === "GET")).toBe(true);

  fireEvent.click(card.getByRole("button", { name: "Remove title page" }));
  expect(card.getByRole("link", { name: "Search on Flixtor" })).toBeTruthy();
});

it("fills in the exact Flixtor page found with the saved account and saves it as a shortcut", async () => {
  const exact = "https://flixtor.vip/watch/movie/123/test-movie";
  mount("/title/movie/42", path => path === "flixtor/title/movie/42"
    ? { status: "found", url: exact }
    : undefined);
  const card = within(await screen.findByRole("region", { name: "Flixtor" }));
  const open = await card.findByRole("link", { name: "Open in Flixtor" });
  expect(open.getAttribute("href")).toBe(exact);
  expect((card.getByRole("textbox", { name: "Title page URL" }) as HTMLInputElement).value)
    .toBe(exact);
  expect(card.queryByRole("link", { name: "Search on Flixtor" })).toBeNull();
  fireEvent.click(card.getByRole("button", { name: "Save title page" }));
  expect(card.getByRole("link", { name: "Open in Flixtor" }).getAttribute("href")).toBe(exact);
  expect(localStorage.getItem("family-cinema.navigation.v1.flixtor.movie/42")).toBe(exact);
});

it("keeps Flixtor search available when automatic lookup is unavailable", async () => {
  mount("/title/movie/42", path => path === "flixtor/title/movie/42"
    ? { status: "unavailable", url: null }
    : undefined);
  const card = within(await screen.findByRole("region", { name: "Flixtor" }));
  expect(await card.findByText(/Automatic Flixtor lookup is unavailable/)).toBeTruthy();
  expect(card.getByRole("link", { name: "Search on Flixtor" }).getAttribute("href"))
    .toBe("https://flixtor.vip/search/Test%20movie");
  expect(card.queryByRole("link", { name: "Open in Flixtor" })).toBeNull();
});

it("does not suggest that a saved movie page is the same title as a similarly named series", () => {
  vi.stubGlobal("fetch", vi.fn(async () =>
    new Response(JSON.stringify({ status: "not_configured", url: null }))));
  const view = render(<FlixtorTitleLinks title={movie} name="A & B / 2?" />);
  expect(screen.getByRole("link", { name: "Search on Flixtor" }).getAttribute("href"))
    .toBe("https://flixtor.vip/search/A%20%26%20B%20%2F%202%3F");
  fireEvent.change(screen.getByRole("textbox", { name: "Title page URL" }), {
    target: { value: "https://flixtor.vip/watch/movie/123/same-name" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Save title page" }));
  view.rerender(<FlixtorTitleLinks title={{ ...movie, kind: "tv" }} name="Same name" />);
  expect(screen.queryByRole("link", { name: "Open in Flixtor" })).toBeNull();
  expect((screen.getByRole("textbox", { name: "Title page URL" }) as HTMLInputElement).value).toBe("");
});
