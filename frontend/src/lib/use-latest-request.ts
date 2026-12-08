import { useCallback, useEffect, useRef } from "react";

/** One owner for a replaceable request. Check its signal after every async result,
 * including failures and finally blocks, before updating the current view. */
export function useLatestRequest() {
  const current = useRef<AbortController | null>(null);
  const cancel = useCallback(() => { current.current?.abort(); }, []);
  const start = useCallback(() => {
    cancel();
    current.current = new AbortController();
    return current.current.signal;
  }, [cancel]);
  useEffect(() => cancel, [cancel]);
  return { start, cancel };
}
