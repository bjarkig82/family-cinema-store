export class RejectedImportDescriptor extends Error {
  constructor(message: string, readonly operationId: string) { super(message); }
}

export const SETTINGS_READ_TIMEOUT_MS = 15_000;

function gatewayMessage(status: number, method = "GET") {
  const timeout = status === 504 || status === 522 || status === 524;
  if (!timeout && ![502, 503, 520, 521, 523, 525, 526, 527, 530].includes(status)) return;
  const advice = method.toUpperCase() === "GET"
    ? "Try loading this information again."
    : "Check the current state before repeating this action.";
  return (timeout ? "The gateway timed out" : "The gateway could not complete the request") + " (HTTP " + status + "). " + advice;
}

/** Keep credentials inside the current Ingress session. */
export async function apiResponse(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  const root = new URL("./", window.location.href);
  const url = new URL(path.replace(/^\//, ""), root);
  if (!url.href.startsWith(new URL("api/", root).href))
    throw new Error("Invalid API path");
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type"))
    headers.set("Content-Type", "application/json");
  let response: Response;
  try {
    response = await fetch(url, {
      ...init,
      headers,
      credentials: "same-origin",
      redirect: "error",
    });
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new Error(
      "Connection lost. Check the current status before trying again.",
    );
  }
  if (!response.ok) {
    const gatewayError = gatewayMessage(response.status, init.method);
    // Proxy pages can contain Ingress URLs and diagnostics. Never render them.
    if (gatewayError && !response.headers.get("Content-Type")?.toLowerCase().includes("json"))
      throw new Error(gatewayError);
    if (path.startsWith("api/state-transfer/")) {
      const reason = ({
        403: "Administrator access is required.",
        409: "The app state prevents this transfer. Check that the destination is fresh and that no work is in progress.",
        413: "The transfer file exceeds 8 MiB.",
        415: "Select a JSON transfer file.",
        422: "Family Cinema could not validate this transfer.",
      } as Record<number, string>)[response.status];
      throw new Error(reason ?? "The transfer request failed.");
    }
    if (path === "api/settings/flixtor") {
      const reason = ({
        403: "Flixtor account access requires administrator Ingress and a verified Supervisor 2026.10.2 or later.",
        412: "The saved Flixtor credentials changed. Reload Settings before trying again.",
        422: "Check the Flixtor email and password and try again.",
        503: "Flixtor credential storage is unavailable.",
      } as Record<number, string>)[response.status];
      throw new Error(reason ?? gatewayError ?? "The Flixtor settings request failed.");
    }
    const body = await response.json().catch(() => null);
    if (gatewayError && !body?.detail) throw new Error(gatewayError);
    const detail = body?.detail;
    const message = typeof detail === "string" ? detail : detail?.message;
    // Non-JSON proxy errors and original inputs (including write-only keys) are never rendered.
    if (
      !path.includes("/provider-keys/") &&
      typeof message === "string" &&
      message.length < 300 &&
      !/https?:|bearer |authsig|token[=:]/i.test(message)
    ) {
      if (path.startsWith("api/library/import?") && init.method === "POST" && response.status === 422 &&
          detail?.code === "invalid_import_descriptor" && typeof detail.id === "string" && /^[a-f0-9]{32}$/.test(detail.id))
        throw new RejectedImportDescriptor(message, detail.id);
      throw new Error(message);
    }
    throw new Error("Request failed (" + response.status + ").");
  }
  return response;
}

async function readJson<T>(path: string, init: RequestInit): Promise<T> {
  const response = await apiResponse(path, init);
  if (response.status === 204) return undefined as T;
  try {
    return await response.json();
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new Error((init.method ?? "GET").toUpperCase() === "GET"
      ? "Family Cinema returned an unreadable response. Try loading this information again."
      : "Family Cinema returned an unreadable response. Check the current state before repeating this action.");
  }
}

export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const settingsRead = (init.method ?? "GET").toUpperCase() === "GET"
    && /^api\/(settings(?:\/[^?]*)?|storage|receivers|retention\/preview)(?:\?|$)/.test(path);
  if (!settingsRead) return readJson<T>(path, init);

  const controller = new AbortController();
  const cancel = () => controller.abort();
  if (init.signal?.aborted) cancel();
  else init.signal?.addEventListener("abort", cancel, { once: true });
  let timedOut = false;
  const deadline = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, SETTINGS_READ_TIMEOUT_MS);
  try {
    return await readJson<T>(path, {...init, signal: controller.signal});
  } catch (error) {
    if (timedOut) throw new Error("Family Cinema took too long to respond. Try loading this information again.");
    throw error;
  } finally {
    window.clearTimeout(deadline);
    init.signal?.removeEventListener("abort", cancel);
  }
}
export const send = <T>(path: string, method: string, body?: unknown) =>
  apiFetch<T>("api/" + path, {
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
export const errorText = (error: unknown) =>
  error instanceof Error
    ? error.message
    : "The request could not be completed.";
