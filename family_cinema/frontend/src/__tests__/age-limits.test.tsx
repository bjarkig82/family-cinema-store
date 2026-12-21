// @vitest-environment jsdom
import { fireEvent, waitFor, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { mount, screen } from "./fixture";

const id = "b".repeat(32);
const path = "settings/age-limits";

const a = "a".repeat(32);
const c = "c".repeat(32);
const roster = [
  { id: a, name: "Anna", age_limit: 12 },
  { id, name: "Siggi", age_limit: null },
  { id: c, name: "Parent", age_limit: null },
];

function row(panel: ReturnType<typeof within>, label: string) {
  const tr = panel.getByLabelText(`Maximum age for ${label}`).closest("tr");
  if (!tr) throw new Error(`No row for ${label}`);
  return within(tr);
}

it("lists every account with its limit and saves each row on its own", async () => {
  const limits: Record<string, number | null> = { [a]: 12, [id]: null, [c]: null };
  const calls = mount("/settings", (url, init) => {
    if (url === path) return { roster_available: true, accounts: roster.map((item) => ({ ...item, age_limit: limits[item.id] })) };
    if (url.startsWith(`${path}/`) && init.method === "PUT") {
      limits[url.slice(path.length + 1)] = JSON.parse(String(init.body)).age_limit;
      return {};
    }
  });
  const panel = within(await screen.findByRole("region", { name: "Age limits" }));
  expect((await panel.findByLabelText("Maximum age for Anna · aaaaaa") as HTMLSelectElement).value).toBe("12");
  fireEvent.change(panel.getByLabelText("Maximum age for Siggi · bbbbbb"), { target: { value: "7" } });
  fireEvent.click(panel.getByRole("button", { name: "Save age limit for Siggi · bbbbbb" }));
  await row(panel, "Siggi · bbbbbb").findByText("Age limit saved.");
  await waitFor(() => expect(calls.filter(({ path: url }) => url === path)).toHaveLength(2));
  fireEvent.change(panel.getByLabelText("Maximum age for Anna · aaaaaa"), { target: { value: "" } });
  fireEvent.click(panel.getByRole("button", { name: "Save age limit for Anna · aaaaaa" }));
  await row(panel, "Anna · aaaaaa").findByText("Age limit cleared.");
  expect(calls.filter(({ path: url }) => url === `${path}/${id}`).map(({ init }) => JSON.parse(String(init.body))))
    .toEqual([{ age_limit: 7 }]);
  expect(calls.filter(({ path: url }) => url === `${path}/${a}`).map(({ init }) => JSON.parse(String(init.body))))
    .toEqual([{ age_limit: null }]);
});

it("lists limited accounts first", async () => {
  mount("/settings", url => url === path ? {
    roster_available: true,
    accounts: [
      { id: a, name: "Anna", age_limit: 12 },
      { id: c, name: "Parent", age_limit: null },
      { id, name: "Siggi", age_limit: 5 },
    ],
  } : undefined);
  const panel = within(await screen.findByRole("region", { name: "Age limits" }));
  await panel.findByLabelText("Maximum age for Anna · aaaaaa");
  const names = panel.getAllByRole("rowheader").map((cell) => cell.textContent);
  expect(names).toEqual(["Anna · aaaaaa", "Siggi · bbbbbb", "Parent · cccccc"]);
});

it("keeps another row's unsaved choice after a save", async () => {
  let siggi: number | null = null;
  mount("/settings", (url, init) => {
    if (url === path) return { roster_available: true, accounts: [
      { id: a, name: "Anna", age_limit: 12 },
      { id: c, name: "Parent", age_limit: null },
      { id, name: "Siggi", age_limit: siggi },
    ] };
    if (url === `${path}/${id}` && init.method === "PUT") {
      siggi = JSON.parse(String(init.body)).age_limit;
      return {};
    }
  });
  const panel = within(await screen.findByRole("region", { name: "Age limits" }));
  fireEvent.change(await panel.findByLabelText("Maximum age for Parent · cccccc"), { target: { value: "10" } });
  fireEvent.change(panel.getByLabelText("Maximum age for Siggi · bbbbbb"), { target: { value: "7" } });
  fireEvent.click(panel.getByRole("button", { name: "Save age limit for Siggi · bbbbbb" }));
  await row(panel, "Siggi · bbbbbb").findByText("Age limit saved.");
  await waitFor(() => expect(panel.getAllByRole("rowheader")[1].textContent).toBe("Siggi · bbbbbb"));
  expect((panel.getByLabelText("Maximum age for Parent · cccccc") as HTMLSelectElement).value).toBe("10");
});

it("shows a save error on that row only", async () => {
  mount("/settings", (url, init) => {
    if (url === path) return { roster_available: true, accounts: roster };
    if (url === `${path}/${id}` && init.method === "PUT") return Response.json({ detail: "Could not save the limit." }, { status: 503 });
  });
  const panel = within(await screen.findByRole("region", { name: "Age limits" }));
  fireEvent.change(await panel.findByLabelText("Maximum age for Siggi · bbbbbb"), { target: { value: "7" } });
  fireEvent.change(panel.getByLabelText("Maximum age for Anna · aaaaaa"), { target: { value: "9" } });
  fireEvent.click(panel.getByRole("button", { name: "Save age limit for Siggi · bbbbbb" }));
  await row(panel, "Siggi · bbbbbb").findByText(/Could not save the limit/);
  expect(row(panel, "Anna · aaaaaa").queryByText(/Could not save the limit/)).toBeNull();
  expect((panel.getByRole("button", { name: "Save age limit for Anna · aaaaaa" }) as HTMLButtonElement).disabled).toBe(false);
});

it("adds a limit by user ID when the roster is unavailable", async () => {
  const manual = "d".repeat(32);
  const calls = mount("/settings", (url, init) => {
    if (url === path) return { roster_available: false, accounts: [] };
    if (url === `${path}/${manual}` && init.method === "PUT") return {};
  });
  const panel = within(await screen.findByRole("region", { name: "Age limits" }));
  await panel.findByText(/account list is unavailable/);
  expect(panel.queryByLabelText(/^Maximum age for/)).toBeNull();
  fireEvent.change(panel.getByLabelText("Home Assistant user ID"), { target: { value: manual } });
  fireEvent.change(await panel.findByLabelText(`Maximum age for ${manual}`), { target: { value: "8" } });
  fireEvent.click(panel.getByRole("button", { name: `Save age limit for ${manual}` }));
  await panel.findByText("Age limit saved.");
  expect(calls.filter(({ path: url }) => url === `${path}/${manual}`).map(({ init }) => JSON.parse(String(init.body))))
    .toEqual([{ age_limit: 8 }]);
});

it("edits the existing row when a pasted ID is already listed", async () => {
  mount("/settings", url => url === path ? { roster_available: true, accounts: roster } : undefined);
  const panel = within(await screen.findByRole("region", { name: "Age limits" }));
  await panel.findByLabelText("Maximum age for Anna · aaaaaa");
  fireEvent.change(panel.getByLabelText("Home Assistant user ID"), { target: { value: a.toUpperCase() } });
  expect(panel.getAllByLabelText("Maximum age for Anna · aaaaaa")).toHaveLength(1);
  expect(panel.getAllByLabelText(/^Maximum age for/)).toHaveLength(3);
  panel.getByText("Already listed as Anna · aaaaaa.");
  fireEvent.change(panel.getByLabelText("Home Assistant user ID"), { target: { value: "e".repeat(32) } });
  expect(panel.queryByText(/Already listed as/)).toBeNull();
});

it("tells two accounts with the same name apart and saves only the one edited", async () => {
  const other = "e".repeat(32);
  const calls = mount("/settings", (url, init) => {
    if (url === path) return { roster_available: true, accounts: [
      { id: a, name: "Anna", age_limit: null },
      { id: other, name: "Anna", age_limit: null },
    ] };
    if (url === `${path}/${other}` && init.method === "PUT") return {};
  });
  const panel = within(await screen.findByRole("region", { name: "Age limits" }));
  await panel.findByLabelText("Maximum age for Anna · aaaaaa");
  panel.getByLabelText("Maximum age for Anna · eeeeee");
  fireEvent.change(panel.getByLabelText("Maximum age for Anna · eeeeee"), { target: { value: "6" } });
  fireEvent.click(panel.getByRole("button", { name: "Save age limit for Anna · eeeeee" }));
  await row(panel, "Anna · eeeeee").findByText("Age limit saved.");
  expect(calls.filter(({ init }) => init.method === "PUT").map(({ path: url }) => url)).toEqual([`${path}/${other}`]);
});

it("keeps a cleared account's row when the roster no longer lists it", async () => {
  let limit: number | null = 7;
  mount("/settings", (url, init) => {
    if (url === path) return { roster_available: false, accounts: limit === null ? [] : [{ id, name: id, age_limit: limit }] };
    if (url === `${path}/${id}` && init.method === "PUT") {
      limit = JSON.parse(String(init.body)).age_limit;
      return {};
    }
  });
  const panel = within(await screen.findByRole("region", { name: "Age limits" }));
  fireEvent.change(await panel.findByLabelText(`Maximum age for ${id}`), { target: { value: "" } });
  fireEvent.click(panel.getByRole("button", { name: `Save age limit for ${id}` }));
  await panel.findByText("Age limit cleared.");
  await waitFor(() => expect(limit).toBeNull());
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect((panel.getByLabelText(`Maximum age for ${id}`) as HTMLSelectElement).value).toBe("");
  panel.getByText("Age limit cleared.");
});

it("clears a save error when the choice changes", async () => {
  mount("/settings", (url, init) => {
    if (url === path) return { roster_available: true, accounts: roster };
    if (url === `${path}/${id}` && init.method === "PUT") return Response.json({ detail: "Could not save the limit." }, { status: 503 });
  });
  const panel = within(await screen.findByRole("region", { name: "Age limits" }));
  fireEvent.change(await panel.findByLabelText("Maximum age for Siggi · bbbbbb"), { target: { value: "7" } });
  fireEvent.click(panel.getByRole("button", { name: "Save age limit for Siggi · bbbbbb" }));
  await panel.findByText(/Could not save the limit/);
  fireEvent.change(panel.getByLabelText("Maximum age for Siggi · bbbbbb"), { target: { value: "8" } });
  expect(panel.queryByText(/Could not save the limit/)).toBeNull();
});

it("keeps the page and roster request away from non-admin accounts", async () => {
  const calls = mount("/settings", url => url === "profile" ? { id, is_admin: false } : undefined);
  await screen.findByRole("heading", { name: "Settings are managed by your household admin" });
  expect(screen.queryByRole("region", { name: "Age limits" })).toBeNull();
  expect(screen.queryByLabelText(/^Maximum age for/)).toBeNull();
  expect(calls.some(({ path: url }) => url === path)).toBe(false);
});
