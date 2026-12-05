# Refactra

Refactra turns a repository refactoring request into a reviewed patch and a GitHub draft pull request. It uses Next.js, FastAPI, PostgreSQL, and a separate worker. Users approve the plan and publication; repository tests run in an isolated container.

## Demo

A verified run extracted `summary_lines` from the AI-Hub pizza chatbot and preserved its Georgian output. The worker completed the queued workflow, offline tests passed, and the draft [pull request #4](https://github.com/NikaGoshadze/AI-Hub/pull/4) was published and merged.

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

The Privacy page describes stored data and GitHub/OpenAI sharing. Account deletion removes runs and user content, queued work, sessions, GitHub tokens, and waitlist entries. Existing GitHub branches, pull requests, and App installations remain managed separately on GitHub.

Run IDs and usage records remain to enforce shared budgets after deletion. Runs and cost records are pruned according to `REFACTRA_RUN_RETENTION_DAYS` and `REFACTRA_COST_RETENTION_MONTHS`.

## Protected repository workflow

For live repository operations, install the GitHub App on a test repository and download its PEM:

```text
.runtime/secrets/github-app.pem
```

Grant Contents and Pull requests read/write access. Add the App configuration and allowlisted GitHub user IDs to `.env`, then start the protected stack:

```powershell
docker compose stop worker
$env:REFACTRA_ENABLE_REPOSITORY_ANALYSIS = 'true'
.\scripts\start-local.ps1 -RepositoryApi
```

Set `REFACTRA_OPENAI_API_KEY` for OpenAI analysis. A separate host worker processes the repository workflow:

```powershell
$env:REFACTRA_GITHUB_PRIVATE_KEY_PATH = (Resolve-Path '.runtime/secrets/github-app.pem').Path
$artifacts = (New-Item -ItemType Directory -Path '.runtime/demo-artifacts' -Force).FullName
.\scripts\run-worker.ps1 --repository-workflow --candidate-artifacts $artifacts
```

Add `--candidate-source ../AI-Hub` to read from a trusted local clone.

The browser workflow is:

1. Sign in and select a repository.
2. Select the base branch and enter a small refactoring task.
3. Review the generated plan and approve it.
4. Review the candidate diff and validation output.
5. Approve publication and open the draft pull request.

Refactra pins the branch commit, validates approved file actions, prepares the patch, runs repository checks in the sandbox, and records the exact commit and PR target. It rechecks GitHub access before each protected operation.

## Repository policy and sandbox

- Repository submissions require an active session and current GitHub write access.
- Source archives are bounded and policy-checked before model input.
- Credentials and sensitive files are withheld from model context.
- Plans cannot edit CI, build, package, environment, or dot-directory files.
- Candidate diffs are limited and must match the approved plan.
- Validation executes untrusted repository tests with no network, read-only root filesystem, dropped capabilities, resource limits, and gVisor in production.
- A failed or unavailable required check blocks publication unless its exact result revision is waived with a reason.
- Publishing refuses to proceed if the pinned base branch has moved.

Production requires `REFACTRA_VALIDATION_RUNTIME=runsc`, secure secrets, public HTTPS URLs, a private key, allowlisted users, and a configured GitHub App webhook.

## Worker supervision

The API exposes worker health:

```text
GET /health/worker
```

It reports heartbeat age, pending work, and stalls without exposing run IDs.

```powershell
docker compose stop worker
docker compose start worker
docker compose logs --tail 50 worker
```

The host worker restarts after recoverable failures. Database failures stop the process, and interrupted commands are claimed with leases and recovered or failed after repeated attempts.

## Checks

Backend:

```powershell
docker compose --profile test run --build --rm test
docker compose run --rm api uv run --no-sync ruff check .
docker compose run --rm api uv run --no-sync ruff format --check .
```

Frontend:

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
.\scripts\run-live-e2e.ps1 -Task '...' -Repository owner/name
```

It is never part of normal CI or `npm run test:e2e`.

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

Before updating production, apply the migration and run the deploy script:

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
