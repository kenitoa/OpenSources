import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, request } from "./api";
import type { Parser } from "./api";

export function useRemote<T>(path: string, parser: Parser<T>, interval = 0) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<unknown>();
  const [loading, setLoading] = useState(true);
  const [updatedAt, setUpdatedAt] = useState<Date>();
  const [revision, setRevision] = useState(0);
  const currentPath = useRef(path);
  const parserRef = useRef(parser);
  parserRef.current = parser;
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  useEffect(() => {
    const abort = new AbortController();
    if (currentPath.current !== path) {
      setData(undefined);
      setError(undefined);
      setUpdatedAt(undefined);
      currentPath.current = path;
    }
    setLoading(true);
    request(path, parserRef.current, { signal: abort.signal })
      .then((value) => {
        if (!abort.signal.aborted) {
          setData(value);
          setError(undefined);
          setUpdatedAt(new Date());
        }
      })
      .catch((reason: unknown) => {
        if (!abort.signal.aborted) {
          setError(reason);
          if (reason instanceof ApiError && reason.status === 401)
            window.dispatchEvent(new Event("dotger:session-expired"));
        }
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [path, revision]);
  useEffect(() => {
    if (
      !interval ||
      loading ||
      (error instanceof ApiError && [401, 403, 404].includes(error.status))
    )
      return;
    // Schedule after completion. A slow request must not be aborted by its own polling timer.
    const resume = () => {
      if (!document.hidden) refresh();
    };
    const timer = document.hidden
      ? undefined
      : window.setTimeout(resume, interval);
    document.addEventListener("visibilitychange", resume);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", resume);
    };
  }, [interval, loading, error, refresh, updatedAt]);
  const changed = currentPath.current !== path;
  return {
    data: changed ? undefined : data,
    error: changed ? undefined : error,
    loading: changed || loading,
    refresh,
    updatedAt: changed ? undefined : updatedAt,
  };
}
