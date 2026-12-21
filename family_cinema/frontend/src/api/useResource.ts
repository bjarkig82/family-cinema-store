import { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch, errorText } from "./client";

export function useResource<T>(
  path: string | null,
  interval = 0,
  sourceRevision = 0,
) {
  const [revision, setRevision] = useState(0);
  const [result, setResult] = useState<{
    path: string;
    data?: T;
    error?: string;
  }>();
  // reload() resolves once a read started by it (or a later one) has finished.
  const requested = useRef(0);
  const waiters = useRef<{ target: number; resolve: () => void }[]>([]);
  const reload = useCallback(() => new Promise<void>((resolve) => {
    const target = ++requested.current;
    waiters.current.push({ target, resolve });
    setRevision(target);
  }), []);
  useEffect(() => {
    const settle = () => {
      const done = waiters.current.filter((waiter) => waiter.target <= revision);
      waiters.current = waiters.current.filter((waiter) => waiter.target > revision);
      done.forEach((waiter) => waiter.resolve());
    };
    if (!path) {
      settle();
      return;
    }
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const data = await apiFetch<T>("api/" + path, {
          signal: controller.signal,
        });
        if (!controller.signal.aborted) setResult({ path: path!, data });
      } catch (e) {
        if (!controller.signal.aborted)
          setResult((previous) => ({
            path: path!,
            data: previous?.path === path ? previous.data : undefined,
            error: errorText(e),
          }));
      } finally {
        if (!controller.signal.aborted) {
          settle();
          if (interval) timer = setTimeout(read, interval);
        }
      }
    }
    void read();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [path, revision, interval, sourceRevision]);
  const current = result?.path === path ? result : undefined;
  return {
    data: current?.data,
    error: current?.error,
    loading: !!path && !current,
    reload,
  };
}
