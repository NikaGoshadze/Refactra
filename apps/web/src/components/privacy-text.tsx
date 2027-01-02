/** Which version of this text people agree to. Change it when the meaning below changes, so everyone is asked again. */
export const PRIVACY_VERSION = "2026-12-23";
/** Remembers the agreement in this browser. Its value is the version that was agreed to. */
export const AGREED_COOKIE = "refactra_agreed";

/** Where people can write to the owner. */
export function ContactLink() {
  return <a className="text-link" href="mailto:support@refactra.dev">support@refactra.dev</a>;
}

/** `retentionDays` is how long run content is kept, as this deployment is configured; null when unknown. */
export function PrivacyFacts({ retentionDays }: { retentionDays: number | null }) {
  return (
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
      <div>
        <dt>Contact</dt>
        <dd>For questions about your data, or to report a problem, write to <ContactLink />.</dd>
      </div>
    </dl>
  );
}

export function DeletionFacts() {
  return <>
    <p className="card-description">Deletion permanently clears your saved run content and invite or waitlist entry and signs you out on every device. If the owner removed your access, Refactra keeps only your numeric GitHub ID and that decision, so access stays removed. The worker removes prepared commits and staged assets from its artifact directory on its next cleanup. Refactra keeps run IDs and model usage records for its shared budget, with the account and repository fields cleared.</p>
    <p className="card-description">So the free allowance cannot be reset by deleting and signing in again, Refactra keeps this month’s run count and spending under a one-way fingerprint of your GitHub user ID, never your name or login, until the month ends.</p>
    <p className="card-description">GitHub keeps published branches, pull requests and your App installation. Signing in again later creates a fresh account. To remove Refactra from GitHub as well, <a className="text-link" href="https://github.com/settings/installations" target="_blank" rel="noopener noreferrer">uninstall the App</a> and <a className="text-link" href="https://github.com/settings/apps/authorizations" target="_blank" rel="noopener noreferrer">revoke its authorization</a>. Account deletion covers Refactra’s active storage. External provider records, operational logs and backups have separate retention.</p>
  </>;
}
