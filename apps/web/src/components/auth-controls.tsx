"use client";

import { ShieldLockIcon, SignOutIcon, TriangleDownIcon } from "@primer/octicons-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Spinner } from "@/components/working";
import { accessNotice, request, type SessionStatus } from "@/lib/api";
import { forgetAll } from "@/lib/cache";
import { signInPath } from "@/lib/navigation";

/** The account menu, shown in the top bar. On app pages (`gate`), signed-out visitors go to the sign-in page and
 * users without access go to the waitlist page. */
export function AuthControls({ session, onSessionChange, ended, gate = false }: {
  session: SessionStatus | null; onSessionChange: (session: SessionStatus) => void; ended: boolean; gate?: boolean;
}) {
  const router = useRouter();
  const pathname = usePathname();
  // A session known from an earlier page shows at once while each new page checks it again.
  const [loading, setLoading] = useState(session === null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const menu = useRef<HTMLDetailsElement>(null);

  // Close the account menu on an outside click, a followed link or Escape, like GitHub's menus.
  useEffect(() => {
    function close(event: MouseEvent | KeyboardEvent) {
      const current = menu.current;
      if (!current?.open) return;
      const target = event.target as Element;
      if (event instanceof KeyboardEvent ? event.key === "Escape" : !current.contains(target) || target.closest("a")) {
        current.open = false;
      }
    }
    document.addEventListener("click", close);
    document.addEventListener("keydown", close);
    return () => { document.removeEventListener("click", close); document.removeEventListener("keydown", close); };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    request<SessionStatus>("auth/session", { signal: controller.signal })
      .then((current) => {
        if (controller.signal.aborted) return;
        if (!current.authenticated) forgetAll();
        setError(null);
        onSessionChange(current);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Could not load your account.");
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [retry, pathname, onSessionChange]);

  // After signing in again in another tab, this one goes on where it stopped as soon as it is shown.
  useEffect(() => {
    if (!ended) return;
    const check = () => {
      if (!document.hidden) request<SessionStatus>("auth/session")
        .then((current) => { if (current.authenticated) onSessionChange(current); })
        .catch(() => undefined); // The page still says that the sign-in ended.
    };
    document.addEventListener("visibilitychange", check);
    return () => document.removeEventListener("visibilitychange", check);
  }, [ended, onSessionChange]);

  useEffect(() => {
    if (!gate || !session) return;
    if (!session.authenticated) router.replace(signInPath(pathname + window.location.search));
    else if (accessNotice(session)) router.replace("/waitlist");
  }, [gate, session, router, pathname]);

  function retryAccount() {
    setError(null);
    setLoading(true);
    setRetry((value) => value + 1);
  }

  async function signOut() {
    setBusy(true);
    setError(null);
    try {
      await request<void>("auth/logout", { method: "POST", headers: { "X-Refactra-CSRF": "1" } });
      forgetAll();
      onSessionChange({ authenticated: false, user: null });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign out failed. Please try again.");
    } finally { setBusy(false); }
  }

  return (
    <section className="account-bar" aria-label="GitHub account">
      {loading ? <span className="avatar-skeleton" role="status"><span className="sr-only">Checking account…</span></span> : session?.authenticated && !ended ? (
        <details className="account-menu" ref={menu}>
          <summary aria-label={`Account menu for ${session.user.login}`}>
            {/* GitHub serves the avatar; the user ID is already public on GitHub. */}
            {/* eslint-disable-next-line @next/next/no-img-element -- a small external avatar needs no optimisation. */}
            <img src={`https://avatars.githubusercontent.com/u/${session.user.user_id}?s=64&v=4`} alt="" width={32} height={32}
              referrerPolicy="no-referrer" />
            <TriangleDownIcon size={16} aria-hidden="true" />
          </summary>
          <div className="account-dropdown">
            <p role="status">Signed in as <strong>{session.user.login}</strong></p>
            <Link href="/privacy" prefetch><ShieldLockIcon size={16} aria-hidden="true" />Privacy and your data</Link>
            <button type="button" disabled={busy} onClick={signOut}>
              {busy ? <><Spinner />Signing out…</> : <><SignOutIcon size={16} aria-hidden="true" />Sign out</>}
            </button>
          </div>
        </details>
      ) : session ? <>
        <span className="sr-only" role="status">Not signed in</span>
        {/* Through the sign-in page, where the privacy text is agreed to. */}
        <Link className="account-signin" href={signInPath(pathname)} target={ended ? "_blank" : undefined}>Sign in</Link>
      </> : <button type="button" onClick={retryAccount}>Retry account</button>}
      {error && <p className="account-error" role="alert">{error}</p>}
    </section>
  );
}
