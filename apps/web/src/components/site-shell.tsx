"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, use, useMemo, useState, type ReactNode } from "react";
import { AuthControls } from "@/components/auth-controls";
import { TopBar } from "@/components/top-bar";
import { accessNotice, type SessionStatus } from "@/lib/api";

type SessionContextValue = {
  session: SessionStatus | null; setSession: (session: SessionStatus) => void;
  /** A session cookie exists but is not checked yet: keep the space a signed-in user's page needs. */
  pending: boolean;
};
const SessionContext = createContext<SessionContextValue | null>(null);

/** The account the header last confirmed; null until the first check answers. */
export function useSession(): SessionContextValue {
  const value = use(SessionContext);
  if (!value) throw new Error("useSession needs SiteShell.");
  return value;
}

/** The header and session shared by every page, so neither starts over when the page changes. */
export function SiteShell({ hasCookie, children }: { hasCookie: boolean; children: ReactNode }) {
  const pathname = usePathname();
  const [session, setSession] = useState<SessionStatus | null>(null);
  const pending = session === null && hasCookie;
  const value = useMemo(() => ({ session, setSession, pending }), [session, pending]);
  const signIn = pathname === "/sign-in";
  const review = pathname === "/waitlist/review"; // Checks the owner's session itself.
  const open = signIn || review || pathname === "/waitlist" || pathname === "/privacy";
  // The other pages are only for signed-in users with access, so they always show the navigation.
  const showNav = !open || (pathname === "/privacy" && (pending || (session?.authenticated === true && !accessNotice(session))));
  const signedOut = signIn || session?.authenticated === false;
  return (
    <SessionContext value={value}>
      <div className="workspace site">
        <div className="site-header">
          <TopBar showNav={showNav} home={signedOut ? "/sign-in" : "/"} />
          {signIn ? <div className="account-bar"><Link className="signin-privacy" href="/privacy" prefetch>Privacy</Link></div>
            : !review && <AuthControls session={session} onSessionChange={setSession} gate={!open} />}
        </div>
        {children}
      </div>
    </SessionContext>
  );
}
