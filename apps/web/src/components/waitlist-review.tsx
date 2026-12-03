"use client";

import { CheckCircleIcon, ClockIcon, XCircleIcon } from "@primer/octicons-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ApiError, request } from "@/lib/api";
import { signInPath } from "@/lib/navigation";

export type WaitlistDecision = "approve" | "decline";

type Entry = {
  github_login: string;
  requested_at: string;
  status: "waitlisted" | "invited" | "removed";
};

export function WaitlistReviewCard({ entry, decision, busy, error, onDecide }: {
  entry: Entry;
  decision?: WaitlistDecision;
  busy?: boolean;
  error?: string;
  onDecide?: (decision: WaitlistDecision) => void;
}) {
  const titles = {
    waitlisted: "Review access request",
    invited: "Access approved",
    removed: "Access declined",
  };
  const waiting = entry.status === "waitlisted";
  const StatusIcon = { waitlisted: ClockIcon, invited: CheckCircleIcon, removed: XCircleIcon }[entry.status];
  const instruction = {
    approve: "Approving gives this account access to the Refactra workspace.",
    decline: "Declining blocks this account from using the Refactra workspace.",
  };
  const joined = new Date(entry.requested_at).toLocaleDateString("en", {
    dateStyle: "medium", timeZone: "UTC",
  });
  return (
    <section className="waitlist-card">
      <StatusIcon size={24} aria-hidden="true" className="waitlist-icon" />
      <h1>{titles[entry.status]}</h1>
      <p><strong>@{entry.github_login}</strong> joined the waitlist on {joined}.</p>
      {waiting && <p>{decision ? instruction[decision] : "Approve access to the Refactra workspace or decline this request."}</p>}
      {waiting && <div className="mt-5 flex flex-wrap gap-2">
        {decision !== "decline" && (
          <button type="button" className="account-signin disabled:opacity-50" disabled={busy || !onDecide}
            onClick={() => onDecide?.("approve")}>Approve access</button>
        )}
        {decision !== "approve" && (
          <button type="button" className="button-secondary disabled:opacity-50" disabled={busy || !onDecide}
            onClick={() => onDecide?.("decline")}>Decline request</button>
        )}
        <Link className="button-secondary" href="/">Back to workspace</Link>
      </div>}
      {!waiting && <Link href="/">Back to workspace</Link>}
      {busy && <p role="status">Saving your decision…</p>}
      {error && <p role="alert" className="error-box">{error}</p>}
    </section>
  );
}

export function WaitlistReview({ userId, decision }: { userId: string; decision?: WaitlistDecision }) {
  const router = useRouter();
  const [entry, setEntry] = useState<Entry>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const endpoint = `waitlist/${userId}/review`;

  useEffect(() => {
    const abort = new AbortController();
    request<Entry>(endpoint, { signal: AbortSignal.any([abort.signal, AbortSignal.timeout(7000)]) })
      .then(setEntry)
      .catch((failure: unknown) => {
        if (abort.signal.aborted) return;
        if (failure instanceof ApiError && failure.code === "authentication_required") {
          router.replace(signInPath(window.location.pathname + window.location.search));
          return;
        }
        setError(failure instanceof ApiError ? failure.message : "Could not load the request. Reload to try again.");
      });
    return () => abort.abort();
  }, [endpoint, router]);

  async function decide(choice: WaitlistDecision) {
    if (!entry || busy) return;
    setBusy(true);
    setError("");
    try {
      setEntry(await request<Entry>(endpoint, {
        method: "POST",
        headers: { "X-Refactra-CSRF": "1" },
        body: JSON.stringify({ decision: choice, requested_at: entry.requested_at }),
      }));
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Could not confirm your decision. Reload to check its status.");
    } finally {
      setBusy(false);
    }
  }

  return entry
    ? <WaitlistReviewCard entry={entry} decision={decision} busy={busy} error={error} onDecide={decide} />
    : <section className="waitlist-card">
        <h1>Review access request</h1>
        {error ? <p role="alert">{error}</p> : <p role="status">Loading request…</p>}
      </section>;
}
