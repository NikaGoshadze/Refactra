"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, use, useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { AuthControls } from "@/components/auth-controls";
import { TopBar } from "@/components/top-bar";
import { accessNotice, signInEnded, type SessionStatus } from "@/lib/api";
import { signInPath } from "@/lib/navigation";

type SessionContextValue = {
  session: SessionStatus | null; setSession: (session: SessionStatus) => void;
  /** A session cookie exists but is not checked yet: keep the space a signed-in user's page needs. */
  pending: boolean;
  /** The sign-in ended while its page was open. The page stays, so nothing typed is lost, but asks for nothing more. */
  ended: boolean;
  /** Goes up each time the user asks for the Workspace while already on it, which starts it over. */
  restarts: number;
};
const SessionContext = createContext<SessionContextValue | null>(null);

/** The account the header last confirmed; null until the first check answers. */
export function useSession(): SessionContextValue {
  const value = use(SessionContext);
  if (!value) throw new Error("useSession needs SiteShell.");
  return value;
}

/** Signs in again in a new tab and leads back to the same page there, while this tab keeps what was typed. */
export function SignInAgain() {
  return <Link href={signInPath(usePathname())} target="_blank" rel="noopener noreferrer">Sign in again</Link>;
}

/** The header and session shared by every page, so neither starts over when the page changes. */
export function SiteShell({ hasCookie, children }: { hasCookie: boolean; children: ReactNode }) {
  const pathname = usePathname();
  const [session, confirmSession] = useState<SessionStatus | null>(null);
  const [refused, setRefused] = useState(false);
  const setSession = useCallback((current: SessionStatus) => {
    confirmSession(current);
    setRefused(false);
  }, []);
  useEffect(() => {
    const end = () => setRefused(true);
    signInEnded.addEventListener("end", end);
    return () => signInEnded.removeEventListener("end", end);
  }, []);
  const ended = refused && session?.authenticated === true;
  const pending = session === null && hasCookie;
  const [restarts, setRestarts] = useState(0);
  const value = useMemo(() => ({ session, setSession, pending, ended, restarts }),
    [session, setSession, pending, ended, restarts]);
  const signIn = pathname === "/sign-in";
  const review = pathname === "/waitlist/review"; // Checks the owner's session itself.
  const open = signIn || review || pathname === "/waitlist" || pathname === "/privacy";
  // The other pages are only for signed-in users with access, so they always show the navigation.
  const showNav = !open || (pathname === "/privacy" && (pending || (session?.authenticated === true && !accessNotice(session))));
  function goHome() {
    if (pathname !== "/") return;
    window.scrollTo(0, 0);
    // With a "similar task" address the link itself changes the page; see RepositoryConnection.
    if (!window.location.search) setRestarts((count) => count + 1);
  }
  const signedOut = signIn || session?.authenticated === false;
  return (
    <SessionContext value={value}>
      <div className="workspace site">
        <div className="site-header">
          <TopBar showNav={showNav} home={signedOut ? "/sign-in" : "/"} onHome={goHome} />
          {signIn ? <div className="account-bar"><Link className="signin-privacy" href="/privacy" prefetch>Privacy</Link></div>
            : !review && <AuthControls session={session} onSessionChange={setSession} ended={ended} gate={!open} />}
        </div>
        {ended && <div className="error-box">
          <p role="alert">Your sign-in has ended, so this page no longer updates. Sign in again in a new tab, then come
            back here. What you typed stays on this page.</p>
          <SignInAgain />
        </div>}
        {children}
      </div>
    </SessionContext>
  );
}
