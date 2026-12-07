export class RejectedImportDescriptor extends Error {
  constructor(message: string, readonly operationId: string) { super(message); }
}

/** Keep credentials inside the current Ingress session. */
export async function apiFetch<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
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
    const body = await response.json().catch(() => null);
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
  return response.status === 204 ? (undefined as T) : response.json();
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
