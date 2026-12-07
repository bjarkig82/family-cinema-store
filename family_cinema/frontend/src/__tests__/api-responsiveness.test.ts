// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { apiFetch, SETTINGS_READ_TIMEOUT_MS } from "../api/client";

const body = "<html>private-proxy-diagnostic</html>";
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it.each([502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 527, 530])(
  "shows a recoverable HTTP %s error without reading the gateway page", async status => {
    const page = new Response(body, {status, headers: {"Content-Type": "text/html"}});
    const parse = vi.spyOn(page, "json");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(page));
    await expect(apiFetch("api/settings")).rejects.toThrow(
      new RegExp("gateway.*HTTP " + status + ".*Try loading this information again"),
    );
    expect(parse).not.toHaveBeenCalled();
  },
);

it("handles malformed JSON on a gateway response and on an apparent success without exposing its contents", async () => {
  vi.stubGlobal("fetch", vi.fn()
    .mockResolvedValueOnce(new Response(body, {status: 524, headers: {"Content-Type": "application/json"}}))
    .mockResolvedValueOnce(new Response(body, {status: 200})));
  await expect(apiFetch("api/settings")).rejects.toThrow(/^The gateway timed out \(HTTP 524\)\. Try loading this information again\.$/);
  await expect(apiFetch("api/settings")).rejects.toThrow(/^Family Cinema returned an unreadable response\. Try loading this information again\.$/);
});

it("keeps specific JSON application errors visible for a failed read", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({detail: "Receiver discovery is unavailable."}, {status: 503})));
  await expect(apiFetch("api/receivers")).rejects.toThrow("Receiver discovery is unavailable.");
});

function stalledRead(_url: URL, {signal}: RequestInit) {
  return new Promise<Response>((_, reject) => {
    signal!.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), {once: true});
  });
}

it.each(["settings", "settings/providers", "storage", "receivers", "retention/preview"])(
  "bounds the %s read and lets a subsequent explicit retry succeed", async resource => {
    vi.useFakeTimers();
    const fetch = vi.fn().mockImplementationOnce(stalledRead).mockResolvedValueOnce(Response.json({value: 1}));
    vi.stubGlobal("fetch", fetch);
    const failure = expect(apiFetch("api/" + resource)).rejects.toThrow("Family Cinema took too long to respond.");
    await vi.advanceTimersByTimeAsync(SETTINGS_READ_TIMEOUT_MS);
    await failure;
    expect(fetch).toHaveBeenCalledTimes(1);
    await expect(apiFetch("api/" + resource)).resolves.toEqual({value: 1});
    expect(vi.getTimerCount()).toBe(0);
  },
);

it("bounds a stalled response body after the server has sent headers", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", vi.fn(async (_url, {signal}: RequestInit) => new Response(new ReadableStream({
    start(controller) {
      signal!.addEventListener("abort", () => controller.error(new DOMException("Aborted", "AbortError")), {once: true});
    },
  }))));
  const failure = expect(apiFetch("api/settings")).rejects.toThrow("Family Cinema took too long to respond.");
  await vi.advanceTimersByTimeAsync(SETTINGS_READ_TIMEOUT_MS);
  await failure;
  expect(vi.getTimerCount()).toBe(0);
});

it("preserves caller cancellation and clears the settings timeout on unmount", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", vi.fn(stalledRead));
  const scope = new AbortController();
  const failure = expect(apiFetch("api/settings/providers", {signal: scope.signal})).rejects.toMatchObject({name: "AbortError"});
  scope.abort();
  await failure;
  expect(vi.getTimerCount()).toBe(0);
});

it.each(["api/settings", "api/library/import"])(
  "leaves the %s mutation running past the read deadline and reports an uncertain gateway result", async path => {
    vi.useFakeTimers();
    let finish!: (r: Response) => void;
    const fetch = vi.fn(() => new Promise<Response>(resolve => { finish = resolve; }));
    vi.stubGlobal("fetch", fetch);
    const outcome = apiFetch(path, {method: "POST", body: "fixture"});
    await vi.advanceTimersByTimeAsync(2 * SETTINGS_READ_TIMEOUT_MS);
    expect(vi.getTimerCount()).toBe(0);
    expect(fetch).toHaveBeenCalledTimes(1);
    finish(new Response(body, {status: 524}));
    await expect(outcome).rejects.toThrow(/^The gateway timed out \(HTTP 524\)\. Check the current state before repeating this action\.$/);
  },
);
