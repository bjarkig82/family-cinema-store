import { useEffect, useState } from "react";
import { type Attribution, type TitleRef } from "../types";
import { apiFetch } from "./client";

interface TitleAvailability {
  ref: TitleRef;
  included: boolean;
  paid: boolean;
  checking: boolean;
  unverified: boolean;
}

interface AvailabilityPage {
  run_id: string;
  configured: boolean;
  items: TitleAvailability[];
  attribution?: Attribution | null;
}

const path = "api/discover/availability";
const pollInterval = 1000;
const requestBudget = 70_000;

export function useDiscoverAvailability(titles: TitleRef[], enabled: boolean) {
  const [revision, setRevision] = useState(0);
  const body = enabled && titles.length ? JSON.stringify({ titles, refresh: revision > 0 }) : "";
  const [state, setState] = useState<{ body: string; revision: number; data?: AvailabilityPage; failed?: boolean }>();

  useEffect(() => {
    if (!body) return;
    const controller = new AbortController();
    let poll: ReturnType<typeof setTimeout>;
    const timeout = setTimeout(() => {
      controller.abort();
      clearTimeout(poll);
      setState({ body, revision, failed: true });
    }, requestBudget);

    async function update(runId?: string) {
      try {
        const data = await apiFetch<AvailabilityPage>(runId ? path + "/" + runId : path, {
          method: runId ? "GET" : "POST",
          body: runId ? undefined : body,
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        setState({ body, revision, data });
        if (data.items.some(item => item.checking)) {
          poll = setTimeout(() => void update(data.run_id), pollInterval);
        } else {
          clearTimeout(timeout);
        }
      } catch {
        clearTimeout(timeout);
        if (!controller.signal.aborted) setState({ body, revision, failed: true });
      }
    }

    void update();
    return () => {
      controller.abort();
      clearTimeout(poll);
      clearTimeout(timeout);
    };
  }, [body, revision]);

  const current = state?.body === body && state.revision === revision ? state : undefined;
  return {
    results: current?.data,
    failed: !!current?.failed,
    checking: !!body && (!current || !!current.data?.items.some(item => item.checking)),
    refresh: () => setRevision(value => value + 1),
  };
}
