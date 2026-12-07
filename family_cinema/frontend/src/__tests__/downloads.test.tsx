// @vitest-environment jsdom
import { beforeEach, expect, it, vi } from "vitest";

beforeEach(() => {
  let value = 0xaa;
  vi.stubGlobal("crypto", {getRandomValues: (bytes: Uint8Array) => bytes.fill(value++)});
});
import { fireEvent, waitFor } from "@testing-library/react";
import { mount, screen, item } from "./fixture";
it("handles indeterminate transfers and retried interrupted jobs", async () => {
  const job = {
    id: item.id,
    ref: item.ref,
    source_id: "licensed",
    intent: "save_for_later",
    status: "running",
    received_bytes: 8192,
    expected_bytes: null,
  };
  let status = "running";
  const calls = mount("/downloads", (p) => {
    if (p === "jobs") return [{ ...job, status }];
    if (p.endsWith("/cancel")) status = "cancelled";
    if (p.endsWith("/retry")) status = "queued";
  });
  expect(await screen.findByText(/total unknown/i)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Cancel transfer" }));
  fireEvent.click(
    await screen.findByRole("button", { name: "Retry transfer" }),
  );
  await waitFor(() =>
    expect(calls.some((c) => c.path === "jobs/" + item.id + "/retry")).toBe(
      true,
    ),
  );
});

it("polls an uncertain import by its original ID across navigation, with no second binary POST", async () => {
  let state = "uncertain";
  const calls = mount("/downloads", (p) => {
    if (p.startsWith("library/import?"))
      return new Response(
        JSON.stringify({ id: item.id, status: "finalizing" }),
        { status: 202 },
      );
    if (p === "library/" + item.id + "?manual=true")
      return state === "error"
        ? new Response(JSON.stringify({ detail: "Storage offline" }), {
            status: 503,
          })
        : new Response(JSON.stringify({ id: item.id, status: state }), {
            status: state === "not_published" ? 200 : 202,
          });
  });
  fireEvent.change(await screen.findByLabelText("TMDB movie ID"), {
    target: { value: "42" },
  });
  fireEvent.change(screen.getByLabelText("Video file"), {
    target: { files: [new File(["owned"], "test.mp4", { type: "video/mp4" })] },
  });
  fireEvent.submit(
    screen.getByRole("button", { name: "Import file" }).closest("form")!,
  );
  await screen.findByText(/Publication uncertain/);
  expect(
    calls.find((c) => c.path.startsWith("library/import?"))?.init.body,
  ).toBeInstanceOf(File);
  expect(
    calls.find((c) => c.path.startsWith("library/import?"))?.init.headers,
  ).toBeInstanceOf(Headers);
  state = "error";
  const { cleanup } = await import("@testing-library/react");
  cleanup();
  mount("/downloads", (p) =>
    p === "library/" + item.id + "?manual=true"
      ? state === "error"
        ? new Response(JSON.stringify({ detail: "Storage offline" }), {
            status: 503,
          })
        : { id: item.id, status: state }
      : undefined,
  );
  fireEvent.click(screen.getByRole("link", { name: "Watchlist" }));
  await screen.findByRole("heading", { name: "Watchlist" });
  fireEvent.click(screen.getByRole("link", { name: "Downloads" }));
  await screen.findByText("Storage offline");
  expect(
    screen.getByLabelText("Video file").closest("fieldset")?.disabled,
  ).toBe(true);
  state = "not_published";
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await screen.findByText(/original file was not published/);
  fireEvent.click(screen.getByRole("button", {name:"Retry this import ID"}));
  expect(
    screen.getByLabelText("Video file").closest("fieldset")?.disabled,
  ).toBe(false);
  expect(
    calls.filter((c) => c.path.startsWith("library/import?")),
  ).toHaveLength(1);
});

it("keeps the current upload locked if Downloads is reopened before its response", async () => {
  let finish: (r: Response) => void = () => {};
  const pending = new Promise<Response>((resolve) => {
    finish = resolve;
  });
  const calls = mount("/downloads", (p) =>
    p.startsWith("library/import?") ? pending : undefined,
  );
  fireEvent.change(await screen.findByLabelText("TMDB movie ID"), {
    target: { value: "42" },
  });
  fireEvent.change(screen.getByLabelText("Video file"), {
    target: { files: [new File(["owned"], "test.mp4")] },
  });
  fireEvent.submit(
    screen.getByRole("button", { name: "Import file" }).closest("form")!,
  );
  await waitFor(() =>
    expect(calls.some((c) => c.path.startsWith("library/import?"))).toBe(true),
  );
  fireEvent.click(screen.getByRole("link", { name: "Watchlist" }));
  await screen.findByRole("heading", { name: "Watchlist" });
  fireEvent.click(screen.getByRole("link", { name: "Downloads" }));
  await screen.findByLabelText("Video file");
  expect(
    screen.getByLabelText("Video file").closest("fieldset")?.disabled,
  ).toBe(true);
  finish(new Response(JSON.stringify(item), { status: 201 }));
  await screen.findByText("Imported " + item.name + ".");
});

it("reads unresolved queue state on reopen without retrying, casting or enqueueing", async () => {
  const calls = mount("/downloads", (p) =>
    p === "jobs"
      ? [
          {
            id: item.id,
            ref: item.ref,
            source_id: "licensed",
            status: "uncertain",
            intent: "watch_and_save",
            received_bytes: 8192,
            expected_bytes: 8192,
            error: "Publication pending",
          },
        ]
      : undefined,
  );
  await screen.findByText("Publication pending");
  expect(screen.queryByRole("button", { name: "Retry transfer" })).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Cast complete file" }),
  ).toBeNull();
  expect(calls.some((c) => c.init.method === "POST")).toBe(false);
});

it("admits different bytes with identical file name and size and rejects the original even if renamed", async () => {
  const original = new File(["owned"], "original.mp4");
  const calls = mount("/downloads", (path, init) => {
    if (path.startsWith("library/import?"))
      return init.body === original
        ? new Response(JSON.stringify({ id: item.id, status: "uncertain" }), {
            status: 202,
          })
        : { ...item, id: new URLSearchParams(path.split("?")[1]).get("operation_id"), name: original.name };
    if (path === "library/" + item.id + "?manual=true")
      return new Response(
        JSON.stringify({ detail: "Library item not found" }),
        { status: 404 },
      );
  });
  async function choose(file: File) {
    fireEvent.change(await screen.findByLabelText("TMDB movie ID"), {
      target: { value: "42" },
    });
    fireEvent.change(screen.getByLabelText("Video file"), {
      target: { files: [file] },
    });
  }
  const submit = () =>
    fireEvent.submit(
      screen.getByRole("button", { name: "Import file" }).closest("form")!,
    );
  await choose(original);
  submit();
  await screen.findByText("Library item not found");
  fireEvent.click(
    await screen.findByRole("button", { name: "Import a different file" }),
  );
  await choose(original);
  submit();
  await screen.findByText(/This file already has a pending import/);
  expect(
    calls.filter((c) => c.path.startsWith("library/import?")),
  ).toHaveLength(1);
  await choose(new File(["owned"], "renamed.mp4"));
  submit();
  await screen.findByText(/This file already has a pending import/);
  await waitFor(() =>
    expect(
      calls.filter((c) => c.path.startsWith("library/import?")),
    ).toHaveLength(1),
  );
  const distinct = new File(["other"], original.name);
  expect(distinct.size).toBe(original.size);
  await choose(distinct);
  submit();
  await screen.findByText("Imported original.mp4.");
  expect(
    calls
      .filter((c) => c.path.startsWith("library/import?"))
      .map((c) => c.init.body),
  ).toEqual([original, distinct]);
  expect(
    calls.filter((c) => c.path.startsWith("library/import?")),
  ).toHaveLength(2);
  expect(screen.getByText(item.id)).toBeTruthy();
});

it.each(["read", "write"])(
  "preserves a returned operation and exposes a recovery warning when browser storage %s fails",
  async (failure) => {
    const { vi } = await import("vitest");
    const leak = () => {
      throw new DOMException("storage denied", "SecurityError");
    };
    const spy =
      failure === "read"
        ? vi.spyOn(window, "localStorage", "get").mockImplementation(leak)
        : vi.spyOn(Storage.prototype, "setItem").mockImplementation(leak);
    try {
      const calls = mount("/downloads", (path) =>
        path.startsWith("library/import?")
          ? new Response(
              JSON.stringify({ id: item.id, status: "finalizing" }),
              { status: 202 },
            )
          : path === "library/" + item.id + "?manual=true"
            ? { id: item.id, status: "uncertain" }
            : undefined,
      );
      fireEvent.change(await screen.findByLabelText("TMDB movie ID"), {
        target: { value: "42" },
      });
      fireEvent.change(screen.getByLabelText("Video file"), {
        target: { files: [new File(["owned"], "pending.mp4")] },
      });
      fireEvent.submit(
        screen.getByRole("button", { name: "Import file" }).closest("form")!,
      );
      await screen.findByText(/Publication uncertain/);
      expect(screen.getByText(item.id)).toBeTruthy();
      expect(
        screen.getByText(/browser storage.*original import ID/i),
      ).toBeTruthy();
      expect(
        calls.filter((c) => c.path.startsWith("library/import?")),
      ).toHaveLength(1);
    } finally {
      spy.mockRestore();
    }
  },
);

it("reconciles multiple original IDs independently and refreshes a mounted library and capacity on publication", async () => {
  const second = "b".repeat(32);
  localStorage.setItem("family-cinema.import.v1." + item.id, "pending");
  localStorage.setItem(
    "family-cinema.import.v1." + second,
    JSON.stringify({ name: "second.mp4", size: 8 }),
  );
  let published = false;
  const calls = mount("/library", (p) => {
    if (p === "library/" + item.id)
      return new Response(JSON.stringify({ detail: "Missing original" }), {
        status: 404,
      });
    if (p === "library/" + second)
      return published
        ? { ...item, id: second, name: "second.mp4" }
        : { id: second, status: "finalizing" };
    if (p === "library")
      return published ? [{ ...item, id: second, name: "second.mp4" }] : [];
  });
  await screen.findByText("Your library is empty");
  await waitFor(() =>
    expect(calls.some((c) => c.path === "library/" + second)).toBe(true),
  );
  published = true;
  await screen.findByText("second.mp4", {}, { timeout: 4500 });
  expect(calls.filter((c) => c.path === "storage").length).toBeGreaterThan(1);
  expect(localStorage.getItem("family-cinema.import.v1." + item.id)).toBe(
    "pending",
  );
  expect(localStorage.getItem("family-cinema.import.v1." + second)).toBeNull();
  expect(calls.some((c) => c.init.method === "POST")).toBe(false);
}, 6500);

it.each([undefined, "invalid-sample"])(
  "holds matching name and size when the saved sample is missing or malformed (%s)",
  async (sample) => {
    const candidate = new File(["movie"], "owned.mp4");
    localStorage.setItem(
      "family-cinema.import.v1." + item.id,
      JSON.stringify({ name: candidate.name, size: candidate.size, sample }),
    );
    const calls = mount("/downloads", (path) =>
      path === "library/" + item.id
        ? { id: item.id, status: "uncertain" }
        : undefined,
    );
    await screen.findByText(/Publication uncertain/);
    fireEvent.click(
      screen.getByRole("button", { name: "Import a different file" }),
    );
    fireEvent.change(screen.getByLabelText("TMDB movie ID"), {
      target: { value: "42" },
    });
    fireEvent.change(screen.getByLabelText("Video file"), {
      target: { files: [candidate] },
    });
    fireEvent.submit(
      screen.getByRole("button", { name: "Import file" }).closest("form")!,
    );
    await screen.findByText(/same name and size.*no usable content sample/i);
    expect(calls.some((c) => c.init.method === "POST")).toBe(false);
  },
);

it("retries a definitively absent upload with the original browser ID and exact file", async () => {
  const original = new File(["owned"], "original.mp4");
  let attempts = 0;
  const calls = mount("/downloads", (path) => {
    if (path.startsWith("library/import?")) {
      attempts++;
      if (attempts === 1) throw new TypeError("fixture connection lost");
      return {...item, name:original.name};
    }
    if (path === "library/" + item.id + "?manual=true") return {id:item.id, status:"not_received"};
  });
  fireEvent.change(await screen.findByLabelText("TMDB movie ID"), {target:{value:"42"}});
  fireEvent.change(screen.getByLabelText("Video file"), {target:{files:[original]}});
  fireEvent.submit(screen.getByRole("button",{name:"Import file"}).closest("form")!);
  fireEvent.click(await screen.findByRole("button",{name:"Retry this import ID"}));
  fireEvent.change(screen.getByLabelText("Video file"), {target:{files:[new File(["wrong"],original.name)]}});
  const submit = () => fireEvent.submit(screen.getByRole("button",{name:"Retry original file"}).closest("form")!);
  submit();
  await screen.findByText(/Select the original file and exact movie/);
  expect(attempts).toBe(1);
  fireEvent.change(screen.getByLabelText("Video file"), {target:{files:[original]}});
  submit();
  await screen.findByText("Imported original.mp4.");
  const requests = calls.filter(c=>c.path.startsWith("library/import?")).map(c=>new URLSearchParams(c.path.split("?")[1]));
  expect(requests.map(q=>q.get("operation_id"))).toEqual([item.id,item.id]);
  expect(requests.map(q=>q.get("retry"))).toEqual([null,"true"]);
});

it.each(["unverified lookup", "wrong response ID", "ordinary conflict"])(
  "keeps a rejected file locked after %s",
  async (failure) => {
    const original = new File(["fixture"], "original.txt");
    mount("/downloads", path => {
      if (path.startsWith("library/import?"))
        return new Response(JSON.stringify({detail:{
          code:"invalid_import_descriptor", id:failure === "wrong response ID" ? "d".repeat(32) : item.id,
          message:"Fixture descriptor rejected",
        }}), {status:failure === "ordinary conflict" ? 409 : 422});
      if (path === "library/" + item.id + "?manual=true")
        return failure === "unverified lookup" ? new Response(JSON.stringify({detail:"Lookup missing"}),{status:404}) :
          {id:item.id, status:"not_received"};
    });
    fireEvent.change(await screen.findByLabelText("TMDB movie ID"), {target:{value:"42"}});
    fireEvent.change(screen.getByLabelText("Video file"), {target:{files:[original]}});
    fireEvent.submit(screen.getByRole("button",{name:"Import file"}).closest("form")!);
    await screen.findByText(failure === "unverified lookup" ? "Lookup missing" : /original file was not published/i);
    expect(screen.queryByRole("button", {name:"Correct rejected import"})).toBeNull();
    expect(screen.getByText(item.id)).toBeTruthy();
  },
);

const recoveryKey = "family-cinema.import.v1." + item.id;
function storeOtherAttempt() {
  const key = recoveryKey + ".00000001-" + "b".repeat(32);
  localStorage.setItem(key, JSON.stringify({name:"other-attempt.mp4", size:5, manual:true, ref:JSON.stringify(item.ref)}));
  return key;
}

it("ignores a delayed rejection for an attempt already superseded in shared storage", async () => {
  let finish!: (response:Response) => void;
  const delayed = new Promise<Response>(resolve => { finish = resolve; });
  const calls = mount("/downloads", path => path.startsWith("library/import?") ? delayed :
    path === "library/" + item.id + "?manual=true" ? {id:item.id, status:"not_received"} : undefined);
  fireEvent.change(await screen.findByLabelText("TMDB movie ID"), {target:{value:"42"}});
  fireEvent.change(screen.getByLabelText("Video file"), {target:{files:[new File(["bytes"], "old.txt")]}});
  fireEvent.submit(screen.getByRole("button",{name:"Import file"}).closest("form")!);
  await waitFor(() => expect(calls.some(c=>c.path.startsWith("library/import?"))).toBe(true));
  const key = storeOtherAttempt();
  fireEvent(window,new StorageEvent("storage",{key}));
  finish(new Response(JSON.stringify({detail:{code:"invalid_import_descriptor",id:item.id,message:"Old rejection"}}), {status:422}));
  await screen.findByRole("button",{name:"Retry this import ID"});
  expect(screen.getByText("other-attempt.mp4")).toBeTruthy();
  expect(screen.queryByRole("button",{name:"Correct rejected import"})).toBeNull();
  expect(JSON.parse(localStorage.getItem(recoveryKey)!).rejected).not.toBe(true);
  expect(JSON.parse(localStorage.getItem(key)!).rejected).not.toBe(true);
});

it.each(["superseded during file read", "shared storage became read-only"])(
  "checks the shared correction receipt immediately before transfer when %s", async (change) => {
    localStorage.setItem(recoveryKey, JSON.stringify({name:"original.txt", size:5, manual:true, rejected:true,
      ref:JSON.stringify(item.ref)}));
    const calls = mount("/downloads", path => path === "library/" + item.id + "?manual=true" ?
      {id:item.id,status:"not_received"} : undefined);
    fireEvent.click(await screen.findByRole("button",{name:"Correct rejected import"}));
    fireEvent.change(screen.getByLabelText("TMDB movie ID"), {target:{value:"42"}});
    fireEvent.change(screen.getByLabelText("Video file"), {target:{files:[new File(["bytes"], "corrected.mp4")]}});
    const read = FileReader.prototype.readAsArrayBuffer;
    const spy = change === "superseded during file read" ?
      vi.spyOn(FileReader.prototype, "readAsArrayBuffer").mockImplementationOnce(function(this:FileReader, blob) {
        storeOtherAttempt(); // The browser has not delivered its storage event yet.
        read.call(this,blob);
      }) :
      vi.spyOn(Storage.prototype, "setItem").mockImplementationOnce(() => { throw new DOMException("read-only"); });
    try {
      fireEvent.submit(screen.getByRole("button",{name:"Submit corrected import"}).closest("form")!);
      await screen.findByText(change === "superseded during file read" ? /import attempt changed/i : /could not save this shared retry/i);
      expect(calls.some(c=>c.path.startsWith("library/import?"))).toBe(false);
    } finally {
      spy.mockRestore();
    }
});

it.each(["published", "no server record"])("checks status after another tab removes the receipt: %s", async (outcome) => {
  localStorage.setItem(recoveryKey,JSON.stringify({name:"old.txt",size:5,rejected:true,manual:true}));
  let read!: (response:Response) => void;
  const response = new Promise<Response>(resolve => {read=resolve;});
  const calls = mount("/downloads", path => path.startsWith("library/" + item.id) ? response : undefined);
  await waitFor(() => expect(calls.some(c=>c.path.startsWith("library/" + item.id))).toBe(true));
  localStorage.removeItem(recoveryKey);
  read(new Response(JSON.stringify(outcome === "published" ? item : {id:item.id,status:"not_received"})));
  if (outcome === "published") await screen.findByText("Imported " + item.name + ".");
  else await screen.findByRole("button",{name:"Retry this import ID"});
  expect(screen.queryByRole("button",{name:"Correct rejected import"})).toBeNull();
  expect(calls.some(c=>c.path.startsWith("library/import?"))).toBe(false);
});

it.each([
  ["a","b","before the read"], ["b","a","before the read"],
  ["a","b","during the read"], ["b","a","during the read"],
])("keeps same-generation attempts %s then %s status-only when the conflict appears %s", async (first, second, when) => {
  function storeAttempt(nonce: string) {
    const key = recoveryKey + ".00000001-" + nonce.repeat(32);
    localStorage.setItem(key,JSON.stringify({name:nonce+".mp4",size:5,manual:true,ref:JSON.stringify(item.ref)}));
    return key;
  }
  const firstKey = storeAttempt(first);
  let published = false;
  const calls = mount("/downloads", path => path === "library/" + item.id + "?manual=true"
    ? published ? item : {id:item.id,status:"not_received"} : undefined);
  fireEvent.click(await screen.findByRole("button",{name:"Retry this import ID"}));
  fireEvent.change(screen.getByLabelText("TMDB movie ID"), {target:{value:"42"}});
  fireEvent.change(screen.getByLabelText("Video file"), {target:{files:[new File(["bytes"],first+".mp4")]}});
  const read = FileReader.prototype.readAsArrayBuffer;
  const spy = vi.spyOn(FileReader.prototype,"readAsArrayBuffer").mockImplementationOnce(function(this:FileReader, blob) {
    if (when === "during the read") storeAttempt(second);
    return read.call(this,blob);
  });
  try {
    if (when === "before the read") storeAttempt(second);
    fireEvent.submit(screen.getByRole("button",{name:"Retry original file"}).closest("form")!);
    await screen.findByText(/simultaneous submissions.*checking the original ID/i);
    expect(spy).toHaveBeenCalledTimes(when === "before the read" ? 0 : 1);
    const previousChecks = calls.filter(c=>c.path.startsWith("library/" + item.id)).length;
    fireEvent.click(screen.getByRole("button",{name:"Check status"}));
    await waitFor(()=>expect(calls.filter(c=>c.path.startsWith("library/" + item.id)).length).toBeGreaterThan(previousChecks));
    expect(screen.queryByRole("button",{name:/Retry this import ID|Correct rejected import/})).toBeNull();
    expect(screen.getByText(item.id)).toBeTruthy();
    expect(calls.some(c=>c.path.startsWith("library/import?"))).toBe(false);
    published = true;
    fireEvent.click(screen.getByRole("button",{name:"Check status"}));
    await screen.findByText("Imported " + item.name + ".");
    expect(localStorage.getItem(firstKey)).toBeNull();
  } finally {
    spy.mockRestore();
  }
});
