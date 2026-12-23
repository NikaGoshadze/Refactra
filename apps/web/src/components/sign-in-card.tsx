"use client";

import { CheckIcon, MarkGithubIcon, XIcon } from "@primer/octicons-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type MouseEvent } from "react";
import { PrivacyAgreement, useAgreed } from "@/components/privacy-agreement";
import { useSession } from "@/components/site-shell";
import { Spinner } from "@/components/working";
import { accessNotice, request, type SessionStatus } from "@/lib/api";
import { loginHref } from "@/lib/navigation";

/** `remembered` says whether this browser already agreed to the privacy text; without that there is no way on to GitHub. */
export function SignInCard({ next, remembered, retentionDays }: { next: string; remembered: boolean; retentionDays: number | null }) {
  const router = useRouter();
  const { setSession } = useSession();
  const [redirecting, setRedirecting] = useState(false);
  const agreed = useAgreed(remembered);
  const [asked, setAsked] = useState(false);
  const box = useRef<HTMLInputElement>(null);

  // Coming back with the browser's Back button restores this page from cache; reset the button.
  useEffect(() => {
    const reset = (event: PageTransitionEvent) => { if (event.persisted) setRedirecting(false); };
    window.addEventListener("pageshow", reset);
    return () => window.removeEventListener("pageshow", reset);
  }, []);

  function start(event: MouseEvent<HTMLAnchorElement>) {
    if (redirecting) event.preventDefault(); // One hand-off to GitHub at a time.
    else setRedirecting(true);
  }

  // Someone already signed in (for example from a bookmark) goes straight on.
  useEffect(() => {
    const controller = new AbortController();
    request<SessionStatus>("auth/session", { signal: controller.signal })
      .then((session) => {
        if (controller.signal.aborted) return;
        setSession(session);
        if (session.authenticated) router.replace(accessNotice(session) ? "/waitlist" : next);
      })
      .catch(() => { /* The sign-in button works without this check. */ });
    return () => controller.abort();
  }, [next, router, setSession]);

  return (
    <section className="signin-card" aria-labelledby="signin-card-title">
      <h2 id="signin-card-title">Sign in to Refactra</h2>
      <p className="signin-card-copy">Use your GitHub account to sign in.</p>
      <PrivacyAgreement agreed={agreed} asked={asked} box={box} retentionDays={retentionDays} />
      {/* A plain link: OAuth needs full navigation without prefetching. Until the box is ticked it only points there. */}
      {agreed ? <a className={`signin-button${redirecting ? " is-redirecting" : ""}`} href={loginHref(next)} onClick={start}
        aria-disabled={redirecting || undefined}>
        {redirecting ? <><Spinner />Redirecting to GitHub…</> : <><MarkGithubIcon size={20} aria-hidden="true" />Sign in with GitHub</>}
      </a> : <button type="button" className="signin-button" aria-disabled="true" onClick={() => { setAsked(true); box.current?.focus(); }}>
        <MarkGithubIcon size={20} aria-hidden="true" />Sign in with GitHub
      </button>}
      <h3>Refactra can</h3>
      <ul className="signin-scope signin-can">
        <li><CheckIcon size={16} aria-hidden="true" />Read only repositories where you install the Refactra GitHub App</li>
        <li><CheckIcon size={16} aria-hidden="true" />Push a new branch and open a draft PR after you approve the plan and the change</li>
      </ul>
      <h3>Refactra cannot</h3>
      <ul className="signin-scope signin-cannot">
        <li><XIcon size={16} aria-hidden="true" />See repositories without the app installed</li>
        <li><XIcon size={16} aria-hidden="true" />Change existing branches or merge PRs</li>
        <li><XIcon size={16} aria-hidden="true" />Bake you a cake…</li>
      </ul>
      <p className="signin-note">
        New accounts wait for an invite. Delete your account and data on the <Link href="/privacy">privacy page</Link>.
      </p>
    </section>
  );
}
