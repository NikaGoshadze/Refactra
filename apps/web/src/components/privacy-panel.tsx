"use client";

import { AlertIcon, CheckCircleFillIcon } from "@primer/octicons-react";
import { useState, type FormEvent } from "react";
import { DeletionFacts, PrivacyFacts } from "@/components/privacy-text";
import { useSession } from "@/components/site-shell";
import { Spinner } from "@/components/working";
import { request } from "@/lib/api";
import { forgetAll } from "@/lib/cache";

export function PrivacyPanel({ retentionDays }: { retentionDays: number | null }) {
  const { session, setSession, pending } = useSession();
  const [confirmation, setConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [deleted, setDeleted] = useState(false);
  const [error, setError] = useState("");
  const confirmed = session?.authenticated && confirmation.trim().toLowerCase() === session.user.login.toLowerCase();

  async function deleteAccount(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!confirmed || busy) return;
    setBusy(true);
    setError("");
    try {
      await request("account/delete", {
        method: "POST", headers: { "X-Refactra-CSRF": "1" },
        body: JSON.stringify({ confirm_login: confirmation }),
        signal: AbortSignal.timeout(60000),
      });
      forgetAll();
      setSession({ authenticated: false, user: null });
      setConfirmation("");
      setDeleted(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not delete your account. Please try again.");
    } finally { setBusy(false); }
  }

  return (
    <main className="privacy">
      <h1 className="page-title">Privacy and account data</h1>
      <section className="repository-card" aria-labelledby="stored-title">
        <h2 id="stored-title">What Refactra stores and shares</h2>
        <PrivacyFacts retentionDays={retentionDays} />
      </section>
      <section className="repository-card danger-zone" aria-labelledby="deletion">
        <h2 id="deletion"><AlertIcon size={16} aria-hidden="true" />Delete your Refactra account</h2>
        <DeletionFacts />
        {deleted ? <p className="saved-note" role="status"><CheckCircleFillIcon size={16} aria-hidden="true" className="pop" />Your Refactra account has been deleted.</p>
          : pending || session?.authenticated ? (
            <form className="danger-form" onSubmit={deleteAccount}>
              <label htmlFor="confirm-login">Type your GitHub login {session?.authenticated && `(${session.user.login}) `}to confirm deletion</label>
              <input id="confirm-login" autoComplete="off" spellCheck={false} value={confirmation}
                disabled={pending || busy} onChange={(event) => setConfirmation(event.target.value)} />
              <button type="submit" className="danger-button" disabled={!confirmed || busy}>
                {busy ? <><Spinner />Deleting account…</> : "Permanently delete my account"}
              </button>
              {error && <p className="error-box" role="alert">{error}</p>}
            </form>
          ) : <p className="repository-state">Sign in above to delete your account.</p>}
      </section>
    </main>
  );
}
