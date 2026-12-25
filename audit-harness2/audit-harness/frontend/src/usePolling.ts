import { useEffect, useRef, useState } from "react";
import { ApiError } from "./api";
export function usePolling<T>(
  key: string,
  load: (signal: AbortSignal) => Promise<T>,
  keepGoing: (data: T) => boolean,
  interval = 2000,
) {
  const loader = useRef(load),
    continuation = useRef(keepGoing);
  loader.current = load;
  continuation.current = keepGoing;
  const [revision, setRevision] = useState(0);
  const [state, setState] = useState<{
    data: T | null;
    error: string;
    loading: boolean;
    updatedAt: Date | null;
  }>({ data: null, error: "", loading: true, updatedAt: null });
  useEffect(() => {
    let disposed = false,
      timer: ReturnType<typeof setTimeout> | undefined,
      failures = 0;
    const controller = new AbortController();
    setState({ data: null, error: "", loading: true, updatedAt: null });
    async function tick() {
      if (disposed) return;
      if (document.hidden) {
        timer = setTimeout(tick, interval);
        return;
      }
      try {
        const data = await loader.current(controller.signal);
        if (disposed) return;
        failures = 0;
        setState({ data, error: "", loading: false, updatedAt: new Date() });
        if (continuation.current(data)) timer = setTimeout(tick, interval);
      } catch (e) {
        if (disposed || controller.signal.aborted) return;
        const error = e instanceof Error ? e.message : "暂时无法获取数据";
        setState((old) => ({ ...old, error, loading: false }));
        if (
          !(e instanceof ApiError && [401, 403, 404].includes(e.status)) &&
          ++failures < 3
        )
          timer = setTimeout(tick, interval);
      }
    }
    void tick();
    return () => {
      disposed = true;
      controller.abort();
      clearTimeout(timer);
    };
  }, [key, revision, interval]);
  return { ...state, refresh: () => setRevision((v) => v + 1) };
}
