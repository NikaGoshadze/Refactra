# Refactra

Refactra turns a repository refactoring request into a tested patch and a GitHub draft pull request. You approve the plan and then review the diff before approving publication.

Next.js and FastAPI handle the browser and API. PostgreSQL stores the run, plan revisions, approvals, and validation results so a separate worker can resume queued work.

## Demo

In the verified AI-Hub run, Refactra extracted the pizza chatbot's summary formatter while preserving its Georgian output. The worker completed all six queued steps on their first attempt, three offline pytest tests passed, and the browser showed the draft link after publication approval. The PR was subsequently merged. [AI-Hub demo PR #4](https://github.com/NikaGoshadze/AI-Hub/pull/4)

To run your own demo, follow the [local workflow setup](#run-the-full-repository-workflow-locally).

## Run locally

Install Docker Desktop with Linux containers (WSL2 on Windows), then run from the repository root:

```powershell
.\scripts\start-local.ps1
```

Open [the local workspace](http://localhost:3000). Without a session you land on **/sign-in**, which shows a real change from a Refactra run next to the GitHub-only sign-in card. After signing in you return to the page you first asked for; only paths inside Refactra are accepted as that return address. The development-only mock run, which needs no GitHub sign-in, is at [/dev/mock-run](http://localhost:3000/dev/mock-run). The [API docs](http://localhost:8000/docs) and [readiness endpoint](http://localhost:8000/health/ready) are available separately.

Compose waits for PostgreSQL, applies Alembic migrations, then starts the API and worker. Default development credentials and ports are in [.env.example](.env.example); copying it to `.env` is optional for Compose. These credentials and this unauthenticated mock stack are for local development only. Published ports bind to loopback; do not expose this build as the public demo.

Run the same script after changing code or switching branches. It builds the web image, replaces the web container, and checks that the running image matches the build and can reach the API. A Docker Desktop restart reuses the existing container. A build on its own updates the image. Both steps are needed to serve changed web code. [Docker Compose startup](https://docs.docker.com/reference/cli/docker/compose/up/), [Docker Compose restart](https://docs.docker.com/reference/cli/docker/compose/restart/)

```powershell
docker compose ps
docker compose logs --tail 50 api worker
docker compose down
```

The named PostgreSQL volume survives `down`. Removing that volume deletes local runs. No GitHub credentials, model keys or paid services are needed.

## Optional local GitHub sign-in

### Privacy and account deletion

Open **Privacy** in the navigation to see what Refactra stores and shares with GitHub and OpenAI. To delete your account, sign in, type your GitHub login, and select **Permanently delete my account**. This also works for waitlisted users. If a worker is processing one of your runs, wait for it to finish and retry.

Deletion clears saved run content, queued work, sessions, stored GitHub tokens and the database invite or waitlist entry. A user the owner removed keeps a `removed` row with only the numeric GitHub ID (the login becomes `deleted`), so deleting the account and signing in again doesn't put them back on the waitlist; `python -m refactra.access invite <id>` still restores them. Run IDs and model usage records remain for the shared budget with the owner and repository fields cleared. So deleting and signing in again cannot reset the limits, today's run count and this month's cost move to `deleted_usage` (migration `0023_deleted_usage`) under an HMAC fingerprint of the GitHub user ID, keyed by `REFACTRA_USAGE_SECRET` (falling back to `REFACTRA_OAUTH_STATE_SECRET` in development; production requires its own, so rotating the sign-in secret never resets usage); they count toward that user's limits until the month ends, and older rows are dropped. Workers clean prepared commits and staged assets in their configured artifact directory after deletion, on startup and during polling. They also remove any prepared commit or staged asset not touched for `REFACTRA_ARTIFACT_RETENTION_DAYS` days (default 14), checked hourly; publishing rebuilds a missing commit from the saved diff and the pinned base on GitHub, and verifies its SHA, so this only frees disk space. Runs expire on their own as well. Once a day the worker clears runs with no activity (no new event) for `REFACTRA_RUN_RETENTION_DAYS` days (default 90, at least 32). It clears them the same way as account deletion: content, owner and repository go, and the run ID and model cost records stay. Runs with queued or running work are skipped. The minimum keeps expiry outside the day and month the usage limits count. `GET /api/v1/capabilities` reports the period as `run_retention_days`, and the privacy page states it. The privacy page also says that the header's profile picture loads straight from GitHub, so GitHub sees the viewer's IP address; the image is requested with `referrerpolicy="no-referrer"`, so GitHub isn't told which page shows it. Retire any offline artifact copies, logs and backups according to their retention policy. Existing GitHub branches, pull requests, grants and installations are managed separately on GitHub.

The worker also prunes the cost ledger daily. Set `REFACTRA_COST_RETENTION_MONTHS` to the number of complete UTC budget months to keep, in addition to the current month. The default is 12 and the minimum is 2. The worker removes older costs after a run has been cleared by account deletion or run retention. When a cleared run has no costs left, the worker removes its remaining database rows. The API and worker reject an invalid setting at startup.

### Configure sign-in

GitHub sign-in establishes the identity used for protected repository access and approvals. The local mock queue is available without signing in.

Create your local configuration from the repository root with Python 3.12:

```powershell
python scripts/prepare-local-env.py
```

This creates an ignored `.env` with a random OAuth-cookie signing key. It never prints that key and leaves an existing `.env` untouched. Keep real secrets in `.env`; `.env.example` contains blank placeholders only. If `.env` already exists, add missing keys from the example and retain your existing signing key.

Register a development **GitHub App** under **Settings → Developer settings → GitHub Apps → New GitHub App**. Use a unique name, such as `Refactra-dev-<short-suffix>`, and these settings:

| Setting | Local value |
|---|---|
| Homepage URL | Your Refactra repository URL |
| Callback URL | `http://localhost:3000/api/v1/auth/github/callback` |
| Expire user authorization tokens | Enabled |
| Request user authorization during installation | Disabled; use our sign-in link to initiate it |
| Device Flow / Setup URL | Disabled / empty |
| Webhook Active | Disabled locally, because GitHub can't reach localhost; production turns it on ([deploy guide](deploy/README.md#3-github-app-for-production)) |
| Repository permissions | Contents and Pull requests: Read and write. Metadata: Read-only. Everything else: No access |
| Installation availability | Only on this account for the owner's initial development App |

These settings follow [GitHub's registration instructions](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app). [User authorization does not require installation](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-with-a-github-app-on-behalf-of-a-user). This identity-only flow uses the Client ID and client secret; no App private key is needed.

Copy the App's **Client ID**, generate a **client secret**, and edit `.env` locally:

```dotenv
REFACTRA_GITHUB_CLIENT_ID=your-app-client-id
REFACTRA_GITHUB_CLIENT_SECRET=your-client-secret
REFACTRA_GITHUB_CALLBACK_URL=http://localhost:3000/api/v1/auth/github/callback
```

Retain the generated `REFACTRA_OAUTH_STATE_SECRET`. The Client ID differs from the App ID; the client secret is required for the server's authorization-code exchange. See [GitHub's user access-token flow](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-user-access-token-for-a-github-app). Compose supplies the OAuth client secret and signing key only to the API service; other services do not receive these secrets. The optional repository check also uses the public Client ID.

When `REFACTRA_TOKEN_ENCRYPTION_KEY` is set, sign-in also keeps the user's GitHub token so Refactra can later list the repositories that user can reach. `prepare-local-env.py` generates this key for a new `.env`; for an existing `.env`, add 32 random bytes in URL-safe base64, such as the output of `python -c "import secrets; print(secrets.token_urlsafe(32))"`. The token is encrypted with AES-GCM and tied to its session, so a copied value is useless elsewhere. It is never sent to the browser and is wiped at logout. It is refreshed shortly before it expires, and if GitHub refuses the refresh, the user signs in again. Changing the key makes stored tokens unreadable, so users must sign in again. Without the key, sign-in still works but no token is kept. Sessions last 8 hours. Once a session has been expired or signed out for an hour, the worker deletes it, with its stored tokens, in an hourly cleanup.

Start or recreate the stack after editing `.env`:

```powershell
.\scripts\start-local.ps1
```

Use **http://localhost:3000** consistently. Opening `127.0.0.1` instead changes the browser origin and cookie host. If you change the web port, update both the local callback setting and the GitHub App callback to match. HTTPS callbacks automatically use Secure cookies; HTTP is supported only for loopback development.

Manual verification after credentials are configured:

1. Click **Sign in with GitHub**, authorize your development App, and confirm the page displays your GitHub login.
2. Reload and confirm the signed-in state persists. `/api/v1/auth/session` should return your identity through the web origin.
3. Open the avatar menu in the top bar, click **Sign out**, reload, and confirm anonymous status remains. Session cookies are HttpOnly and are not available through JavaScript.
4. Try declining authorization; no new session should be created. Backend auth access logs must show redacted query values rather than authorization codes/state.

Automated tests use simulated GitHub responses. A real GitHub round trip is a separate manual check; do not claim it passed until observed. Avoid posting `.env`, client secrets, cookie values or unredacted configuration output in issues/logs. Authentication does not enable live runs or authorize repository actions.

## Optional read-only GitHub repository check

This operator-only command verifies the App installation against one repository. It reads repository metadata; it does not retrieve source, authorize browser users or enable live runs.

1. In your GitHub App's **Permissions & events**, make sure **Repository permissions → Contents** is at least **Read-only**. This check only reads; the full workflow needs the read and write permissions in the table above.
2. Under **Install App**, install it on your account with **Only select repositories**, choosing the one test repository. If already installed, update its selected repositories and accept the changed permission when GitHub prompts. See [GitHub's installation instructions](https://docs.github.com/en/apps/using-github-apps/installing-your-own-github-app).
3. In the App's **Credentials → Key pairs → New key** (or **General → Private keys** in the older layout), download the PEM. Save it locally as `.runtime/secrets/github-app.pem`, creating that directory if needed. Use the downloaded file, not its SHA fingerprint or the OAuth client secret. Keep the file out of chat and Git. See [GitHub's private-key instructions](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/managing-private-keys-for-github-apps).
No repository or installation ID is configured: users pick repositories in the workspace, and Refactra asks GitHub which installation of the App covers each one. To check one repository from the command line, pass its numeric `id` from GitHub's API (`NikaGoshadze/AI-Hub` is `1001132861`):

```powershell
docker compose --profile github-check run --build --rm --no-deps github-check 1001132861
```

The optional profile mounts the PEM read-only into that one-off container. The default stack starts without a PEM; a missing PEM causes the check to fail without creating a directory in its place. The file stays outside Docker build contexts. The web app and worker do not receive it; the API receives it only with the separate override below. On Linux hosts, allow container user UID 10001 to read the key without making it publicly readable; Docker Desktop uses the Windows file-sharing permissions.

Success prints only the repository name/ID, its installation ID, `read-only` access and token expiry. A repository without the App installed is reported as such. The client requests Contents/Metadata read access for exactly that repository ID and checks the returned scope/expiry before use. No JWT, installation token or private key is printed or persisted. The token expires automatically; see [GitHub's scoped-token flow](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app).

This diagnostic uses operator-supplied IDs. An API for browser users must independently check the user's session, invitation and repository permissions before using the App client. Automated checks simulate GitHub; record a live check separately after completing installation/key setup.

## Repository access policy foundation

The backend has a local eligibility policy for future repository endpoints. It resolves an active, unexpired, non-revoked Refactra session, and checks the user's numeric GitHub ID against `REFACTRA_ALLOWED_GITHUB_USER_IDS` (the invite list). Any repository is then allowed if the App is installed on it and the user currently has write access. Refactra asks GitHub which App installation covers the repository. Picking a repository and submitting a run may reuse that lookup for up to five minutes, and reuse a read token with more than ten minutes left. Both calls use the App's own credentials, so every user counts against the same GitHub rate limit. The user's write permission is still checked on GitHub every time. If GitHub refuses a reused answer, Refactra asks again before replying, so a removed App or a moved repository is reported correctly. Run routes always ask afresh. Each queued run is also rechecked: if the App was removed from the repository, or the repository moved to another installation, the run stops. A missing invite list denies everyone; malformed settings are rejected. Usernames are display data, not allowlist entries.

`REFACTRA_ALLOWED_GITHUB_USER_IDS` accepts comma-separated numeric IDs, for example `12345,67890`. Keep real local choices in ignored `.env`; an empty value allows nobody. This is an operator-managed tester list, with no invitation UI or extra database table.

The separate GitHub permission checker mints a repository-scoped read token, confirms repository identity, resolves the user's current login by numeric ID, and checks that same user's current base permission. It requires `write` or `admin`; GitHub maps maintain roles to the `write` base permission. A role name alone does not grant access. Every call rechecks GitHub; missing access is denied and unverifiable responses fail closed. See [GitHub's permission endpoint](https://docs.github.com/en/rest/collaborators/collaborators#get-repository-permissions-for-a-user).

`GET /api/v1/repositories/{repository_id}` now applies the local policy before loading App credentials or calling GitHub, checks current write permission, and returns only `repository_id`, `full_name`, `default_branch` and `access: "read-only"`. Metadata and handled access-error responses use `Cache-Control: no-store`. It returns 401 for missing/inactive sessions, 403 for local/GitHub access denial, 503 for unavailable configuration and 502 when GitHub results cannot be verified. Credentials and upstream error bodies are not returned.

Runtime settings are `REFACTRA_ALLOWED_GITHUB_USER_IDS`, `REFACTRA_GITHUB_CLIENT_ID` and a readable `REFACTRA_GITHUB_PRIVATE_KEY_PATH`. A repository without the App installed returns 403 `app_not_installed`. The response also lists the repository's branch names, 100 per page for up to 10 pages; `branches_truncated` says when the list stopped at that cap. The default Compose API does not receive the repository settings or key mount; enable the optional override below for local use. The web proxy exposes this endpoint as GET-only for positive decimal repository IDs. Endpoint tests use PostgreSQL sessions and simulated GitHub responses.

The workspace shows four steps (Repository, Task, Plan, Draft PR) above a repository list like GitHub's. After sign-in it loads `GET /api/v1/user/repositories`: one search box (press `/` to focus it), one row per repository with its visibility and default branch, and read-only repositories greyed out. Arrow keys move between rows. It links to the App's install page and to each installation's settings, and a user with no usable repository sees a single **Install on GitHub** card. Choosing a repository calls `GET /api/v1/repositories/{id}`, which rechecks the installation and write access and returns the branches; the list then collapses to the chosen repository with a **Change** button. The task form offers the branches (default first, or a text box when the list was cut short), example tasks, a **What Refactra can work with** note (the size limits, missing submodules and Git LFS files, and the offline Python 3.12 and TypeScript checks) and a **Generate plan** button. A sidebar lists the three most recent runs and the remaining allowance, with when the limits reset in the viewer's own time (the daily limit resets at midnight UTC, which is 04:00 in Tbilisi). The repository list, the access result per repository, the sidebar and the session are kept in the tab's memory, so returning to the workspace shows them at once while a fresh copy loads quietly. That memory is per user, never written to storage, and cleared on sign-out and account deletion. An access result shows at once only for five minutes; after that, or when the quiet recheck is refused (for example, access was revoked on GitHub), the repository is checked again before the form appears. Renaming a run clears the remembered recent runs, so the sidebar never shows the old title. The server still checks access on every submission. Long waits show their progress: a working indicator with a clock while the plan is prepared, and the worker's stages as a live list while the change is generated, checked and published. While a run waits for the worker, it also says how many runs are ahead of it: runs being worked on now plus runs queued earlier. `GET /api/v1/runs/{run_id}` and the candidate progress (`?progress=true`) report this as `runs_ahead`, or `null` when nothing of the run is queued. The worker takes runs in order of submission, so the number is a fair estimate of the wait. The page keeps checking for as long as the work takes, slowing to every 15 seconds while nothing changes. A hidden tab makes no checks and catches up as soon as it's shown again.

`GET /api/v1/user/repositories` lists the signed-in user's repositories for the upcoming repository picker. Using the user's stored GitHub token, it returns the user's App installations with their GitHub settings links and every repository in them. Each repository includes `writable`, because publishing needs write access. Set `REFACTRA_GITHUB_APP_SLUG` (the name in `https://github.com/apps/<slug>`) to also return the App's install link. Only users on `REFACTRA_ALLOWED_GITHUB_USER_IDS` get the list. It is capped at 20 installations and 1,000 repositories per installation, and `truncated` says when a cap applied. If GitHub rejects the stored token, the response asks the user to sign in again. The list only populates the picker: each run still checks the repository and the user's write access.

`GET /api/v1/runs` returns the signed-in user's own repository runs for the **History** page (`/history`, linked from the top bar), newest first. Each entry includes:
- the repository name (stored when the run is created; older runs show the repository ID);
- a task summary, base branch and commit;
- a stage, one of `analyzing`, `plan_ready`, `generating`, `ready_to_publish`, `publishing`, `published` or `failed`, with the reason for a failure;
- the number of plan revisions and the draft PR link;
- the model cost, from settled usage or the reserved maximum while unsettled;
- the start and last-activity times.

Each History entry links to its run page, `/runs/<id>`. The page loads `GET /api/v1/runs/{id}/timeline`, which applies the same access recheck as the other run reads. It returns the run's summary, its full task and a plain-language timeline of what happened:
- run started, snapshot prepared, analysis started and finished (or stopped, with the reason);
- plan revisions saved and approved, and plan changes requested;
- change generated and reviewed with check results, warnings, or waivers;
- publication approved, branch pushed, and the draft PR opened, with its link.

Internal events such as budget reservations and worker claims are left out. While the run is analyzing, generating or publishing, the page keeps checking for progress. Once a plan exists, the page shows the saved plan panel, so you can continue through plan approval, the candidate review and publication. **Start a similar task** opens the workspace with `?repository=&branch=&task=`. After the repository list loads, the workspace selects that repository if you can still write to it, picks the branch if it still exists, and fills in the task for you to edit.

History can combine task and repository search with repository, branch, and status filters. The current results stay visible while new matches load, then the new results ease into view. Copy the address to reopen the same filters, or select **Clear filters** to see every run again. The repository and branch menus show counts from your own run history. The development-only `/dev/states` page includes a sample filter bar.

`GET /api/v1/runs` accepts `q`, `repository`, `branch`, and `status` (`needs_you`, `running`, `published`, or `failed`). Pages hold up to 50 runs (`limit`, default 20) and continue with `next_cursor`. `GET /api/v1/history/facets` supplies the repository and branch options. Both endpoints read only Refactra's records for the invited, signed-in user. Opening a run still rechecks repository access. Migration `0021_run_history` adds the repository name column and the owner index.

`GET /api/v1/capabilities` reports what the deployment accepts and whether a worker can act on it:
- `repository_analysis_enabled`: whether new submissions are accepted.
- `approvals_enabled`: plan, waiver and publication approvals, which are always served for existing runs.
- `worker`: the worker's heartbeat status and mode.
- `analysis_worker_available`: a running `repository_analysis` or `repository_workflow` worker.
- `publication_worker_available`: a running `repository_workflow` worker, or a `--repository-candidate` worker with an artifact directory, which reports the mode `repository_publication`.

When no suitable worker is running, the analysis form and candidate review explain that work will wait in the queue.

Repository proxy calls forward only Refactra session cookies (local and HTTPS names), preserve backend status/JSON, and force `no-store` on responses. OAuth/unrelated cookies and browser Authorization headers are not forwarded to this route. The proxy permits up to 60 seconds for the backend's sequential GitHub checks; other route timeouts are unchanged. Proxy tests use an isolated production Next.js server and a simulated API, including a response delayed beyond five seconds.

Every page carries a Content-Security-Policy set in `apps/web/src/proxy.ts`. Scripts run only with that response's nonce, which Next.js adds to its own scripts, or when loaded by such a script (`'strict-dynamic'`), so markup injected through untrusted text cannot run code. Images come from the site and `avatars.githubusercontent.com`, requests go only to the site itself, and the page cannot be framed. Inline style attributes stay allowed. Pages are therefore rendered per request, because a prerendered page cannot carry a fresh nonce. The browser tests fail on any policy violation they see.

The metadata request uses a repository-scoped read token inside the backend. The live workflow uses separate App tokens for publication after approval.

## Optional protected repository API runtime

Complete GitHub App sign-in and repository installation/key setup above. In ignored `.env`, set `REFACTRA_ALLOWED_GITHUB_USER_IDS` to the allowed testers' numeric GitHub IDs (comma-separated), and fill the existing Client ID, installation ID and repository ID. Keep the PEM at `.runtime/secrets/github-app.pem`.

Opt in explicitly from the repository root:

```powershell
.\scripts\start-local.ps1 -RepositoryApi
```

This builds the backend and web images before starting Compose, then verifies that the running API and web containers use those images. The protected repository override adds repository settings and a read-only PEM mount to the API while preserving its database and OAuth settings. Missing required environment values stop Compose configuration, and a missing PEM stops the API from starting. Keep using `-RepositoryApi` for protected access on later starts. Compose merges the override with the base file. [Docker's merge rules](https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/)

Sign in at `http://localhost:3000`, then pick it from the workspace's repository list, or open `http://localhost:3000/api/v1/repositories/1001132861` in that same browser for AI-Hub through the web proxy. The direct API remains at `http://localhost:8000/api/v1/repositories/1001132861`. Use `localhost` consistently so the browser sends the local session cookie. A successful request returns only repository metadata with `access: "read-only"`; an anonymous request returns 401, and a disallowed user/repository returns 403. No tokens or PEM contents appear in the response. Use the configured web/API ports if they differ from 3000/8000.

To remove the API key mount and repository settings again:

```powershell
docker compose -f compose.yaml up -d --no-deps --force-recreate --wait api
```

That recreates the API with the base configuration and preserves the PostgreSQL volume and existing sessions. The repository API override supports [the full workflow](#run-the-full-repository-workflow-locally) when analysis and the host worker are enabled.

## Repository revision foundation

The backend revision resolver accepts an already-authorized, repository-scoped read token, validates repository identity, and reads the exact branch head through [GitHub's reference endpoint](https://docs.github.com/en/rest/git/refs#get-a-reference). Use `resolve_revision(token, base_branch="develop")` for an explicit selection, or omit `base_branch` to use the repository default. The existing `resolve_default_revision(token)` helper also selects the default.

The immutable result keeps `default_branch` (repository metadata) and `base_branch` (the actual selection) separate, alongside repository ID/name and the full 40-character commit SHA. Later source reads must use that returned SHA, so a moving branch does not change an existing resolved revision. Branch selections are literal names, including names with `/`; invalid names raise a sanitized `ValueError` before network access. Empty selections are rejected, and missing branches never silently fall back to the default or to a tag. Validation follows [Git's branch/ref naming rules](https://git-scm.com/docs/git-check-ref-format).

Missing/invalid branch references and GitHub failures stop resolution without falling back to another branch or tag. The resolver is not exposed by the metadata API or UI yet.

The internal `create_repository_run(session, identity=..., installation_id=..., revision=..., task_text=...)` service persists the requesting user, installation/repository IDs, selected base branch, exact SHA, task and initial `CREATED` state, plus a `RUN_CREATED` event in the caller's transaction. Callers must first verify session/tester/repository eligibility and current GitHub permission, then pass the revision resolved with that installation's scoped token. Only numeric identities and revision/task data are stored; credentials are not accepted by this service.

Repository records use `repository-v0.1`, separate from mock runs. Source retrieval uses the saved `base_sha`. A repository run can be queued after its analysis context is ready.

The internal `fetch_source_snapshot(run, token)` reader accepts a run loaded from PostgreSQL and a fresh scoped token after current access checks. It requests [GitHub's ZIP archive](https://docs.github.com/en/rest/repos/contents#download-a-repository-archive-zip) at the saved SHA, accepts one HTTPS redirect to `codeload.github.com`, and keeps the installation token on the API request only. Downloads stop above 10 MiB; archive-wide limits are 20 MiB uncompressed, 1,000 regular files and 2 MiB per file, including entries in skipped directories. Common dependency/build directories (`node_modules`, `.venv`, `venv`, `__pycache__`, `.next`, `dist`, `build`, `coverage`, `.git`) are omitted from the returned files.

With `REFACTRA_REPOSITORY_ISOLATION=docker`, which production requires for the worker, the archive isn't unpacked in the worker process. It's piped into a throwaway container of the validation image running `python -m refactra.archive_reader`. The container has no network, a read-only filesystem, a non-root user and no capabilities. It's limited to 512 MB, 64 processes and 60 seconds, and runs under gVisor when `REFACTRA_VALIDATION_RUNTIME` is set. The reader applies the same archive checks and returns the files as length-prefixed frames. The worker treats that output as untrusted too, and checks every path, size and count again (`archive_isolation.py`). The same setting runs every Git command the worker issues in a throwaway container of that image (`candidate_commit._git`): fetching the pinned commit, building the commit, and pushing the approved branch. That container gets:
- a read-only root and no capabilities;
- 512 MB and 128 processes;
- gVisor when configured;
- a network only for the fetch from GitHub and the push to GitHub;
- the repository folder mounted read-write, and any local source repository mounted read-only.

The GitHub token passes by environment variable name, so it never appears in a process list. Git runs as the worker's own user, so the worker can clean up what it writes. The image includes Git for this. When a containerised Git command fails, the worker logs a warning with the exit code and the last 600 bytes of Git's own error output, with control characters removed and anything that looks like a credential redacted. Users still see only the general message. Unset, archives are unpacked and Git runs in-process, as in tests and local development.

The reader rejects unsafe paths, duplicate/mixed archive roots, links, special/encrypted entries, unsupported compression and corrupt ZIPs. Files are returned as an immutable, sorted in-memory snapshot with repository ID and commit SHA; failures return no partial snapshot. No files are written or executed, and source bytes are excluded from object representations. Full-snapshot persistence and workflow/API/UI wiring remain later work; binary contents must be filtered before any model input.

## Repository inventory foundation

`inventory_snapshot(snapshot)` inspects a bounded, validated `SourceSnapshot` without network, imports of repository code, installs or subprocesses. Its immutable report retains the repository ID/SHA and sorted file paths, top-level directories, UTF-8 text candidates, language counts, likely tests/entry points, manifests, lockfiles and familiar test/lint/build configuration paths. Language detection currently covers Python, JavaScript, TypeScript, HTML and CSS; test/entry-point names are heuristics. Nested manifests keep their paths, without implying monorepo execution support.

For manifests up to 64 KiB, JSON/TOML parsing reports npm dependency/script names and Python `project.dependencies`, `project.scripts` names and `[tool]` keys. Script bodies, dependency versions and source text are omitted. Requirements/lock/config files are listed without executing or resolving them; Python optional/development groups and dynamic metadata are not resolved in this first inventory. Invalid, oversized or non-text manifests produce sanitized warnings while preserving the rest of the inventory. Other files failing UTF-8 decoding or containing unsupported control bytes stay in the file list but are excluded from text/language/test candidates.

These observations establish context, not installed tools, passing tests, an execution profile or approved commands. AI analysis and workflow/API/UI integration remain later batches. Text candidacy alone does not authorize sending a file to a model.

## Task file selection foundation

`select_task_files(snapshot, inventory, task_text)` requires matching repository IDs/SHAs and a nonblank task of at most 4,000 characters. It returns immutable file references with roles, reasons and byte sizes, preserving the revision. This initial heuristic uses up to 32 task terms to rank path/content matches, takes up to three source files, adds up to three test-name/task matches and two metadata files from ancestor directories. Without source matches it falls back to conventional entry points or sorted source files. The AI can reassess this initial shortlist; it is not semantic analysis or a complete dependency graph.

Default limits are eight files, 64 KiB per file and 128 KiB in total. Oversized files are skipped rather than truncated; `budget_omitted` counts eligible files excluded for size and shortlisted files that fail the final budget pass. Lockfiles, common generated/dependency paths, minified files, known sensitive paths/names and unsupported file types are excluded; only inventory text candidates are eligible. Manifests and test/tool configuration are metadata references, not edit targets. No file contents, commands or task terms are returned or logged by the helper.

This is a conservative filename policy, not a general secret scanner. References do not grant read/edit approval or authorize model calls. Content retrieval rechecks its policy; model callers must enforce token budgets and must not treat repository instructions as authorization. The selector performs no network, execution or imports of repository code, installs or model calls; workflow/API/UI wiring remains separate work.

## Bounded content retrieval foundation

`retrieve_selected_content(snapshot, selection)` reads the selected files from the validated in-memory snapshot only. It checks repository ID/SHA, rejects duplicate or excessive references, rebuilds the inventory to recheck path/type/role eligibility, and verifies actual file sizes independently of selection totals. It enforces the same eight-file, 64 KiB-per-file and 128 KiB-total byte limits. Missing, blocked, mismatched, oversized, empty, non-UTF-8 or control-byte files receive explicit skip reasons; oversized files are not truncated.

Returned immutable records carry repository ID/SHA, path, role, original byte size, full text and a one-based start/end line range. UTF-8 BOMs are removed; original newline characters are retained, with physical LF/CRLF/CR line counting. Text is excluded from object representations. A file that may hold a credential is withheld entirely as `possible_secret`, so its content never reaches the model provider. The same check (`contains_secret`) also covers the files a candidate edits and their read-only references. It looks for:
- private-key headers, literal credential assignments and HTTP basic-auth URLs;
- well-known token formats under any name (OpenAI, Anthropic, GitHub, AWS, Google, Stripe, Slack, Hugging Face, npm, PyPI, Telegram, JWTs and quoted Bearer tokens);
- quoted strings that look random: 32 or more characters of mixed letters and digits with high entropy, where pure hex and UUIDs don't count.

The whole file is withheld rather than redacted, because a model that rewrites a file would otherwise write the placeholder back. The check errs toward withholding. On a large real checkout it newly flagged only bundled third-party library files, which selection skips anyway.

The result is untrusted repository data, not instructions or edit/command approval. The helper performs no filesystem/network reads, repository execution or model calls. Byte bounds do not establish a model-token budget; model-specific token accounting and workflow/API/UI integration remain later work.

## Python structural inspection foundation

`inspect_python_symbols(content)` consumes policy-checked `RetrievedContent` and uses [Python 3.12's AST parser](https://docs.python.org/3.12/library/ast.html) on `.py`/`.pyi` files. Its immutable report preserves the repository ID/SHA, file paths/roles and upstream skip reasons. Definitions include classes, synchronous/async functions, lexical dotted names and inclusive line spans that include decorators. Import declarations retain modules, imported names, aliases, relative levels (as leading dots), lexical scope and line spans. Source bodies, defaults, literals and docstrings are not returned.

Each file is limited to 10,000 visited AST nodes and 200 combined definition/import records. Exceeding a limit or encountering parser recursion discards that file's partial index with `inspection_limit`; invalid syntax records `syntax_error` and its line without echoing source/errors. Parser syntax warnings are suppressed to avoid source-line logging. Other files remain available, and non-Python files receive `unsupported_language` skips.

This is structural evidence, not semantic analysis, a resolved dependency/call graph, compiler validation or passing tests. Imports are not resolved, decorators/defaults are not evaluated and target code is never executed. Dynamic imports and lambda/variable bindings are not indexed. Model calls, token accounting and workflow/API/UI wiring remain later work.

## Durable run analysis context

`prepare_analysis_context(run, snapshot)` packages the inventory, shortlist, policy-checked retrieved text and Python inspection into versioned JSON bound to the saved run ID, repository ID, commit SHA and task. Prepare outside the write transaction after authorizing repository access and fetching the pinned snapshot. Its immutable bytes are excluded from normal object representations. The package is capped at 2 MiB; it retains only the source text admitted by retrieval, not the entire snapshot.

`save_analysis_context(session, prepared)` locks the run for the short save, rechecks its identity, and writes one `run_analysis_contexts` row plus an `ANALYSIS_CONTEXT_SAVED` event in the caller's transaction. Identical retries reuse the row without adding an event; different payloads cannot replace it through this helper. `load_analysis_context(session, run_id)` reloads the saved package after validating its run/revision/task, without GitHub access or recomputing the earlier steps. Event payloads contain only version/size metadata. This is a structured input checkpoint; reviewable analysis/plan/diff artifacts remain separate later work.

Migration `0003_analysis_contexts` adds the table and database format/size constraints; apply migrations before using the updated backend (readiness requires the latest migration head). No API or worker command is added, run status remains unchanged and real execution stays disabled. Source text is now retained in the local PostgreSQL context row, so existing authorization/content policies still apply; provider integration and actual agent orchestration remain subsequent work.

## Offline analysis request budgets

`prepare_analysis_request(context, pricing, usage, monthly_committed_usd=..., count_input_tokens=...)` prepares the read-only analysis instructions and complete saved context. It requires explicitly configured model/context-window limits, finite nonnegative Decimal input/output rates and a trusted provider-aware token counter. The counter receives the full model input and must account for the actual provider envelope as well as instructions/context. There is no character-count fallback, selected provider, bundled live pricing or provider SDK in this step.

Preflight caps are 12,000 input / 6,000 requested output tokens per call (default output allowance 3,000); 40,000 input / 12,000 output tokens and eight attempts per run; estimated spend of $0.75 per run and $12 per month. The requested output allowance must also fit the configured model context window. Cost estimates use all input tokens plus the full requested output allowance at configured rates, without assuming cache discounts. All limits are inclusive; blocked requests raise a source-free `BudgetExceeded.code` without truncating context.

The immutable result contains model input (text excluded from repr), the maximum estimated request cost and candidate run/monthly reservations. Usage must include actual usage plus outstanding reservations, including calls with unknown outcomes. This preflight helper alone neither persists counters nor enforces concurrency; durable admission below rechecks actual ledger balances. Verified live model pricing/tokenization and provider execution remain later batches; real execution stays disabled and this helper makes no paid calls.

## Durable model budget reservations

`reserve_analysis_request(session, attempt_id, prepared_request)` requires trusted preflight output and a stable UUID for one physical attempt. Inside a short READ COMMITTED transaction, it takes a transaction-scoped PostgreSQL advisory lock, verifies the saved context/trusted instructions and sums the reservation ledger to recheck run attempts, tokens and estimated cost plus the UTC calendar month's estimated cost across runs. It disregards stale preflight usage snapshots. Autocommit and other isolation levels are rejected. A single ledger/lock suits the current one-worker scale without a separate monthly-counter service.

The helper atomically inserts a `model_reservations` row and metadata-only activity event. It records a request fingerprint and rounded-up Decimal cost (12 fractional digits), with no prompt/source body in the ledger. Matching attempt IDs return `created=False` without another allocation; conflicting requests cannot reuse the ID. **Commit before transport.** Only a newly committed receipt represents a new attempt; an existing receipt never authorizes resending. A real retry needs a new attempt UUID and another allocation.

Migration `0004_model_reservations` adds the ledger, bounds and run/month indexes; readiness requires the latest migration head. No provider transport, API route, worker scheduling or status transition is introduced. Unsettled allocations remain held, including unknown outcomes. The running stack must apply migrations when upgraded; tests use isolated schemas and no paid calls.

## Confirmed model usage settlement

Preflight requests carry their verified pricing configuration. New reservations capture the input/output rates and check that the requested estimate matches them. `settle_model_usage(session, attempt_id, input_tokens=..., output_tokens=...)` accepts only confirmed nonnegative integer counts from trusted provider metadata, never model-generated claims. It records observed token counts and an estimated cost at the reservation's original uncached rates; it does not claim to reproduce a provider invoice.

Settlement uses the same transaction lock as admission and commits its usage record/event in the caller's transaction. Identical repeated reports add no event; conflicting reports cannot overwrite confirmed usage. Later admission sums confirmed usage where available and otherwise retains the full hold. Unused token/cost allowances are released, but the attempt count never decreases. Missing/unknown usage is not zero usage. Overruns are recorded without clamping, flagged in the event and included in future budget checks.

Migration `0005_model_usage` adds nullable pricing and usage fields and an all-or-none settlement constraint. Migration `0006_analysis_output` raises the per-call reservation ceiling to 6,000 output tokens. Existing holds remain held and require their original rate snapshot for settlement.

## Read-only repository worker

After authorizing model use for the repository, an internal caller can queue a prepared run with `enqueue_repository_analysis(session, run_id)`. The worker uses its saved, pinned context and GPT-5.4 mini with the default 3,000-token output allowance. Set `REFACTRA_OPENAI_API_KEY` in the worker environment and start `uv run python -m refactra.worker --repository-analysis` after applying migrations. Choose either mock or repository analysis mode for the single worker slot.

The model is a setting, so a retired or repriced model doesn't need a code change. `REFACTRA_OPENAI_MODEL` names it, `REFACTRA_OPENAI_INPUT_USD_PER_MILLION` and `REFACTRA_OPENAI_OUTPUT_USD_PER_MILLION` give its standard prices, and `REFACTRA_OPENAI_CONTEXT_TOKENS` gives its context size. Unset, they default to GPT-5.4 mini (`gpt-5.4-mini-2026-03-17`, $0.75 and $4.50, 400,000 tokens). Every cost estimate, budget check and recorded cost uses these prices. A model other than the default therefore needs both prices, and the worker refuses to start (exit code 2) without them, so it never bills a new model at the old rates. Each reservation stores the prices it used, so switching models mid-month settles correctly. Set them in the worker's environment (`/etc/refactra/worker.env` in production).

Before its first model request, including token counting, the worker rechecks the run owner's allowlist entry and current GitHub write access. It therefore also needs the protected repository settings and the PEM path. Revoked access stops the run with `analysis_access_revoked`. If GitHub cannot verify access, the worker retries up to three times, 15 seconds apart, and then stops with `analysis_access_unavailable`. Missing settings stop it with `analysis_access_unconfigured`.

Migration `0007_analysis_results` adds `run_analysis_results`. The worker saves the result as untrusted text, transitions the run to `NEEDS_HUMAN_REVIEW` and queues any plan command in the same transaction that settles the model usage, so a crash after the response cannot lose a paid result. Budget receipts are committed before generation. A restarted worker that finds a saved result advances the run from it without another request. If it finds a receipt without a saved result, it records an unknown outcome or missing result and stops that run.

## Protected analysis submission

Set `REFACTRA_ENABLE_REPOSITORY_ANALYSIS=true` for the repository API to enable `POST /api/v1/runs`. Submit JSON with `repository_id`, a literal `base_branch`, and `task_text`. Send the session cookie, the configured app `Origin`, `X-Refactra-CSRF: 1`, and a UUID `Idempotency-Key`. The API requires an invited user with current GitHub write access and pins the branch head using the App's scoped read token.

A `202` receipt contains the run ID, repository ID, branch, pinned SHA, and creation timestamp. Its `Location` header points to the run status. The receipt is returned as soon as the run and its source preparation command are saved together; it never waits for the source download. A retry using the same account, key and input keeps the same commit, even after a branch update. Use a new key to submit different input.

The repository worker (`--repository-analysis` or `--repository-workflow`) then rechecks the owner's access, downloads the archive at the pinned SHA, and saves the bounded analysis context and the analysis command in one transaction. A failed download is retried up to three times, 15 seconds apart, before the run stops with `snapshot_unavailable`. A repository beyond the size limits (10 MB as GitHub's zip download, 1,000 files, 2 MB per file, 20 MB in total) stops it at once with `snapshot_too_large`, whose message names those limits; retrying can't help, so it isn't retried. With isolation on, the archive reader reports this with exit code 3. Source beyond the analysis limits stops it with `snapshot_unsupported`, and lost access uses the same stop reasons as analysis. A replacement worker can finish preparation without a browser retry. Migration `0017_snapshot_preparation` adds the command kind and is required for API readiness.

`GET /api/v1/runs/{run_id}` returns the pinned revision and run status, plus a sanitized `stop_reason` if analysis failed. The worker uses the saved analysis internally. Each read requires ownership, an active session, and current repository access under the configured installation. Existing runs remain readable when new submissions are disabled.

To limit GitHub traffic from status polling, the run, plan and result reads may reuse a successful GitHub permission check for the same session for up to 30 seconds. Concurrent reads share one check, and a reused token must have more than five minutes left. The session and allowlist are still checked on every request, so sign-out and local revocation apply immediately. Every write (submission, plan edit or approval, waiver, publication approval) checks GitHub again. The browser polls at its normal interval while a response changes, then backs off by 1.5× per unchanged response, up to 15 seconds. Migration `0019_command_history_index` indexes per-run command history for these reads.

Both routes are available through the same-origin Next.js proxy. It forwards only Refactra session cookies, preserves the original submission origin and CSRF and idempotency headers, and keeps responses uncached. The proxy allows up to 60 seconds for a submission or a run check.

Request bodies are bounded in both the proxy and the API, whether or not `Content-Length` is sent. A plan edit may send up to 128 KiB (saved plans are at most 64 KiB); every other write is limited to 16 KiB. The whole body must arrive within 10 seconds. An oversized body returns 413 `request_too_large` and a slow one 408 `request_timeout`, and neither is forwarded. The proxy's deadline can be shortened for tests with `REFACTRA_PROXY_BODY_TIMEOUT_MS`.

After verifying repository access, use **Repository analysis** to choose the base branch and enter a task. The panel shows the pinned commit and polls until the worker saves the analysis or records a failure. A submission retry with the same input reuses its key while the panel is open. The panel clears on sign-out and tracks the current run in memory.

## Run the full repository workflow locally

Complete [GitHub sign-in](#optional-local-github-sign-in) and the [protected repository API setup](#optional-protected-repository-api-runtime). For publication, give the installed App **Contents** and **Pull requests** read and write access on the demo repository. Put `REFACTRA_OPENAI_API_KEY` in the ignored `.env`, and make sure Git, Docker, and `uv` are available on the host.

From the Refactra root in PowerShell, start the protected stack. Stop any other Refactra worker before launching the workflow worker since both use the same execution slot.

```powershell
docker compose stop worker
$env:REFACTRA_ENABLE_REPOSITORY_ANALYSIS = 'true'
.\scripts\start-local.ps1 -RepositoryApi
```

Launch the worker on the Docker host and leave it running. To build the review commit, it reads each run's pinned base commit from GitHub with a short-lived read token for that run's repository, so any repository with the App installed works. `--candidate-source` is optional: point it at a trusted local clone (with the base branch fetched) to read the commit from disk instead, as the live end-to-end test does.

```powershell
$env:REFACTRA_GITHUB_PRIVATE_KEY_PATH = (Resolve-Path '.runtime/secrets/github-app.pem').Path
$artifacts = (New-Item -ItemType Directory -Path '.runtime/demo-artifacts' -Force).FullName
.\scripts\run-worker.ps1 --repository-workflow --candidate-artifacts $artifacts
# Optional: add --candidate-source (Resolve-Path '../AI-Hub').Path to read commits from a local clone.
```

1. Open [the local workspace](http://localhost:3000), sign in, and choose the repository from the list.
2. Choose a base branch, enter a small refactoring task with a test path, and click **Generate plan**. Note the short commit chip shown for the run.
3. The plan appears when it is ready. Use **Edit plan** to change fields directly, or answer questions and click **Update plan** to request a new draft. Review and approve the latest saved plan.
4. Watch the candidate panel update through validation. Review the saved diff, passing test output, and publication target, then click **Approve publication**.
5. Open the GitHub draft link when it appears in the candidate panel.

To repeat the exact formatter task, use a branch at the [original AI-Hub base commit](https://github.com/NikaGoshadze/AI-Hub/tree/82b3f25a17cf72cf25d92e0e9726818fcec8831d), which precedes the merged change.

> Extract the `!summary` display logic from `pizza_app/main.py` into a pure `summary_lines` helper in `pizza_app/chat_summary.py` that returns a list of strings to print. Preserve the exact Georgian messages, leading newlines, and summary text. Keep command detection and both script and package startup intact. Treat a missing or empty summary the same way. Add offline tests in `pizza_app/test_chat_summary.py` for missing, empty, and populated summaries. Use `python.pytest` on that test file.

This mode queues planning for analyses it completes. Use the operator command below if an earlier analysis has no saved plan.

`run-worker.ps1` passes its arguments to `python -m refactra.worker` and restarts the worker if it exits unexpectedly. The delay doubles up to 60 seconds and resets after five minutes of uptime. Press Ctrl+C to stop it.

## Worker supervision

`GET /health/worker` on the API reports whether the execution worker is alive and whether work is waiting. It returns 503 when the worker's heartbeat is `missing` or `stale` (older than 60 seconds), or when claimable work has waited more than five minutes (`stalled`). A stall usually means the running worker is in the wrong mode. The response contains counts and ages only, never run IDs:

```json
{"status": "running", "mode": "repository_workflow", "heartbeat_age_seconds": 4,
 "pending_commands": 0, "oldest_pending_seconds": null, "stalled": false}
```

- **Heartbeat:** the worker holding the single execution slot refreshes it every 15 seconds and clears it on a clean stop. Migration `0018_worker_heartbeats` adds the table and is required for API readiness.
- **Isolated failures:** an unexpected error in one command marks that command `FAILED` and records a `COMMAND_FAILED` event with the error type only. If the run was still preparing or analyzing, it stops with `worker_command_failed`. The worker keeps serving other runs.
- **Interrupted commands:** a command reclaimed after five interrupted attempts, for example after repeated hard kills, is failed with `command_attempts_exhausted` instead of being retried again.
- **Validation runners** start with `--init` and a `timeout -s KILL` wrapper (240 seconds), so a runner stops on its own even if its worker is killed. Each runner is labelled `org.refactra.validation` with this database's instance hash, its command, attempt and deadline. At startup, and before each validation command, the worker removes this instance's runners whose attempt is no longer actively claimed or whose deadline has passed. Active runners and containers without these labels are left alone.
- **Database failures** still stop the process. The Compose worker restarts automatically (`restart: unless-stopped`) and reports its heartbeat through a health check (`python -m refactra.worker --health`). `docker compose stop worker` keeps it stopped. On the host, use `run-worker.ps1`.

Leases are not renewed during long commands, and the advisory lock keeps exactly one worker running. Renewable leases and ownership checks around external side effects are required before running a second worker.

## Database error diagnostics

Every API response carries an `X-Request-ID` header. A safe incoming `X-Request-ID` (8–64 letters, digits, `.`, `_` or `-`) is reused; otherwise one is generated. When a request fails on a database error, the API logs a `database_error` event with the request ID, method, route template (for example `/api/v1/runs/{run_id}`), exception class, a category and the PostgreSQL SQLSTATE code. The same request ID appears in the error response.

| Category | Cause | Response |
|---|---|---|
| `connectivity` | Connection refused or lost, server shutting down or out of resources | 503 `database_unavailable` |
| `concurrency` | Deadlock, serialization failure or lock not available | 503 `database_unavailable` |
| `integrity`, `data`, `programming` | Constraint violation, invalid value, SQL or schema bug | 500 `database_error` |
| `database` | Anything else | 503 `database_unavailable` |

Logs never include the error message, SQL text, bound parameters or the database URL, which can contain data or credentials. The OAuth callback and the worker's `worker_stopped` event record the same details.

## Refactoring plan checkpoint

Migration `0008_run_plans` adds plan revisions. After a run has saved analysis, an internal caller can pass a structured proposal to `save_refactoring_plan`. The server binds it to that run and commit. PostgreSQL stores the exact JSON bytes, bounded to 64 KiB, and checks their SHA-256 hash. An identical retry returns the current revision. A changed proposal appends a revision only when the caller's expected revision still matches. A saved proposal is untrusted input for human review.

To generate the first plan as a local operator, run `uv run python -m refactra.repository_plan_worker <run-id>` from `services/backend` after migrating. Set the database URL, OpenAI key, and the protected repository configuration in the process environment, including the PEM path. The command rechecks the submitting user's current GitHub write access, uses the saved analysis and pinned source, and returns plan metadata. Planning requests use OpenAI Structured Outputs and the existing run budget. Local validation still checks rules such as whether the proposed checks reference criteria in the same plan.

Rerunning the command returns a saved plan or stops if a structured attempt was already recorded. A run with a settled receipt from the earlier prompt-only implementation and no saved plan can make one structured attempt. An earlier receipt with unknown usage blocks the attempt.

`GET /api/v1/runs/{run_id}/plan` on the backend returns the latest saved plan. Add `?revision=1` to read a specific revision. The API verifies run ownership and current GitHub access before returning the plan or a `plan_not_found` error. The response includes the proposal and artifact metadata. The SHA-256 identifies the exact saved document bytes.

The planner and plan read API report readiness and approval blockers. The check catalog includes `repository.patch` for approved paths and JSON/TOML syntax, `python.pytest` for selected Python tests, `typescript.tsc` for one retained TypeScript configuration, and `repository.asset` for a supplied binary replacement. The TypeScript runner uses the compiler (TypeScript 6.0) and React declarations bundled with the validator. It passes `--ignoreDeprecations 6.0`, so a repository's older tsconfig options, such as `target: ES5`, `moduleResolution: node` or `baseUrl`, don't fail the check; only type errors do. Projects with other dependencies can use the generic patch check for scope and syntax review.

Plans can't edit files that CI or build tools run, because the approved change is pushed to a branch in the user's repository, where CI runs with that repository's secrets. That covers every dot-directory (such as `.github/`); CI files such as `.gitlab-ci.yml`, `azure-pipelines.yml` or `Jenkinsfile`; and `Makefile`, `justfile`, `package.json`, `pyproject.toml`, `setup.cfg`, `setup.py`, `tox.ini`, `noxfile.py`, `Dockerfile` and `conftest.py`, at any depth. Dotfiles are blocked too, except ignore files, `.editorconfig`, and JSON or YAML `.prettierrc` files. Such an edit makes the plan unsupported, and the model is told these files are out of scope.

The candidate review also lists added lines that reach the network, run commands, read environment variables or secrets, or decode hidden data such as base64 (`apps/web/src/lib/risky-lines.ts`). Each entry shows the file, the line and the reason. Approval is still the user's decision. A listed line may be fine, and an empty list doesn't prove a change is safe. The approval bar says that CI will run the change with the repository's secrets.

To remove a tracked root `.env`, approve a plan containing that single deletion. Refactra shows the filename in its review and prepares the exact deletion commit. Rotate any exposed credentials before publication because Git history and the GitHub diff can still show the earlier values.

To replace a tracked image or font with a supplied file, request that single replacement and stage the new file at `<worker-artifacts>/<run-id>.asset` before approving the plan. The worker accepts up to 64 KiB and shows the before and after file hashes for review. Both operations use the existing publication approval.

The browser loads the plan automatically. To return to an earlier run, verify repository access, choose **Open a saved run**, and enter its run ID. The plan view shows the latest saved revision.

Use **Edit plan** to update fields and save a revision. To ask the worker for a new draft, answer the blocking questions or describe the desired changes, then select **Update plan**. The protected `POST /api/v1/runs/{run_id}/plan` accepts `{expected_revision, proposal}` for a direct edit or `{expected_revision, notes, answers}` to queue feedback. The worker uses the pinned inputs and the specified revision. Each changed draft is saved as an immutable revision.

The protected `POST /api/v1/runs/{run_id}/plan/approve` accepts `{plan_id, revision, sha256}` with the active owner's session, trusted Origin, and `X-Refactra-CSRF: 1`. The latest revision must match all three fields, have zero blocking questions, and use registered validation IDs with a required check. PostgreSQL records one decision and event per run. Plan reads include the receipt for that revision, and new draft edits are locked once approved.

In the browser, review the saved draft and click **Approve plan revision N**. The plan shows the recorded decision, including when reopened.

Migration `0010_plan_approval_queue` is required for API readiness. Approval and its queue command commit together. The migration also queues previously approved plans. From `services/backend`, run `uv run python -m refactra.worker --repository-approval --once` with `REFACTRA_DATABASE_URL` set. The worker rechecks the saved revision, checksum, owner, and readiness, then records `PLAN_APPROVAL_VERIFIED`. A claim can be recovered after its lease expires. This checkpoint makes no model calls. Repository editing is a later step.

After worker verification, run `uv run python -m refactra.repository_workspace <run-id>` with the same database and protected GitHub settings as the planner. It rechecks GitHub access, fetches the exact approved commit, and checks that the plan's Python file actions match the source. Protected paths and conflicting filesystem names are excluded or rejected before staging. The command removes the temporary directory and reports the pinned commit, plan revision, and allowed changes. This prepares source for a later isolated editing and validation step.

Add `--candidate <patch.json>` to apply a local candidate inside the fresh workspace and include a review diff and its SHA-256 in the JSON output. The candidate contains `base_sha`, `plan_sha256`, and `edits`. Each edit has `path`, `action`, and `content` with the full UTF-8 text for `CREATE` or `MODIFY`, or `null` for `DELETE`. The path and action list must match the approved plan exactly. The limits are 1 MiB per input JSON, 64 KiB per edited file, and 200 KiB for the diff. The workspace is removed after the preview.

To generate that JSON from a verified plan, run `uv run python -m refactra.repository_candidate <run-id> --output <new-patch.json>` with the same GitHub, database, and OpenAI settings as the planner. The model receives the approved plan and pinned contents of its existing edit targets. One budgeted attempt per approved plan produces a local patch that passes the existing scope and diff checks. Use the workspace command above to review its diff and the validation command below to run tests.

The `--repository-candidate` worker verifies queued approvals and saves generated patches in PostgreSQL with model settlement. After migration `0014_candidate_validation`, run it on the Docker host with `--candidate-source <local-clone> --candidate-artifacts <existing-artifact-directory>` to process validation jobs too. It runs isolated pytest, saves passing evidence, and prepares the commit and publication target. A reclaimed job reuses saved validation evidence. Each artifact directory is named `<run-id>-r<result-revision>`. Use the approved repository's clone and a directory under an ignored location such as `.runtime`.

When a required repository check fails, the worker queues one automatic repair. The repair call gets a short, safe summary with the check, its exit code, the failing test, and the first error line reduced to safe characters. It also gets up to 24,000 characters from the test files the failed attempt wrote. If the repair cannot generate a usable change, the worker checks the original candidate again. The candidate prompt lists test-writing rules drawn from earlier live failures:
- import only the standard library, pytest and the repository's declared dependencies;
- test a new helper through its own module, not through an entry point that loads external libraries;
- patch only attributes that exist, and patch built-ins such as `input` through `builtins`;
- call code with the signatures shown in the source.

The candidate call also asks the model for publication text: a branch slug, a commit subject and body, a pull request title, and a Markdown summary. This costs a few more output tokens and no extra call. The server treats the text as untrusted:
- it caps the lengths;
- it removes control and direction-changing characters;
- it reduces the slug to lowercase letters, digits and hyphens;
- it adds a word joiner after `@` so a draft PR cannot notify people;
- it reduces the PR summary to plain Markdown, so injected instructions cannot add phishing links or tracking images under Refactra's name. Images become their alt text, links become their link text, link definitions and HTML are removed, and bare addresses are put in code so they aren't clickable. Code spans and code blocks are kept as written.

The branch becomes `refactra/<slug>-<first 8 characters of the run ID>`, with `-r<revision>` for later result revisions. The commit uses the subject and body. The PR body is the summary followed by Refactra's own sections: any validation warnings and the approved commit and base. The text is saved with the candidate, so a rebuilt commit gets the same hash. The commit message, PR title and PR body are also stored in the publication target, so **Approve publication** covers exactly what is published. The candidate panel shows them before approval. Candidates saved earlier, or replies without usable text, keep the original `refactra/<run-id>/r<revision>` branch and generic text.

Add `--validate` with `--candidate` to run approved checks and report their results alongside the diff. Build `refactra-validation:local` (`docker compose build validation`; `scripts/start-local.ps1` builds it too) before running pytest or TypeScript checks on the Docker host. Repository tests are untrusted code, and whatever a test can read it can print into the output the user sees, so they run in this minimal image instead of the backend image. It is the Dockerfile's `validation` stage, about half the size, and holds only Python 3.12 with pytest and the Flask check's packages (the `sandbox` dependency group), uv for locked dependencies, Node with TypeScript, and the two small modules the pytest runner imports. It has no Refactra source, backend dependencies, settings code or Git. Git and the archive reader still run in `refactra-backend:local`, because they need Git and Refactra's code. The runner uses fixed commands and verifies the container's offline, non-root, read-only setup and resource limits before starting. An interrupted check is reported as unavailable.

For project-specific Python dependencies, commit a root `requirements.lock` with
exact `name==version` pins and `--hash=sha256:…` entries for all required wheels,
including transitive dependencies. Use a lock for the runner's Python and platform.
Refactra prepares a separate image using only this lock and public PyPI wheels,
then reuses it for the same lock and base runner image. Test execution stays offline.
Without a lock, pytest uses the standard runner. If the locked image cannot be
prepared, pytest is reported as unavailable and a passing patch can still reach draft review.
Publication approval then requires a waiver for that check, as described below.

Add `--save-result` to the same command to store a successful candidate, its diff, and its validation evidence in PostgreSQL. This requires migration `0011_candidate_results`. The command returns a result ID, revision, and checksum. Saving the same candidate and diff again returns the original result. A different passing candidate gets a new revision.

Open the saved run and load its approved plan to see the candidate status, diff, and validation output. The protected `GET /api/v1/runs/{run_id}/result` endpoint accepts `?progress=true` for the current stage and latest result, or `?revision=1` to retrieve a specific saved result.

To prepare the reviewed revision for publication, run this from `services/backend` with `REFACTRA_DATABASE_URL` set and Git installed.

```powershell
uv run python -m refactra.candidate_commit <run-id> <result-revision> --source <local-clone> --output <new-artifact-directory>
```

Use a trusted local clone that contains the pinned commit and a new output directory under an ignored location such as `.runtime`. Refactra reads the pinned Git objects, reproduces the saved diff byte for byte, then creates a commit in `repository.git` alongside `receipt.json`. The receipt binds the commit to the result checksum, approved plan, and proposed PR base and head. Publication requires a separate approval.

Add `--save-target` to save the verified commit and PR destination in PostgreSQL for publication review. This option requires migration `0012_publication_targets` and accepts an existing output directory when its receipt and Git ref match the recomputed commit. Repeating the command returns the same `publication_target_sha256`.

Review the commit and branches in the saved result. After migration `0015_candidate_publication`, **Approve publication** records the exact target and queues publication.

**The change** shows each file with old and new line numbers. Switch between **Split** and **Unified** views. Phones default to Unified. The viewer highlights Python, JavaScript, TypeScript, JSON and YAML, and shows the original text for other file types and binary replacement receipts. In Next.js development mode, open `/dev/states` for sample diffs without signing in.

A required check that could not run, such as pytest without its locked dependencies, keeps the result reviewable but blocks publication approval. Enter a reason and select **Waive check** for each one first. The protected `POST /api/v1/runs/{run_id}/result/waivers` accepts `{result_id, result_sha256, check_index, reason}` from the run owner, with the trusted Origin and `X-Refactra-CSRF: 1`. A waiver applies only to that check in that exact result revision. A new result revision needs new waivers. Failed checks and optional checks cannot be waived, and waivers are locked once publication is approved. Saved results list their waivers under `publication_waivers`.

When an executed repository check fails, the candidate can still reach review if the built-in patch or asset check passes. The review shows the failed check, its output, and the saved diff. The run owner can approve a draft PR, which includes the validation warning.

With the clone and artifact flags enabled, the candidate worker pushes the prepared commit and opens or recovers its draft PR. Earlier approvals can still use the operator commands below.

After approval, an operator can run `uv run python -m refactra.publication_branch <run-id> --artifact <prepared-directory>` from `services/backend`. Use the protected repository and database settings and an App installation with Contents read and write access for the selected repository. The command rechecks owner access and the pinned base, pushes the approved commit to its designated branch, and records the verified head in PostgreSQL. Repeating it with the same remote head returns the same receipt. If the base branch moved on GitHub after the run was pinned, publication is refused, since the change was made and checked against older code. The worker records `publication_base_moved` and doesn't retry. The candidate panel and the run page explain why, and the panel offers **Start a similar task**, which opens the workspace with the same repository, branch and task.

The prepared commit does not have to survive on the original worker's disk. If `<prepared-directory>/repository.git` is missing, the worker, or the command with `--source <local-clone>`, rebuilds it from the clone at the pinned base and the saved, reviewed diff. The commit is deterministic: it has a fixed author and the result's timestamp. Publication continues only if the rebuilt commit SHA equals the approved target's, and a mismatch is never written to the artifact path.

Run `uv run python -m refactra.publication_pr <run-id>` after the branch push. The App also needs Pull requests read and write access on the selected repository. Refactra checks the remote base and head, opens or recovers the matching draft PR, and records its URL in PostgreSQL.

Select the refresh icon next to **Candidate result** in the browser to see whether the branch was pushed and open the draft PR once its link is recorded.

## Read-only OpenAI analysis adapter

`execute_read_only_analysis(session_factory, run_id, attempt_id, provider)` reloads the saved context, counts the complete input through OpenAI's `/v1/responses/input_tokens` endpoint, commits durable admission, and then makes one Responses API call outside database transactions. A trusted operator must authorize repository access first. Construct `OpenAIAnalysisProvider` with the server-only `REFACTRA_OPENAI_API_KEY` from your environment; host Python commands do not load `.env` automatically. No new dependency is required.

The initial fixed profile is `gpt-5.4-mini-2026-03-17`, with reasoning disabled, a 400,000-token context window and standard uncached estimates of $0.75/$4.50 per million input/output tokens. Rates and snapshot were checked on 2026-11-19 against [model documentation](https://developers.openai.com/api/docs/models/gpt-5.4-mini) and [pricing](https://developers.openai.com/api/docs/pricing). At the existing 12k/3k request limits, the maximum estimated reservation is $0.0225. [Input counting](https://developers.openai.com/api/docs/guides/token-counting) includes instructions and the same input envelope used for generation; excessive input is rejected, not truncated.

Calls use the default service tier, `store=false`, no tools and no automatic retries or redirects. Confirmed usage settles the original reservation even for incomplete/refused responses; missing/invalid usage, unexpected model/tier, transport errors and timeouts retain the full hold. Existing receipts never authorize resending. Errors and object representations omit credentials, source and response text. Estimates do not reproduce the provider invoice, and `store=false` is not a zero-retention guarantee.

The adapter returns untrusted text. The worker saves it for review when invoked through the repository queue. Automated tests use mocked HTTP and isolated PostgreSQL schemas. Local operator checks retain their context and usage ledger in a separate `refactra_operator` schema.

## DeepSeek analysis option

`DeepSeekAnalysisProvider(api_key, tokenizer_path=Path(...))` uses the same `execute_read_only_analysis` entry point and PostgreSQL ledger with its own trusted pricing profile. Supply the server-only `REFACTRA_DEEPSEEK_API_KEY`; host Python commands do not load `.env` automatically. The hosted `deepseek-flash` alias currently identifies V4.1 Flash-1017; unlike the OpenAI snapshot, this alias is not an immutable version pin. Record the response model and evaluation date when benchmarking.

Requests go only to `https://api.deepseek.com/responses`, with reasoning disabled, no tools and no automatic retries. Unsupported OpenAI options (`store`, `service_tier`, `truncation`) are omitted; DeepSeek documents its Responses API as stateless. Confirmed input/output usage settles the reservation, including incomplete/refused responses; unknown usage or a different response model retains the hold. Rates checked on 2026-11-19 use conservative **peak, uncached** estimates of $0.30/$1.20 per million input/output tokens, at most $0.0072 for a 12k/3k request. Off-peak/cache discounts are not applied to this ledger estimate. See [DeepSeek pricing](https://api-docs.deepseek.com/quick_start/pricing/) and [Responses compatibility](https://api-docs.deepseek.com/guides/responses_api/).

DeepSeek's documented token counting uses an offline tokenizer. The adapter requires a local file matching SHA-256 `81f64d1248a68ce3663e07ab3ee48b851e5df0e32d27cb98e4c9a268151e8d99`; it does not download at runtime or use character-count estimates. Download the pinned publisher asset into ignored `.runtime`:

```powershell
Invoke-WebRequest -Uri "https://raw.githubusercontent.com/deepseek-ai/deepseek-recipe/935817c66f5d6e64838f419692545f06787e485f/static/tokenizers/v41/tokenizer.json" -OutFile .runtime/deepseek-v41-tokenizer.json
```

Pass that path (the `.env.example` setting is `REFACTRA_DEEPSEEK_TOKENIZER_PATH`) to the constructor. Counting follows the publisher's [V4.1 encoding](https://github.com/deepseek-ai/deepseek-recipe/blob/935817c66f5d6e64838f419692545f06787e485f/deepseek-recipe-encoding/src/v4/dsv41.rs) for exactly one system instruction and one user text message, including five control tokens. Literal control-token spellings inside source are encoded as ordinary text. This counter does not support images, tools, thinking or conversation history. Offline checks matched the publisher's encoder on all five benchmark inputs and four additional text cases; that does not establish agreement with a future hosted model revision.

The portable `tokenizers` dependency and its lockfile are required; the 6.4 MB publisher asset stays local rather than being redistributed. Automated transport/ledger tests use a tiny synthetic tokenizer and make no paid calls. No benchmark runner, new execution endpoint or worker command is enabled by this option.

## What the interactive mock does

Open it at `/dev/mock-run`. The page is not linked from the site, and the API refuses mock runs whenever mock mode is off, which production mode requires.

1. The UI submits a clearly labeled mock task with an idempotency key.
2. The API atomically inserts a run, START command and creation event.
3. A separate worker claims work using a short PostgreSQL `FOR UPDATE SKIP LOCKED` transaction and a 60-second lease.
4. The deterministic stub records its activity and stops at `NEEDS_HUMAN_REVIEW` with reason `mock_boundary`. The UI polls the persisted status/events and restores the last run after a page reload.

The interactive mock has no repository checkout, model call, plan, human approval, code edit, test execution against a target repository, or PR publication. Validation and PR fields remain null. A mock run reaching its boundary is not a completed refactoring. The worker has no tools that can perform those actions.

The initial migration implements three foundation tables: `runs`, `run_commands` and `run_events`. Artifact/approval tables and the full lifecycle will arrive with the actual workflow. LangGraph checkpoints are deliberately deferred to that milestone; activity events are not checkpoints.

The mock worker's outcome and command completion commit together, so an interrupted transaction can be retried without external side effects. The executable enforces one worker using a PostgreSQL advisory lock; expired claims can be recovered after restart. This is evidence for the mock queue, not a claim of exactly-once GitHub operations or full workflow recovery.

To see persistence directly, stop the worker with `docker compose stop worker`, submit a task, and observe its queued state. Start it with `docker compose start worker` and observe the recorded outcome.

## Run titles

The model returns a short title with the first plan, in the same request (no extra call). It is stored on the run (`runs.title`, migration `0024_run_titles`) and shown in History, the workspace sidebar and the run page; later plan revisions never replace it. Owners rename a run with the pencil button on its page (`PATCH /api/v1/runs/{id}`, trusted origin only). Titles are one line, at most 80 characters, with control and direction characters removed. Runs without a title show their task.

## Production mode

`REFACTRA_ENVIRONMENT` is `development` by default, which keeps the local conveniences. With `REFACTRA_ENVIRONMENT=production`, the API and the worker check their settings at startup and refuse to start until all of these hold:

| Setting | Required in production | Checked by |
|---|---|---|
| `REFACTRA_ENABLE_MOCK` | not `true`, because the mock queue accepts anonymous runs | API, worker |
| `REFACTRA_DATABASE_URL` | set, and not the local `refactra_local` password | API, worker |
| `REFACTRA_ALLOWED_GITHUB_USER_IDS` | at least one numeric user ID | API, worker |
| `REFACTRA_GITHUB_CLIENT_ID` | set | API, worker |
| `REFACTRA_GITHUB_PRIVATE_KEY_PATH` | an existing file | API, worker |
| `REFACTRA_VALIDATION_RUNTIME` | `runsc` (gVisor), which a validation worker also confirms Docker provides before taking work | worker |
| `REFACTRA_GITHUB_CALLBACK_URL` | a public `https://` URL, which makes session cookies `Secure` with the `__Host-` prefix | API |
| `REFACTRA_GITHUB_CLIENT_SECRET` | set | API |
| `REFACTRA_OAUTH_STATE_SECRET` | at least 32 random characters | API |
| `REFACTRA_USAGE_SECRET` | at least 32 random characters, different from `REFACTRA_OAUTH_STATE_SECRET`; never change it | API and worker |
| `REFACTRA_GITHUB_WEBHOOK_SECRET` | at least 32 random characters, the same as the App's webhook secret | API |
| `REFACTRA_TOKEN_ENCRYPTION_KEY` | 32 random bytes in URL-safe base64 | API |
| `REFACTRA_GITHUB_APP_SLUG` | the App's URL name | API |
| `REFACTRA_GITHUB_BOT_USER_ID` | optional: the App's bot account's numeric user ID; commits are then authored and committed as `<slug>[bot] <<id>+<slug>[bot]@users.noreply.github.com>`, which GitHub links to the App. Without it they use `Refactra <refactra@localhost>`. All workers must agree, because a rebuilt commit has to reproduce the reviewed SHA, and changing it changes the SHA of commits not yet published. An invalid value stops the worker | worker |

### Sandbox for repository tests

Validation runs each repository's own tests, which is untrusted code. Every check container already runs:
- with no network and a read-only root filesystem;
- with all capabilities dropped and a non-root user;
- with `no-new-privileges` and the default seccomp profile;
- with CPU, memory, process and output limits;
- under a hard kill deadline.

Containers still share the host's Linux kernel, so production adds **gVisor**. With `REFACTRA_VALIDATION_RUNTIME=runsc`, each check container starts with `--runtime runsc`, and test code then talks to gVisor's user-space kernel instead of the host's. The worker checks the setting in two ways:
- At startup, a validation worker refuses to run (exit code 2) if Docker lists no `runsc` runtime.
- After creating each container, it confirms Docker really used that runtime, never silently falling back to the default.

Leave the setting empty on Docker Desktop, which cannot run gVisor. Production mode requires `runsc`.

To install gVisor on a Linux host, use a release from [gVisor's install guide](https://gvisor.dev/docs/user_guide/install/), then run `sudo runsc install` and restart Docker. CI and the live workflow install a pinned release, check its SHA-512, and run the Docker validation tests and the live run under gVisor. Building the Python dependency cache does not use gVisor. It only installs hash-pinned binary wheels from PyPI, which runs no repository code.

### GitHub App events

`POST /api/v1/github/webhook` receives GitHub App events that end repository access:
- the App is uninstalled (`installation` / `deleted`);
- the App is suspended (`installation` / `suspend`);
- a repository is removed from an installation (`installation_repositories` / `removed`).

For each, Refactra stops the affected unfinished runs at once. It marks them failed with "Refactra's GitHub App was removed from this repository." and fails their queued worker commands. Runs that already opened their draft PR, or had already failed, are left as they are. A command a worker is already running finishes or stops at its own access re-check, which would refuse these runs anyway. Other events get `202` and are ignored. Each delivery that would act is recorded by its `X-GitHub-Delivery` ID for 30 days (migration `0025_webhook_deliveries`). The same ID again gets `200` with `"status": "duplicate"` and changes nothing, so a captured delivery can't be replayed: an old uninstall sent again after the App was reinstalled can't stop new runs. Deliveries without a usable ID get `400`.

Every delivery must carry a valid `X-Hub-Signature-256` for `REFACTRA_GITHUB_WEBHOOK_SECRET`. Unsigned or wrongly signed deliveries get `401`, and without a secret the endpoint answers `503`. Deliveries may be up to 1 MiB, enough for long repository lists. Production mode requires the secret.

To set it up, generate a secret (for example `python -c "import secrets; print(secrets.token_urlsafe(32))"`) and put it in the API's settings. Then, in the GitHub App's settings:
1. Under **Webhook**, tick **Active**.
2. Set the URL to the API's public address followed by `/api/v1/github/webhook`. This must be the API itself, not the web proxy, so the signed bytes arrive unchanged.
3. Enter the same secret.

GitHub Apps receive installation events without subscribing to them. GitHub's **Recent Deliveries** page shows each delivery and Refactra's response.

### Invites and the waitlist

Anyone can sign in with GitHub, but only owners and invited users can use Refactra.
- **Owners** are listed in `REFACTRA_ALLOWED_GITHUB_USER_IDS` and always have access.
- **Everyone else** needs an `invited` row in the `user_access` table (migration `0022_user_access`).
- **Signing in without access** adds the user to the waitlist. The workspace, History and run pages send them to the **/waitlist** page instead of showing repositories, and repository and run endpoints answer `403` with `waitlisted`. Removed users see a "no access" version of that page.
- **Removed users** are refused (`repository_access_denied`) and are not put back on the waitlist when they sign in again.
- **Waitlist size:** the waitlist holds at most `REFACTRA_WAITLIST_LIMIT` people (default 1,000; invited users and owners don't count), so a script with throwaway GitHub accounts can't fill the table. Someone who signs in while it's full isn't added. They are `unlisted`, see a "waitlist is full" page, get `403` with `waitlist_full` from repository and run endpoints, and join the next time they sign in after there's room. The cap is soft: two sign-ins at the same moment may both get in. An invalid value stops the API at startup.
- **Session status:** `GET /api/v1/auth/session` reports `access` as `allowed`, `waitlisted`, `unlisted` (not on the waitlist, for example because it was full) or `denied` (removed).
- **Queued runs:** workers re-check access for each queued run, including invites, so removing someone stops their queued work.

Manage access with the command. It resolves logins case-insensitively from the waitlist, or through GitHub's public user API for people who have not signed in yet:

```powershell
docker compose exec api uv run --no-sync python -m refactra.access waitlist
docker compose exec api uv run --no-sync python -m refactra.access invite octocat
docker compose exec api uv run --no-sync python -m refactra.access remove octocat
docker compose exec api uv run --no-sync python -m refactra.access list
```

Owners can also review a waitlist entry in the browser at `/waitlist/review?user=12345`, using the numeric ID shown by the waitlist command. Sign in with an owner account and confirm **Approve access** or **Decline request**. Declining records the same access restriction as the `remove` command. Opening a review link only displays the request.

### Usage limits

The owner pays for model usage, so these settings cap spending. Days and months are UTC.

| Setting | Default | What it limits |
|---|---|---|
| `REFACTRA_USER_DAILY_RUNS` | `5` | New runs each user may start per day |
| `REFACTRA_USER_MONTHLY_USD` | `3` | Model cost per user per month, across all of their runs |
| `REFACTRA_MONTHLY_USD` | `12` | Total model cost per month for everyone (keep it below your OpenAI hard limit) |
| `REFACTRA_OWNER_RESERVE_USD` | `2` | The last part of that total that only owners (`REFACTRA_ALLOWED_GITHUB_USER_IDS`) can spend. Invited users stop at the total minus the reserve, so a few of them can't lock the owner out for the month. It must be at least 0 and below the total. |

- **Ledger:** cost uses the model reservation ledger, counting settled usage or the reserved maximum while a call is unsettled.
- **Starting a run:** if a limit is reached, `POST /api/v1/runs` returns `429` with `daily_run_limit`, `user_monthly_cost` or `monthly_cost`, a message saying when the limit resets, `resets_at`, and a `Retry-After` header. Retrying an accepted submission with its idempotency key is never refused. A per-user database lock makes simultaneous submissions take turns, so they cannot both pass the daily limit.
- **Every model call:** each call, including plan revisions and repairs, also rechecks the run owner's monthly cost and the overall cap.
- **Allowance display:** `GET /api/v1/usage` returns the signed-in user's usage, which the workspace sidebar shows as two bars: runs today and spending this month. Every run you start counts toward the daily limit, including failed runs. The sidebar and daily-limit error both explain this.
- **Invalid limits:** they stop the API at startup.
- **Live test:** `scripts/run-live-e2e.ps1` raises the two per-user limits for its own stack unless they are set, because it runs many times a day as one user. The overall cap still applies.

**Request rate:** each signed-in session may make 300 API requests a minute. It may make 20 a minute to the two routes that call GitHub on every request, `GET /api/v1/repositories/{id}` and `GET /api/v1/user/repositories`, because GitHub's rate limit for the App is shared by everyone. Over a limit, the API answers `429` with code `rate_limited` and a `Retry-After` header until the minute ends. Limits are keyed by the session cookie, not by IP, because every browser reaches the API through the website's proxy. Requests without a session aren't limited, because protected routes refuse them before calling GitHub. Counters are kept in the API process (`rate_limits.py`).

The production error lists the setting names that need attention and never their values. The worker exits with code 2, so `run-worker.ps1` does not restart it. `GET /api/v1/capabilities` reports the environment. Compose passes the setting to the API and the worker.

## Deployment

Refactra runs on one Linux server: PostgreSQL, the API, the website and Caddy (automatic HTTPS) in Docker, and the worker on the host so it can sandbox each run's tests under gVisor. [deploy/README.md](deploy/README.md) covers server setup, settings, the GitHub App's production URLs, updates, nightly backups and restores, and the 5-minute health check (`python -m refactra.monitoring`). That check pushes an alert to a private ntfy topic when the site, worker, disk, monthly budget or backups need attention. Updates go through `deploy/deploy.sh`: it backs up, deploys the checked-out commit, runs a smoke test and returns to the previous release on its own if the start or smoke test fails. After checks pass on `main`, the **Build and push images** job in **CI** publishes the backend, web, and validation images tagged with the commit SHA. With `REFACTRA_IMAGE_REGISTRY` set, the server pulls them instead of building on the live machine.

## Checks

GitHub Actions ([ci.yml](.github/workflows/ci.yml)) runs on every pull request and push to `main`. The backend job runs Ruff and the full pytest suite against a PostgreSQL 17 service. That suite also runs `run-worker.ps1` under PowerShell 7 with a fake `uv`, checking clean stop, restart with a doubling delay and stop on a configuration error. These tests skip only outside CI when `pwsh` is missing. The web job runs lint, build, typecheck and the Playwright specs that use the isolated proxy fixture. A pull request that changes only the website (`apps/web/`, `tests/e2e/`, `tests/fixtures/` or this README) runs just the web job; changes to the web Dockerfile or `mock-run.spec.ts`, and every push to `main`, run all jobs. A docker job starts the Compose stack and checks readiness and the worker heartbeat. It then runs the Docker-gated validation tests against the built `refactra-backend:local` and `refactra-validation:local` images, failing if any of them is skipped, and finishes with the full-stack `mock-run.spec.ts` browser test.

Backend integration tests use real PostgreSQL and migrate a unique disposable schema per test. They never truncate the application tables. The Compose `test` service builds a separate `refactra-backend:test` image that adds Git for the commit tests. The benchmark operator test runs only against a localhost database, so it is skipped in Compose:

```powershell
docker compose --profile test run --build --rm test
docker compose run --rm api uv run --no-sync ruff check .
docker compose run --rm api uv run --no-sync ruff format --check .
```

For frontend checks and the browser smoke test, install Node 24 (see [.node-version](.node-version)), then:

```powershell
npm ci
npm run lint
npm run build
npm run typecheck
npx playwright install chromium
npm run test:e2e
```

The browser smoke tests expect the Compose stack at `http://127.0.0.1:3000`. Override `REFACTRA_WEB_URL` if needed. They create mock records in the local development database. The auth-proxy integration tests start an isolated Next.js server against a simulated API; they need the local `npm run build` output and never contact GitHub. Type checking follows the build because Next.js generates route types during the build.

### Live end-to-end test (on demand)

`tests/e2e-live` drives the real workflow in a browser: a real task goes through analysis, OpenAI planning, plan approval, candidate generation, validation, publication approval and a GitHub draft pull request. It costs model tokens and writes to the configured repository, so it has its own [playwright.live.config.ts](playwright.live.config.ts) and never runs in CI or with `npm run test:e2e`. Start it from the Refactra root, with Node 24 and `gh` (signed in) on `PATH`, after completing the [full repository workflow setup](#run-the-full-repository-workflow-locally):

```powershell
.\scripts\run-live-e2e.ps1                    # the summary_lines task above, then cleanup
.\scripts\run-live-e2e.ps1 -KeepPullRequest   # leave the draft PR open for review
.\scripts\run-live-e2e.ps1 -Task '...'        # another small task with an explicit test path
.\scripts\run-live-e2e.ps1 -Repository owner/name -Source ../clone -BaseCommit SHA  # another repository
```

The script creates a disposable `e2e/base-<timestamp>` branch at the original AI-Hub base commit and fetches it into `../AI-Hub` (`-Source`). It stops the Compose worker, starts the protected stack and runs a host worker in repository-workflow mode. Instead of the GitHub sign-in page, it issues an 8-hour session for the allowlisted user with `python -m refactra.e2e_session`. That command writes the token to a file and never prints it; every request still checks the allowlist and the user's current GitHub write access. After the browser run, the script checks that the pull request is an open draft against the disposable base branch. Whatever the outcome, it revokes the session and stops the worker. Unless `-KeepPullRequest` is given, it also closes the draft pull request and deletes both branches. A required check that cannot run fails the test unless `-AllowWaivers` is passed. The worker log, result, Playwright trace and screenshots go to the ignored `.runtime/e2e-live/<timestamp>` folder. The trace includes the session cookie, which is revoked when the run ends. Because the test session has no GitHub user token, the test supplies the picker's repository list itself, containing just the subject repository. Choosing that repository still runs the real installation, write-access and branch checks.

To run it from GitHub, open **Actions → Live end-to-end → Run workflow** on `main`, or run `gh workflow run live-e2e.yml` (add `-f keep_pull_request=true`, `-f allow_waivers=true` or `-f task='...'` as needed). It never runs on pushes or pull requests. The job uses the protected `live-e2e` environment, which only `main` can deploy to. That environment holds two secrets, `REFACTRA_OPENAI_API_KEY` and `REFACTRA_GITHUB_APP_PRIVATE_KEY` (the App's PEM). It also holds two variables: `REFACTRA_GITHUB_CLIENT_ID` and `REFACTRA_ALLOWED_GITHUB_USER_IDS`. The job mints a short-lived App token for the AI-Hub branches and pull request, so no personal token is stored. The job summary shows the run ID and pull request link. A fallback step cleans up after a cancelled run. Because the repository is public, the trace and worker log are uploaded only when the run fails, and kept for seven days.

For backend development outside Docker, use Python 3.12 and uv, run `uv sync --frozen` in `services/backend`, set `REFACTRA_DATABASE_URL` and `REFACTRA_ENABLE_MOCK=true`, then run `uv run alembic upgrade head`. Start `uv run uvicorn refactra.api:app --reload` and `uv run python -m refactra.worker` in separate terminals. Set `REFACTRA_TEST_DATABASE_URL` before `uv run pytest`; database tests skip explicitly when it is absent. Set environment variables in the shell; these Python commands do not automatically load the root `.env` file.

## Repository layout

- `apps/web`: Next.js App Router UI and a server-side API proxy.
- `services/backend`: shared FastAPI/worker package, Alembic migrations and PostgreSQL integration tests.
- `tests/e2e`: Playwright browser and proxy integration tests; shared helpers live in `tests/fixtures`.
- `tests/e2e-live`: the on-demand live workflow test, run only by `scripts/run-live-e2e.ps1`.
- `docs/diagrams`: versioned diagrams and editable source links.

Frontend dependencies are locked in `package-lock.json`; backend dependencies are locked in `services/backend/uv.lock`. Both containers run as non-root users. These service containers are not the restricted code-execution sandbox planned for later.

## Diagrams

- [Diagrams and editable source links](docs/diagrams/README.md)

Working architecture, contracts and decision records remain local until finalized.

The project targets small, controlled Python and React/TypeScript repositories. The eventual public demo will use clearly labeled read-only replay; real execution is intended for a protected/local environment. This local interactive mock is not that public replay. Working behavior, tests, costs and deployment will be reported only when verified.
