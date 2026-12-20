"use client";

import { AlertIcon, CheckCircleFillIcon } from "@primer/octicons-react";
import { useEffect, useState, type FormEvent } from "react";
import { AuthControls } from "@/components/auth-controls";
import { TopBar } from "@/components/top-bar";
import { Spinner } from "@/components/working";
import { accessNotice, request, type SessionStatus } from "@/lib/api";
import { forgetAll } from "@/lib/cache";

export function PrivacyPanel() {
  const [session, setSession] = useState<SessionStatus | null>(null);
  const [confirmation, setConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [deleted, setDeleted] = useState(false);
  const [error, setError] = useState("");
  // How long run content is kept, as this deployment is configured (GET /api/v1/capabilities).
  const [retentionDays, setRetentionDays] = useState<number | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    request<{ run_retention_days?: number }>("capabilities", { signal: controller.signal })
      .then((capabilities) => {
        if (typeof capabilities.run_retention_days === "number") setRetentionDays(capabilities.run_retention_days);
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, []);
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

  return <>
    <TopBar showNav={session?.authenticated === true && !accessNotice(session)} />
    <AuthControls session={session} onSessionChange={setSession} />
    <main className="privacy">
      <h1 className="page-title">Privacy and account data</h1>
      <section className="repository-card" aria-labelledby="stored-title">
        <h2 id="stored-title">What Refactra stores and shares</h2>
        <dl className="privacy-facts">
          <div>
            <dt>About you</dt>
            <dd>Your GitHub identity, access status and sessions. When configured, your GitHub access and refresh tokens, encrypted.</dd>
          </div>
          <div>
            <dt>For each run</dt>
            <dd>The repository and branch, task, selected source excerpts, plan, approvals, diff and validation results.
              {retentionDays !== null && ` Refactra deletes this content ${retentionDays} days after a run's last activity, keeping only the run's ID and model cost for the budget.`}</dd>
          </div>
          <div>
            <dt>Invitation email</dt>
            <dd>When invitation email is enabled, Refactra keeps your verified primary GitHub email while you wait or your invitation needs follow-up. The mail relay receives it to deliver your invitation after approval.</dd>
          </div>
          <div>
            <dt>Shared with GitHub</dt>
            <dd>Access checks, and the branches and draft pull requests you approve. Your profile picture in the header loads straight from GitHub, so GitHub sees your IP address when a page shows it, but not which page.</dd>
          </div>
          <div>
            <dt>Shared with OpenAI</dt>
            <dd>Task instructions and selected repository content, to generate plans and code changes.</dd>
          </div>
        </dl>
      </section>
      <section className="repository-card danger-zone" aria-labelledby="deletion">
        <h2 id="deletion"><AlertIcon size={16} aria-hidden="true" />Delete your Refactra account</h2>
        <p className="card-description">Deletion permanently clears your saved run content and invite or waitlist entry and signs you out on every device. If the owner removed your access, Refactra keeps only your numeric GitHub ID and that decision, so access stays removed. The worker removes prepared commits and staged assets from its artifact directory on its next cleanup. Refactra keeps run IDs and model usage records for its shared budget, with the account and repository fields cleared.</p>
        <p className="card-description">So the free allowance cannot be reset by deleting and signing in again, Refactra keeps this month’s run count and spending under a one-way fingerprint of your GitHub user ID, never your name or login, until the month ends.</p>
        <p className="card-description">GitHub keeps published branches, pull requests and your App installation. Signing in again later creates a fresh account. To remove Refactra from GitHub as well, <a className="text-link" href="https://github.com/settings/installations" target="_blank" rel="noopener noreferrer">uninstall the App</a> and <a className="text-link" href="https://github.com/settings/apps/authorizations" target="_blank" rel="noopener noreferrer">revoke its authorization</a>. Account deletion covers Refactra’s active storage. External provider records, operational logs and backups have separate retention.</p>
        {deleted ? <p className="saved-note" role="status"><CheckCircleFillIcon size={16} aria-hidden="true" className="pop" />Your Refactra account has been deleted.</p>
          : session?.authenticated ? (
            <form className="danger-form" onSubmit={deleteAccount}>
              <label htmlFor="confirm-login">Type your GitHub login ({session.user.login}) to confirm deletion</label>
              <input id="confirm-login" autoComplete="off" spellCheck={false} value={confirmation}
                disabled={busy} onChange={(event) => setConfirmation(event.target.value)} />
              <button type="submit" className="danger-button" disabled={!confirmed || busy}>
                {busy ? <><Spinner />Deleting account…</> : "Permanently delete my account"}
              </button>
              {error && <p className="error-box" role="alert">{error}</p>}
            </form>
          ) : session && <p className="repository-state">Sign in with GitHub above to delete your account.</p>}
      </section>
    </main>
  </>;
}
