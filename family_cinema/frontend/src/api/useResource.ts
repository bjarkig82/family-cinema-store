import { useCallback, useEffect, useState } from "react";
import { apiFetch, errorText } from "./client";

export interface CustomHandler<T = void> {
  (path: string): unknown | T | null;
}

export function useResource<T>(
  path: string | null,
  interval = 0,
  sourceRevision = 0,
  custom?: CustomHandler,
) {
  const [revision, setRevision] = useState(0);
  const [result, setResult] = useState<{
    path: string;
    data?: T;
    error?: string;
  }>();
  const reload = useCallback(() => setRevision((n) => n + 1), []);
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;

    async function read() {
      try {
        if (custom != null && path != null && path.startsWith("api/")) {
          // For testing, use custom handler to mock responses
          const data = custom(path as string);
          if (data) setResult({ path: path!, data: data as T });
          return;
        }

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
        if (!controller.signal.aborted && interval)
          timer = setTimeout(read, interval);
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
