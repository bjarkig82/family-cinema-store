// @vitest-environment jsdom
import { expect, it } from "vitest";
import { fireEvent, waitFor } from "@testing-library/react";
import { mount, screen, item } from "./fixture";

it("keeps an imported read-only reference playable and outside delete and protection controls", async () => {
  mount("/library", path => path === "library" ? [{ ...item, protected: true, read_only: true }] : undefined);
  await screen.findByText("Read-only reference");
  fireEvent.click(screen.getByText("Watch status & protection"));
  expect(screen.queryByRole("button", { name: "Unprotect file" })).toBeNull();
  expect((screen.getByLabelText("Select all visible files") as HTMLInputElement).disabled).toBe(true);
  expect((screen.getByRole("button", { name: "Delete " + item.name }) as HTMLButtonElement).disabled).toBe(true);
  await screen.findByRole("option", { name: /Lounge TV/ });
  fireEvent.change(screen.getByLabelText("Cast receiver"), { target: { value: "lounge-registry" } });
  await waitFor(() => expect((screen.getByRole("button", { name: "Cast" }) as HTMLButtonElement).disabled).toBe(false));
});
it("shows space and confirms a frozen file snapshot before deletion", async () => {
  const calls = mount("/library", (p) =>
    p === "library/delete" ? { deleted: [item.id], blocked: {} } : undefined,
  );
  expect(await screen.findByText("Low storage")).toBeTruthy();
  fireEvent.click(await screen.findByLabelText("Select A movie.mp4"));
  fireEvent.click(screen.getByRole("button", { name: "Delete selected" }));
  expect(screen.getByRole("dialog")).toBeTruthy();
  expect(screen.getByText(/Total · 8,192 bytes/)).toBeTruthy();
  expect(calls.some((c) => c.path === "library/delete")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Confirm deletion" }));
  await waitFor(() =>
    expect(
      JSON.parse(
        String(calls.find((c) => c.path === "library/delete")?.init.body),
      ),
    ).toEqual({
      ids: [item.id],
      confirmed: true,
      items: [{ id: item.id, name: item.name, size: item.size }],
    }),
  );
});

it("protects a file and sends manual watched corrections for its exact household reference", async () => {
  let protectedFile = false;
  const calls = mount("/library", (p, init) => {
    if (p === "library") return [{ ...item, protected: protectedFile }];
    if (p === "library/" + item.id && init.method === "PATCH") {
      protectedFile = true;
      return { ...item, protected: true };
    }
    if (p === "progress" && init.method === "PUT")
      return { status: "watched", position: null, duration: null };
  });
  fireEvent.click(await screen.findByText("Watch status & protection"));
  await screen.findByText(/Partially watched/);
  fireEvent.click(await screen.findByRole("button", { name: "Mark watched" }));
  await waitFor(() =>
    expect(
      JSON.parse(String(calls.find((c) => c.path === "progress")?.init.body)),
    ).toEqual({ ref: item.ref, watched: true }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Protect file" }));
  await screen.findByText("Protected");
  expect(
    (screen.getByLabelText("Select A movie.mp4") as HTMLInputElement).disabled,
  ).toBe(true);
});

it.each(["/library", "/title/movie/42", "/downloads"])("disables unsupported containers in %s", async (route) => {
  const reason = "Cast supports MP4 and WebM containers";
  mount(route, p => {
    if (p === "library") return [{...item, name:"fixture.mkv", cast_candidate:false, cast_reason:reason}];
    if (p === "jobs") return [{id:item.id, status:"completed", ref:item.ref, source_id:"fixture",
      intent:"watch_and_save", received_bytes:5, expected_bytes:5, cast_candidate:false, cast_reason:reason}];
  });
  const select = await screen.findByLabelText("Cast receiver");
  await screen.findByRole("option", {name:/Lounge TV/});
  fireEvent.change(select, {target:{value:"lounge-registry"}});
  await screen.findByText(reason);
  const button = screen.getByRole("button", {name: route === "/downloads" ? "Cast complete file" : "Cast"});
  expect((button as HTMLButtonElement).disabled).toBe(true);
  if (route === "/library") fireEvent.click(screen.getByText("Watch status & protection"));
  if (route !== "/downloads") expect(((await screen.findByRole("button",{name:"Resume"})) as HTMLButtonElement).disabled).toBe(true);
});
