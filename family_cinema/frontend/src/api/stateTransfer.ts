import { apiResponse } from "./client";

export const transferLimit = 8 * 1024 * 1024;
const providerNames = new Map([
  ["tmdb", "TMDB"], ["omdb", "OMDb"], ["common_sense_media", "Common Sense Media"], ["mock_demo", "Demo provider"],
]);
export interface TransferSummary {
  counts: { watchlist: number; progress: number; library: number };
  reauthorization: string[];
}

export function checkTransferFile(file: File) {
  if (file.size > transferLimit) throw new Error("The transfer file exceeds 8 MiB.");
  if (!file.size || (!file.name.toLowerCase().endsWith(".json") && file.type !== "application/json")) {
    throw new Error("Select a nonempty JSON transfer file.");
  }
}

function post(action: "export" | "preview" | "import", file?: Blob) {
  return apiResponse("api/state-transfer/" + action, {
    method: "POST",
    headers: { "X-Family-Cinema-Transfer": "1", ...(file && { "Content-Type": "application/json" }) },
    body: file,
    cache: "no-store",
  });
}

function isJson(response: Response) {
  return response.headers.get("content-type")?.split(";")[0].trim().toLowerCase() === "application/json";
}

export async function downloadState() {
  const response = await post("export");
  if (!isJson(response) || !/^attachment(?:;|$)/i.test(response.headers.get("content-disposition") ?? "") ||
      Number(response.headers.get("content-length")) > transferLimit)
    throw new Error("Family Cinema did not return a valid transfer file.");
  const file = await response.blob();
  if (!file.size || file.size > transferLimit) throw new Error("Family Cinema did not return a valid transfer file.");
  const url = URL.createObjectURL(file);
  try {
    const link = document.createElement("a");
    link.href = url;
    link.download = "family-cinema-state.json";
    document.body.append(link);
    try { link.click(); } finally { link.remove(); }
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

export async function transferState(action: "preview" | "import", snapshot: Blob): Promise<TransferSummary> {
  const response = await post(action, snapshot);
  const result = isJson(response) ? await response.json().catch(() => null) : null;
  const counts = result?.counts;
  if (!counts || ![counts.watchlist, counts.progress, counts.library].every(n => Number.isSafeInteger(n) && n >= 0) ||
      !Array.isArray(result.reauthorization) || !result.reauthorization.every((id: unknown) => typeof id === "string" && providerNames.has(id)) ||
      (action === "import" && result.reauthorization.length > 0))
    throw new Error("Family Cinema did not return a valid transfer summary.");
  return { counts, reauthorization: result.reauthorization.map((id: string) => providerNames.get(id)!) };
}
