import { useEffect, useState } from "react";
import type { Availability } from "../types";

function expiry(record: Availability) {
  if (
    !record.expires_at ||
    !["available", "unavailable", "unknown", "ambiguous"].includes(record.status)
  )
    return NaN;
  return Date.parse(record.expires_at);
}
// A clock tick only changes the presentation. Checking a provider remains an explicit POST.
export function useAvailabilityExpiry(records?: Availability[]) {
  const [revision, tick] = useState(0);
  const now = Date.now();
  const next = Math.min(...(records ?? []).map(expiry).filter((t) => t > now));
  useEffect(() => {
    if (!Number.isFinite(next)) return;
    const update = () => tick((n) => n + 1);
    const timer = setTimeout(
      update,
      Math.min(2147483647, Math.max(0, next - Date.now())),
    );
    document.addEventListener("visibilitychange", update);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, [next, revision]);
  return records?.map((record) =>
    expiry(record) <= now
      ? {
          ...record,
          status: "stale",
          observed_status: record.observed_status ?? record.status,
        }
      : record,
  );
}
