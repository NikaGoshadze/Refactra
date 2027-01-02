# Refactra

Refactra helps you turn a small refactoring task into a GitHub draft pull request. You decide what to change and what gets published.

## How it works

1. **Sign in with GitHub.** Agree to the privacy and data terms first. Their link opens the text on the same page, and this browser remembers your agreement until the terms change. On phones, the sign-in card sits below the headline, followed by a two-row walkthrough. Drag the comparison left for the red before version or right for the green after version. If you haven't been invited yet, you'll see the waitlist.
2. **Choose a repository and branch.** If needed, install the Refactra GitHub App on a repository you can write to.
3. **Describe the change.** Say what to refactor and what behavior to preserve, then select **Generate plan**.
4. **Review the plan.** Check which files Refactra proposes to change and how it will verify the work. Request changes if needed, then approve the plan revision.
5. **Review the diff and checks.** Refactra prepares the change and runs applicable checks in isolation. Review the affected files and any warnings before deciding whether to publish. If a change rewords or deletes text that was already in a Python file, such as a message, a prompt or a comment, Refactra lists it before you approve and in the pull request.
6. **Approve publication.** Refactra pushes a new branch and opens a draft pull request for your normal GitHub review and merge process.

The plan, the result and the pull request each have their own section. The one waiting for you opens by itself, and a closed section still shows where it stands, including checks that failed or could not run. Changes you ask for stay listed at the top of the plan.

You can return to the run and pick up where you left off from **History**. If your sign-in ends while a page is open, what you typed stays there while you sign in again in a new tab.

## Run locally

Install Docker Desktop with Linux containers, then run from the repository root:

```powershell
.\scripts\start-local.ps1
```

Open <http://localhost:3000>. The mock run is at <http://localhost:3000/dev/mock-run>; API documentation is at <http://localhost:8000/docs>.

Default development credentials and ports are in [.env.example](.env.example). Copying it to `.env` is optional for Docker Compose.

```powershell
docker compose ps
docker compose logs --tail 50 api worker
docker compose down
```

The PostgreSQL volume survives `docker compose down`. Removing it deletes local runs. The mock stack needs no GitHub credentials or model keys. It is for local development only and listens on loopback; do not expose it publicly.

## GitHub sign-in

Create a local `.env` and OAuth secrets:

```powershell
python scripts/prepare-local-env.py
```

Register a GitHub App with:

| Setting | Development value |
|---|---|
| Homepage URL | Your Refactra repository URL |
| Callback URL | `http://localhost:3000/api/v1/auth/github/callback` |
| Repository permissions | Contents: read/write; Pull requests: read/write; Metadata: read-only |
| Webhooks | Disabled locally |

Add the App Client ID and client secret to `.env`:

```dotenv
REFACTRA_GITHUB_CLIENT_ID=your-app-client-id
REFACTRA_GITHUB_CLIENT_SECRET=your-client-secret
REFACTRA_GITHUB_CALLBACK_URL=http://localhost:3000/api/v1/auth/github/callback
```

Optional settings in [.env.example](.env.example) include repository access allowlists, token encryption, model providers, usage limits, and run retention.

Use `localhost`, not `127.0.0.1`, consistently so browser cookies use the same origin. Restart the stack after changing `.env`:

```powershell
.\scripts\start-local.ps1
```

Automated tests simulate GitHub responses. Verify real sign-in manually once: authorize the App, reload, sign out, and confirm the session is removed.

### Privacy and account deletion

The Privacy page describes stored data and sharing. Signing in requires agreeing to the same text on the sign-in page. The agreement is kept in the `refactra_agreed` cookie, not on the server. When the meaning of the text changes, update `PRIVACY_VERSION` in `apps/web/src/components/privacy-text.tsx` so everyone is asked again. Account deletion clears saved run content, queued work, sessions, GitHub tokens, and invite or waitlist entries. For accounts previously removed by an owner, Refactra keeps a minimal access record to enforce that decision. Existing GitHub branches, pull requests, and App installations are managed separately on GitHub.

### Waitlist invitation email

The owner approves access on the waitlist review page. When email is configured, approval sends a branded Refactra invitation to the account's verified primary GitHub email. The invitation explains how to sign in with the same GitHub account and choose a repository. It includes a responsive HTML card and a plain-text version. Declining or reopening a review does not send mail. Use **Retry invitation email** on that review if delivery failed. When a relay may already have accepted a message, Refactra shows that delivery could not be confirmed and prevents a duplicate send. The `refactra.access` CLI still supports granting access manually.

Set `REFACTRA_INVITATION_FROM` to the sender address and `REFACTRA_INVITATION_SMTP_URL` in the API environment. Use `smtps://` for implicit TLS or `smtp://` for STARTTLS. Plain SMTP is accepted only on loopback without credentials, for example `smtp://127.0.0.1:1025` for a local capture inbox with the API running on the host. The sign-in link uses the origin of `REFACTRA_GITHUB_CALLBACK_URL`. Leave the SMTP URL empty to disable sending. The GitHub App needs read-only **Email addresses** user permission. Existing waitlisted users can sign in again to supply their verified address after email is enabled.

Run IDs and usage records remain to enforce shared budgets after deletion. Runs and cost records are pruned according to `REFACTRA_RUN_RETENTION_DAYS` and `REFACTRA_COST_RETENTION_MONTHS`.

## Protected repository workflow

For live repository operations, install the GitHub App on a test repository and download its PEM:

```text
.runtime/secrets/github-app.pem
```

Grant Contents and Pull requests read/write access. Set `REFACTRA_ALLOWED_GITHUB_USER_IDS` in `.env` to your numeric GitHub user ID. Keep the token encryption key generated by the local setup script so the workspace can list repositories. Set `REFACTRA_GITHUB_APP_SLUG` to show the **Install on GitHub** link. Start the protected stack:

```powershell
docker compose stop worker
$env:REFACTRA_ENABLE_REPOSITORY_ANALYSIS = 'true'
.\scripts\start-local.ps1 -RepositoryApi
```

Set `REFACTRA_OPENAI_API_KEY` in `.env` and install Python 3.12 and uv. A separate host worker processes the [repository workflow](#how-it-works):

```powershell
$env:REFACTRA_GITHUB_PRIVATE_KEY_PATH = (Resolve-Path '.runtime/secrets/github-app.pem').Path
$artifacts = (New-Item -ItemType Directory -Path '.runtime/candidate-artifacts' -Force).FullName
.\scripts\run-worker.ps1 --repository-workflow --candidate-artifacts $artifacts
```

Add `--candidate-source ../your-repository` to read from a trusted local clone.

Refactra pins the branch commit, validates approved file actions, prepares the patch, runs repository checks in the sandbox, and records the exact commit and PR target. It rechecks GitHub access before accepting a task or approval and before publishing to GitHub.

## Repository policy and sandbox

- Repository submissions require an active session, Refactra access, and current GitHub write access to a repository covered by the App installation.
- Source archives are bounded and policy-checked before model input. The pinned commit may take at most 50 MB in Git, including files that `export-ignore` keeps out of GitHub's zip download.
- Installing the packages in `requirements.lock` for the tests may take at most 1.5 GB and 60,000 files.
- Sensitive paths and content that matches known secret patterns are excluded from model context.
- Plans cannot edit CI, build, package, environment, or dot-directory files.
- Candidate diffs are limited and must match the approved plan.
- Validation executes untrusted repository tests with no network, read-only root filesystem, dropped capabilities, resource limits, and gVisor in production.
- The built-in patch or asset check must pass. When a repository check runs and fails, Refactra tries once to fix its change, even if the plan marks that check as optional. If the check still fails, the failure is shown before you approve. The draft lists the saved result of every check and the criteria that no passing check covers, so its text never claims a check that did not run. The pytest and Flask checks are always required. If a required check could not run, publication requires a waiver with a reason for that check on the exact result revision.
- Publishing refuses to proceed if the pinned base branch has moved.
- A run keeps at most 50 plan revisions and accepts 10 requested plan updates. Updates, like new runs, stop once the monthly model budget is used up.
- A user can stay signed in on 10 devices or browsers at once. Signing in on another one ends the oldest session.
- Requests are limited per session and, behind Caddy, per visitor address. A limited request answers 429 with the time to wait.

Production requires `REFACTRA_VALIDATION_RUNTIME=runsc`, secure secrets, public HTTPS URLs, a private key, allowlisted users, and a configured GitHub App webhook.

## Worker supervision

The API exposes worker health:

```text
GET /health/worker
```

It reports heartbeat age, pending work, and stalls without exposing run IDs. These commands manage the local Compose worker:

```powershell
docker compose stop worker
docker compose start worker
docker compose logs --tail 50 worker
```

The host worker restarts after recoverable failures, including a Docker that does not answer yet. An invalid setting or a missing sandbox runtime stops it. Database failures stop the process, and interrupted commands are claimed with leases and recovered or failed after repeated attempts.

The worker takes the command that has waited longest, whatever its stage, so the number of runs ahead shown on the site matches its order. Its heartbeat stays fresh during a job for up to 30 minutes. After that it counts as stuck.

## Checks

Backend:

```powershell
docker compose --profile test run --build --rm test
docker compose run --rm api uv run --no-sync ruff check .
docker compose run --rm api uv run --no-sync ruff format --check .
```

Frontend (Node.js 24 and the [local mock stack](#run-locally) for the smoke tests):

```powershell
npm ci
npm run lint
npm run build
npm run typecheck
npx playwright install chromium
npm run test:e2e
```

Backend integration tests use disposable PostgreSQL schemas. Browser tests use the local Compose stack or an isolated Next.js proxy fixture. Set `REFACTRA_TEST_DATABASE_URL` for backend database tests.

The on-demand live workflow test costs model tokens and creates a draft pull request:

```powershell
.\scripts\run-live-e2e.ps1
.\scripts\run-live-e2e.ps1 -KeepPullRequest
.\scripts\run-live-e2e.ps1 -Task '...' -Repository owner/name -BaseCommit 'commit-sha'
```

It is never part of normal CI or `npm run test:e2e`.

### Dependabot updates

Dependabot can merge a stable patch to FastAPI, pytest, or Ruff after full PR CI passes against current `main`. The update must change only that package and its release artifacts in `services/backend/uv.lock`. Other updates stay in the PR queue for review. Add a custom label such as `hold` to keep an eligible PR open for manual review. GitHub runs main CI after an automated merge so the release images are published.

## Development

Backend development outside Docker requires Python 3.12 and uv:

```powershell
cd services/backend
uv sync --frozen
$env:REFACTRA_DATABASE_URL = 'postgresql+psycopg://refactra:refactra_local@localhost:5433/refactra'
$env:REFACTRA_ENABLE_MOCK = 'true'
uv run alembic upgrade head
uv run uvicorn refactra.api:app --reload
```

Run the worker in another terminal:

```powershell
cd services/backend
uv run python -m refactra.worker
```

Host Python commands do not load the root `.env` automatically.

## Deployment

The deployment runs PostgreSQL, the API, Next.js, and Caddy in Docker. The worker runs on the host so it can use Docker and gVisor.

See [deploy/README.md](deploy/README.md) for server setup, GitHub App production settings, database roles, HTTPS, backups, monitoring, updates, and rollback.

To update production, check out the intended release commit and run the deploy script. Compose applies migrations before starting the API:

```bash
cd /opt/refactra
sudo deploy/deploy.sh
```

## Repository layout

- `apps/web`: Next.js UI and API proxy.
- `services/backend`: FastAPI, worker, migrations, and backend tests.
- `tests/e2e`: Playwright browser and proxy tests.
- `tests/e2e-live`: opt-in live GitHub workflow test.
- `docs/diagrams`: architecture diagrams and source links.

## Diagrams

- [Architecture diagrams and editable source links](docs/diagrams/README.md)
