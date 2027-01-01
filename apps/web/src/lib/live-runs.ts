import { useEffect, useEffectEvent, useRef } from "react";
import { useSession } from "@/components/site-shell";
import { runChanges } from "@/lib/api";
import { pollDelay } from "@/lib/polling";

const CHECK_MS = 5000;

/**
 * Keeps a list of runs current. `refresh` runs at once when this tab changes a run or comes back into
 * view, and every five seconds while `live` is "moving". "due" also loads now and retries until it works;
 * "off" waits, for example while the list loads something else. Nothing is requested from a hidden tab, or
 * while the user is signed out.
 * `refresh` rejects when it fails; the signal ends when a newer refresh starts or the list goes away.
 */
export function useLiveRuns(live: "off" | "due" | "still" | "moving", refresh: (signal: AbortSignal) => Promise<void>) {
  const { ended } = useSession();
  const missed = useRef(false); // Signed out for a while, so the list may be out of date.
  const load = useEffectEvent(refresh);
  useEffect(() => {
    if (ended) missed.current = true;
    if (live === "off" || ended) return;
    let current = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    function schedule() {
      if (live !== "still" && !document.hidden) timer = setTimeout(check, pollDelay(CHECK_MS, failures));
    }
    async function check() {
      clearTimeout(timer);
      current.abort();
      const { signal } = current = new AbortController();
      try {
        await load(signal);
        failures = 0;
      } catch {
        failures += 1;
      }
      if (!signal.aborted) schedule();
    }
    function onVisibility() {
      clearTimeout(timer);
      if (!document.hidden) void check();
    }
    if (live === "due" || missed.current) void check();
    else schedule();
    missed.current = false;
    runChanges.addEventListener("change", check);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      clearTimeout(timer);
      current.abort();
      runChanges.removeEventListener("change", check);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [live, ended]);
}
