// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { fireEvent, waitFor, within } from "@testing-library/react";
import { mount, screen } from "./fixture";
import { transferLimit } from "../api/stateTransfer";

const admin = { id: "mock", name: "Demo provider", status: "disconnected", can_manage: true };
const summary = { counts: { watchlist: 3, progress: 1, library: 2 }, reauthorization: [] };
const file = () => new File(['{"synthetic":true}'], "state.json", { type: "application/json" });
const json = (data: unknown) => new Response(JSON.stringify(data), { headers: { "Content-Type": "application/json" } });

async function controls() {
  return within(await screen.findByRole("region", { name: "App state transfer" }));
}

it("keeps transfer controls unavailable to a viewer", async () => {
  const calls = mount("/settings", path => path === "settings/providers"
    ? [{ id: "fixture", name: "Fixture provider", status: "disconnected", can_manage: false }] : undefined);
  await screen.findByText("A Home Assistant administrator can manage this connection.");
  expect(screen.queryByRole("region", { name: "App state transfer" })).toBeNull();
  expect(calls.some(c => c.path.startsWith("state-transfer/"))).toBe(false);
});

it("posts only the reviewed bytes after explicit confirmation, then refreshes Settings", async () => {
  const calls = mount("/settings", path => {
    if (path === "settings/providers") return [admin];
    if (path.startsWith("state-transfer/")) return json(summary);
  });
  const ui = await controls();
  const input = ui.getByLabelText("Transfer file");
  const selected = file();
  fireEvent.change(input, { target: { files: [selected] } });
  expect(ui.queryByRole("button", { name: "Confirm import" })).toBeNull();
  fireEvent.click(ui.getByRole("button", { name: "Preview import" }));
  await ui.findByText("Watchlist: 3");
  expect(ui.getByText("Progress: 1")).toBeTruthy();
  expect(ui.getByText("Library: 2")).toBeTruthy();
  expect(calls.some(c => c.path === "state-transfer/import")).toBe(false);
  fireEvent.change(input, { target: { files: [file()] } });
  expect(ui.queryByRole("button", { name: "Confirm import" })).toBeNull();
  fireEvent.click(ui.getByRole("button", { name: "Preview import" }));
  const confirm = await ui.findByRole("button", { name: "Confirm import" });
  const settingsReadsBeforeImport = calls.filter(c => c.path === "settings").length;
  fireEvent.click(confirm);
  await ui.findByText("State imported.");
  const transfers = calls.filter(c => c.path.startsWith("state-transfer/"));
  expect(transfers.map(c => c.path)).toEqual(["state-transfer/preview", "state-transfer/preview", "state-transfer/import"]);
  const bytes = transfers[2].init.body as Blob;
  expect(bytes).toBe(transfers[1].init.body);
  expect(await bytes.text()).toBe(await selected.text());
  for (const { init } of transfers) {
    expect(init).toMatchObject({method: "POST", credentials: "same-origin", redirect: "error", cache: "no-store"});
    expect(new Headers(init.headers).get("X-Family-Cinema-Transfer")).toBe("1");
    expect(new Headers(init.headers).get("Content-Type")).toBe("application/json");
  }
  await waitFor(() => expect(calls.filter(c => c.path === "settings").length).toBeGreaterThan(settingsReadsBeforeImport));
  expect(ui.queryByRole("button", { name: "Confirm import" })).toBeNull();
});

it("blocks until the destination has the source's providers and can preview the same file again", async () => {
  let needsAuthorization = true;
  mount("/settings", path => {
    if (path === "settings/providers") return [admin];
    if (path === "state-transfer/preview") return json({ ...summary, reauthorization: needsAuthorization ? ["tmdb", "mock_demo"] : [] });
  });
  const ui = await controls();
  fireEvent.change(ui.getByLabelText("Transfer file"), { target: { files: [file()] } });
  fireEvent.click(ui.getByRole("button", { name: "Preview import" }));
  await ui.findByText(/Configure TMDB, Demo provider on this destination/);
  expect(ui.queryByRole("button", { name: "Confirm import" })).toBeNull();
  needsAuthorization = false;
  fireEvent.click(ui.getByRole("button", { name: "Preview import" }));
  expect(await ui.findByRole("button", { name: "Confirm import" })).toBeTruthy();
});

it("rejects bad file selections and invalid summaries without exposing response content", async () => {
  let response = json({ ...summary, reauthorization: ["untrusted-private-detail"] });
  const calls = mount("/settings", path => path === "settings/providers" ? [admin] : path === "state-transfer/preview" ? response : undefined);
  const ui = await controls();
  const input = ui.getByLabelText("Transfer file");
  const preview = ui.getByRole("button", { name: "Preview import" }) as HTMLButtonElement;
  for (const invalid of [new File([], "empty.json"), new File(["x"], "video.mp4"), new File([new Uint8Array(transferLimit + 1)], "big.json")]) {
    fireEvent.change(input, { target: { files: [invalid] } });
    expect(preview.disabled).toBe(true);
  }
  expect(calls.some(c => c.path.startsWith("state-transfer/"))).toBe(false);
  fireEvent.change(input, { target: { files: [file()] } });
  fireEvent.click(preview);
  await ui.findByText("Family Cinema did not return a valid transfer summary.");
  expect(ui.queryByText(/untrusted-private-detail/)).toBeNull();
  expect(ui.queryByRole("button", { name: "Confirm import" })).toBeNull();
  response = new Response(JSON.stringify({ detail: "untrusted-private-detail" }), { status: 422 });
  fireEvent.click(preview);
  await ui.findByText("Family Cinema could not validate this transfer.");
  expect(ui.queryByText(/untrusted-private-detail/)).toBeNull();
});

it("downloads only an explicit JSON attachment from the guarded export endpoint", async () => {
  const objectUrl = vi.fn(() => "blob:export-test");
  const revoked = vi.fn();
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL = objectUrl;
    static revokeObjectURL = revoked;
  });
  let filename = "";
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    filename = this.download;
  });
  let attachment = false;
  try {
    const calls = mount("/settings", path => {
      if (path === "settings/providers") return [admin];
      if (path === "state-transfer/export") return new Response("{}", { headers: {
        "Content-Type": "application/json", "Content-Disposition": attachment ? "attachment" : "inline",
      } });
    });
    const ui = await controls();
    const button = ui.getByRole("button", { name: "Export state file" });
    fireEvent.click(button);
    await ui.findByText("Family Cinema did not return a valid transfer file.");
    expect(click).not.toHaveBeenCalled();
    attachment = true;
    fireEvent.click(button);
    await ui.findByText("Transfer file ready to download.");
    expect(click).toHaveBeenCalledOnce();
    expect(filename).toBe("family-cinema-state.json");
    const request = calls.find(c => c.path === "state-transfer/export")!.init;
    expect(request.method).toBe("POST");
    expect(request.body).toBeUndefined();
    expect(new Headers(request.headers).get("X-Family-Cinema-Transfer")).toBe("1");
    await waitFor(() => expect(revoked).toHaveBeenCalledWith("blob:export-test"), { timeout: 2500 });
  } finally { click.mockRestore(); }
});
