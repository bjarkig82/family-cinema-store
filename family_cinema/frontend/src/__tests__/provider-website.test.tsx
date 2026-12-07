// @vitest-environment jsdom
import { act, fireEvent, render, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { removeProviderHomepage, saveProviderHomepage } from "../api/providerNavigation";
import ProviderWebsite from "../components/ProviderWebsite";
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
