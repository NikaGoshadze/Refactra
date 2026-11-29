"use client";

import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";

/** A thin bar across the top of the page while the next page loads, like GitHub's. */
export function NavigationProgress() {
  const pathname = usePathname();
  const [phase, setPhase] = useState<"idle" | "loading" | "done">("idle");
  const loading = useRef(false);

  useEffect(() => {
    function onClick(event: MouseEvent) {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const link = (event.target as Element | null)?.closest?.("a");
      if (!link || link.target === "_blank" || link.hasAttribute("download")) return;
      const url = new URL(link.href, window.location.href);
      // External sites and API links (such as the GitHub hand-off) leave this app entirely.
      if (url.origin !== window.location.origin || url.pathname.startsWith("/api/")) return;
      if (url.pathname === window.location.pathname && url.search === window.location.search) return;
      loading.current = true;
      setPhase("loading");
    }
    document.addEventListener("click", onClick);
    return () => document.removeEventListener("click", onClick);
  }, []);

  // A new path means the page arrived: finish the bar, then hide it.
  useEffect(() => {
    if (!loading.current) return;
    loading.current = false;
    const finish = setTimeout(() => setPhase("done"), 0);
    const hide = setTimeout(() => setPhase("idle"), 400);
    return () => { clearTimeout(finish); clearTimeout(hide); };
  }, [pathname]);

  // Never leave the bar running if a navigation is abandoned.
  useEffect(() => {
    if (phase !== "loading") return;
    const timer = setTimeout(() => { loading.current = false; setPhase("idle"); }, 15000);
    return () => clearTimeout(timer);
  }, [phase]);

  return <div className={`nav-progress nav-${phase}`} aria-hidden="true" />;
}
