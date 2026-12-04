import { useEffect, useRef } from "react";

/** Run `task` now and then every `ms` while the tab is visible (pass `null` to pause). */
export function usePoll(task: () => Promise<void>, ms: number | null) {
  const latest = useRef(task);
  useEffect(() => {
    latest.current = task;
  });
  useEffect(() => {
    if (ms === null || ms <= 0) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const clear = () => {
      if (timer !== undefined) {
        clearTimeout(timer);
        timer = undefined;
      }
    };
    const tick = async () => {
      clear();
      if (!alive || document.hidden) return;
      try {
        await latest.current();
      } finally {
        if (alive && !document.hidden) timer = setTimeout(tick, ms);
      }
    };
    const onVisibility = () => {
      if (!document.hidden) void tick();
      else clear();
    };
    document.addEventListener("visibilitychange", onVisibility);
    void tick();
    return () => {
      alive = false;
      clear();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [ms]);
}
