"use client";

import { CheckCircleIcon, ClockIcon, XCircleIcon } from "@primer/octicons-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { ApiError, request } from "@/lib/api";
import { signInPath } from "@/lib/navigation";

export type WaitlistDecision = "approve" | "decline";

const invitationMessages = {
  disabled: { heading: "Invitation email disabled", message: "Set up email delivery to send invitations." },
  missing_email: {
    heading: "Verified email unavailable",
    message: "Ask the user to sign in again to provide their verified GitHub email address.",
  },
  pending: { message: "The invitation email has not been sent yet." },
  sending: { message: "Sending the invitation email. Refresh this page to check delivery." },
  sent: { message: "Invitation email sent." },
  failed: { heading: "Invitation email failed", message: "You can retry sending the sign-in email." },
  uncertain: {
    heading: "Email delivery unconfirmed",
    message: "Check the mail relay before contacting the user.",
  },
};

type Entry = {
  github_login: string;
  requested_at: string;
  status: "waitlisted" | "invited" | "removed";
  invitation_delivery?: keyof typeof invitationMessages | null;
  invitation_attempt?: number;
};

export function WaitlistReviewCard({ entry, decision, busy, error, onDecide, onRetry }: {
  entry: Entry;
  decision?: WaitlistDecision;
  busy?: boolean;
  error?: string;
  onDecide?: (decision: WaitlistDecision) => void;
  onRetry?: () => void;
}) {
  const titles = {
    waitlisted: "Review access request",
    invited: "Access approved",
    removed: "Access declined",
  };
  const waiting = entry.status === "waitlisted";
  const delivery = entry.status === "invited" ? entry.invitation_delivery : null;
  const notice: { heading?: string; message: string } | null = delivery ? invitationMessages[delivery] : null;
  const problem = notice?.heading;
  const StatusIcon = problem ? XCircleIcon
    : { waitlisted: ClockIcon, invited: CheckCircleIcon, removed: XCircleIcon }[entry.status];
  const instruction = {
    approve: "Approving gives this account access to the Refactra workspace.",
    decline: "Declining blocks this account from using the Refactra workspace.",
  };
  const joined = new Date(entry.requested_at).toLocaleDateString("en", {
    dateStyle: "medium", timeZone: "UTC",
  });
  return (
    <section className="waitlist-card">
      <StatusIcon size={24} aria-hidden="true" className={problem ? "waitlist-icon tone-danger" : "waitlist-icon"} />
      <h1 className={problem ? "tone-danger" : undefined}>{problem ?? titles[entry.status]}</h1>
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
      {problem && <p>Workspace access is approved.</p>}
      {notice && <p role={problem ? "alert" : "status"} className={problem ? "error-box" : undefined}>{notice.message}</p>}
      {!waiting && <div className="mt-5 flex flex-wrap items-center justify-center gap-3 text-[0.8125rem] sm:text-base">
        {(delivery === "pending" || delivery === "failed") && (
          <button type="button" className="account-signin min-h-11 disabled:opacity-50" disabled={busy || !onRetry}
            onClick={onRetry}>Retry invitation email</button>
        )}
        <Link className="inline-flex min-h-11 items-center" href="/">Back to workspace</Link>
      </div>}
      {busy && <p role="status">{waiting ? "Saving your decision…" : "Retrying invitation email…"}</p>}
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

  async function decide(choice: WaitlistDecision | "retry_email") {
    if (!entry || busy) return;
    setBusy(true);
    setError("");
    try {
      setEntry(await request<Entry>(endpoint, {
        method: "POST",
        headers: { "X-Refactra-CSRF": "1" },
        body: JSON.stringify({
          decision: choice, requested_at: entry.requested_at,
          invitation_attempt: choice === "retry_email" ? entry.invitation_attempt : undefined,
        }),
      }));
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Could not confirm your decision. Reload to check its status.");
    } finally {
      setBusy(false);
    }
  }

  return entry
    ? <WaitlistReviewCard entry={entry} decision={decision} busy={busy} error={error}
        onDecide={decide} onRetry={() => decide("retry_email")} />
    : <section className="waitlist-card">
        <h1>Review access request</h1>
        {error ? <p role="alert" className="error-box">{error}</p> : <p role="status">Loading request…</p>}
      </section>;
}
