# Deploying Refactra on one server

Everything runs on one Linux server:

- **In Docker:** PostgreSQL, the API, the website and Caddy (automatic HTTPS).
- **On the host:** the worker. It starts each run's tests in containers under gVisor, so it needs the host's Docker.

The website image runs the Next.js standalone server as a non-root user. It has no shell or npm. Use `docker compose exec web node --version` with the production Compose file and environment to check Node. Set runtime values in Compose. The Docker build excludes website `.env` files.

Recommended size: x86, Ubuntu 24.04, 2 vCPU, 4 GB RAM (for example Hetzner CX22).

| File | Purpose |
|---|---|
| `compose.production.yaml` | PostgreSQL, migrations, API, website, Caddy |
| `postgres/Dockerfile` | official PostgreSQL 17 image with Alpine BusyBox and Kerberos security updates |
| `database-roles.sql` | one-time creation of database logins and transfer of the Refactra schema |
| `deploy.sh` | deploys the checked-out commit: backup, new images (pulled or built), smoke test, automatic rollback |
| `Caddyfile` | HTTPS for the domain; request bodies capped at 256 KiB (1 MiB for webhooks, which go straight to the API). Gives the API the visitor's address in `X-Refactra-Client-IP`, used only to limit requests and not logged or stored |
| `caddy/` | Stock Caddy command built with the pinned Go toolchain and dependencies in `go.mod` and `go.sum` |
| `refactra-worker.service` | systemd unit for the host worker |
| `refactra-docker-proxy.service` | the Docker policy proxy the worker uses instead of the Docker socket |
| `backup.sh`, `refactra-backup.service`, `refactra-backup.timer`, `backup.env.example` | nightly database backup, encrypted and copied off the server, 14 days kept locally |
| `refactra.env.example` | settings shared by the API and the worker, with no values |
| `worker.env.example` | the OpenAI key, which only the worker reads |
| `connection-limit.sh`, `refactra-connection-limit.service` | at most 200 open connections to the website from one address |
| `refactra-monitor.service`, `refactra-monitor.timer`, `monitor.env.example` | health check every 5 minutes, with push alerts |
| `refactra-sandbox-cleanup.service`, `refactra-sandbox-cleanup.timer` | hourly removal of old sandbox dependency images |

## 1. Server and domain

1. Create the server with your SSH key. Point the domain's `A` record at it. Leave out `AAAA`: the site is published on IPv4 only, because Docker would pass IPv6 visitors to Caddy under its own address and the limits per address could not tell them apart.

   Caddy sends a one-year HTTP Strict Transport Security (HSTS) policy for the configured Refactra hostname. Add `includeSubDomains` to the header in `Caddyfile` only if the domain is dedicated to Refactra and every subdomain can use HTTPS.

2. Allow only SSH and web traffic:

   ```bash
   sudo ufw allow OpenSSH && sudo ufw allow 80,443/tcp && sudo ufw enable
   ```

   Ports that Docker publishes bypass UFW. The production Compose file publishes only 80 and 443, and keeps PostgreSQL on `127.0.0.1`. Don't add other `ports:` entries.

3. Allow SSH keys only, and keep the system patched. Before closing this session, open a second terminal and check you can still log in with your key, so a mistake can't lock you out:

   ```bash
   # Files in sshd_config.d are read in name order and the first value wins, so 10- beats the cloud image's 50-.
   printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin prohibit-password\n' \
     | sudo tee /etc/ssh/sshd_config.d/10-refactra.conf
   sudo sshd -t && sudo systemctl reload ssh
   # Automatic security updates, and fail2ban to block repeated SSH login attempts.
   sudo apt-get update && sudo apt-get install -y unattended-upgrades fail2ban
   sudo dpkg-reconfigure -f noninteractive unattended-upgrades
   ```

4. Add 2 GB of swap. The services are capped at about 3 GB together (PostgreSQL 1 GB, API and website 512 MB each, Caddy 256 MB, worker 1 GB), and each run's test container can use 2 GB more. Swap absorbs the rare moment when they peak together, instead of the kernel stopping a process:

   ```bash
   sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
   echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
   ```

5. Install Docker Engine from Docker's apt repository ([instructions](https://docs.docker.com/engine/install/ubuntu/)), plus Git, curl and bzip2 for setup, and age and rclone for encrypted off-server backups:

   ```bash
   sudo apt-get install -y git age rclone curl bzip2
   ```

6. Install uv 0.13.9 (the version CI uses) to `/usr/local/bin`. Verify the download against the pinned checksum before extraction.

   ```bash
   UV_VERSION=0.13.9
   UV_SHA256=a7fbaff2b9a271d85c1bdb540941090fd1ce011797b4abeb48e4dcd39c2471d5
   curl -fsSLo /tmp/uv.tar.gz "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-x86_64-unknown-linux-gnu.tar.gz"
   echo "${UV_SHA256}  /tmp/uv.tar.gz" | sha256sum -c -
   sudo tar -xzf /tmp/uv.tar.gz -C /usr/local/bin --strip-components=1 uv-x86_64-unknown-linux-gnu/uv uv-x86_64-unknown-linux-gnu/uvx
   uv --version
   ```

   External base images are pinned by digest (`tag@sha256:…`). Dependabot checks those digests and the Go modules in `deploy/caddy`. The Caddy runtime contains the static executable, its license and trusted CA certificates. Its root filesystem is read-only. Keep the `caddy_data` and `caddy_config` volumes writable across updates so certificates and configuration persist.

## 2. Code and settings

CI, live E2E and the server use [the same gVisor installer](install-gvisor.sh). It checks the pinned Linux x86-64 archive against its SHA-512 before extracting `runsc` and its helpers, then restarts Docker. On an existing server, schedule downtime and run `sudo systemctl stop refactra-worker`, which waits for the current job, before rerunning the installer for a runtime update. Start the worker again afterwards. Application rollback does not change the host runtime.

```bash
sudo useradd --system --create-home --home-dir /var/lib/refactra --shell /usr/sbin/nologin refactra
# Not in the docker group: Docker access is root on the host. The worker reaches Docker through
# the policy proxy (refactra-docker-proxy.service), which allows only its sandbox containers.
# Root owns the code and its Python environment. The worker can read them but not change them,
# so a compromised worker cannot rewrite the code it runs or the backup script that runs as root.
sudo git clone https://github.com/NikaGoshadze/Refactra.git /opt/refactra
sudo bash /opt/refactra/deploy/install-gvisor.sh
sudo -u refactra mkdir -p /var/lib/refactra/artifacts
# The worker's Python environment, synced once per deploy. Ubuntu's own Python 3.12 is used, so
# the environment never points into root's home directory.
sudo env UV_CACHE_DIR=/var/cache/refactra-uv UV_PYTHON_PREFERENCE=only-system   uv sync --project /opt/refactra/services/backend --frozen --group validation
```

Settings and the GitHub App key live in `/etc/refactra`:

```bash
sudo mkdir -p /etc/refactra
sudo cp /opt/refactra/deploy/refactra.env.example /etc/refactra/refactra.env
sudo chown root:refactra /etc/refactra/refactra.env && sudo chmod 640 /etc/refactra/refactra.env
sudo nano /etc/refactra/refactra.env       # fill every value
# Systemd reads each service's private file as root and passes it to that service.
sudo install -m 600 /opt/refactra/deploy/worker.env.example /etc/refactra/worker.env
sudo nano /etc/refactra/worker.env         # worker DB URL and OpenAI key
sudo install -m 600 /opt/refactra/deploy/monitor.env.example /etc/refactra/monitor.env
sudo nano /etc/refactra/monitor.env        # monitor DB URL and private ntfy topic
# Backup encryption key and off-server copy; see "Backups and restore" below.
sudo install -m 600 /opt/refactra/deploy/backup.env.example /etc/refactra/backup.env
sudo nano /etc/refactra/backup.env         # REFACTRA_BACKUP_AGE_RECIPIENT, REFACTRA_BACKUP_REMOTE
# Copy the App's private key from your computer, then (10001 is the API container's user):
sudo install -o 10001 -g refactra -m 440 github-app.pem /etc/refactra/github-app.pem
```

### Database logins

Keep database credentials out of `refactra.env`. Create these three files as root with mode `0600`. Set a distinct, URL-safe password for each login, for example using `openssl rand -hex 32`.

| File under `/etc/refactra` | Settings |
|---|---|
| `postgres.env` | `POSTGRES_USER=refactra_admin`, `POSTGRES_DB=refactra`, and `POSTGRES_PASSWORD` for the bootstrap administrator |
| `migrate.env` | `REFACTRA_DATABASE_URL=postgresql+psycopg://refactra_migrate:CHANGE_ME@postgres:5432/refactra` |
| `api.env` | `REFACTRA_DATABASE_URL=postgresql+psycopg://refactra_api:CHANGE_ME@postgres:5432/refactra` |

Set the worker and monitor URLs in their own files using the loopback port `5433`, as shown in their examples. Change the database name in all four URLs if it differs from `refactra`. The migration role owns the schema. The API and worker each get only their application grants, and the monitor can read only the heartbeat, queue and cost fields it uses. Backups still run as the PostgreSQL administrator inside the database container.

Before the first full start, build the database image and create the roles in the dedicated Refactra database. The Dockerfile keeps the upstream data directory and entrypoint. It sets minimum package versions so a clean build can pick up later Alpine fixes. Keep the existing `postgres_data` volume on updates.

For a registry install, replace the `build postgres` command below with a pull and tag of the checked release. For example, with `registry=ghcr.io/nikagoshadze`, run `sudo docker pull "$registry/refactra-postgres:$(git rev-parse HEAD)"` and `sudo docker tag "$registry/refactra-postgres:$(git rev-parse HEAD)" refactra-postgres:production`.

```bash
cd /opt/refactra
compose=(sudo docker compose -f deploy/compose.production.yaml --env-file /etc/refactra/refactra.env)
"${compose[@]}" build postgres
"${compose[@]}" up -d --no-build --wait postgres
"${compose[@]}" exec -T postgres sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < deploy/database-roles.sql
"${compose[@]}" exec postgres sh -c 'exec psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

At the `psql` prompt, use `\password refactra_migrate`, `\password refactra_api`, `\password refactra_worker`, and `\password refactra_monitor` to enter the matching passwords, then quit with `\q`. The full start applies the migrations and grants before starting the API.

For an existing database, take a backup with the old release and stop the API, worker and monitor before converting it. Use the current administrator name, password and database name in `postgres.env`. The script transfers the existing Refactra tables and leaves their data in place. Save a root-only copy of the old settings for a rollback to a release that predates the role split. Remove the old database settings from `refactra.env` and restart with the new files. Reload the installed service units after updating them.

## 3. GitHub App for production

On the App's settings page on GitHub:

- **Callback URL:** `https://<domain>/api/v1/auth/github/callback`
- **Webhook URL:** `https://<domain>/api/v1/github/webhook`
- **Webhook secret:** the value of `REFACTRA_GITHUB_WEBHOOK_SECRET`
- **Webhook:** tick **Active**. There are no events to tick: GitHub always sends Apps the `installation` and `installation_repositories` events, which Refactra uses to stop runs when access is removed.
- **Repository permissions:**
  - **Contents: Read and write**, to read the pinned commit and push the new branch;
  - **Pull requests: Read and write**, to open the draft pull request;
  - **Metadata: Read-only**, which GitHub requires.

  Leave other repository and organization permissions at **No access**. Each installation must
  approve any additional repository or organization permissions you request later.
- **Account permissions:** Set **Email addresses: Read-only** if you enable
  [waitlist invitation email](#waitlist-invitation-email). This lets Refactra look up the user's
  verified primary address. Leave other account permissions at **No access**. If you enable the
  permission later, [existing users must approve the change][github-permission-changes].
- **Expire user authorization tokens:** enabled. Sign-in stores the refresh token and renews the 8-hour token with it.
- **Request user authorization during installation:** off. People sign in through Refactra's own link.
- **Visibility:** keep the App private for the initial owner trial. Enable installations on other accounts only after the private trial passes and the owner approves inviting external testers.
- **Credentials:** generate a new client secret and private key for production.

### Waitlist invitation email

To send invitations, add `REFACTRA_INVITATION_FROM` and `REFACTRA_INVITATION_SMTP_URL` to the
root-owned `/etc/refactra/api.env` file with mode `0600`. Use a sender verified by your mail provider
and follow the [SMTP settings in the project README](../README.md#waitlist-invitation-email).
Leave the SMTP URL empty for manual access grants. Once email is enabled, an existing waitlisted
user can sign in again to provide their verified address.

[github-permission-changes]: https://docs.github.com/en/apps/maintaining-github-apps/modifying-a-github-app-registration#changing-the-permissions-of-a-github-app

## 4. Start

Prepare the backup unit and destination before the first deploy. The database role setup in [step 2](#database-logins)
leaves PostgreSQL running. When PostgreSQL is running, `deploy.sh` requires a successful backup before it starts
the API and its migrations, including on the first deploy.

Set the public age recipient and off-server destination as described under [Backups and restore](#backups-and-restore).
If a remote is configured, set up its rclone credentials and confirm the destination is writable before continuing.

```bash
cd /opt/refactra
sudo install -d -o root -g root -m 0700 /var/backups/refactra
sudo cp deploy/refactra-docker-proxy.service deploy/refactra-worker.service \
  deploy/refactra-backup.service deploy/refactra-backup.timer \
  deploy/refactra-monitor.service deploy/refactra-monitor.timer \
  deploy/refactra-connection-limit.service \
  deploy/refactra-sandbox-cleanup.service deploy/refactra-sandbox-cleanup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now refactra-docker-proxy
sudo deploy/deploy.sh
sudo systemctl enable --now refactra-connection-limit refactra-worker \
  refactra-backup.timer refactra-monitor.timer refactra-sandbox-cleanup.timer
```

`deploy/deploy.sh` starts the containers and the worker, then opens the site through Caddy as a smoke test
(see [Updates](#updates)). If the backup fails, check `sudo journalctl -u refactra-backup -n 30`,
fix the destination or configuration, and rerun the deploy after `sudo systemctl start refactra-backup` succeeds.

The API and worker refuse to start in production mode if a setting is unsafe or missing, and print only the setting's name. Check them with:

```bash
sudo docker compose -f deploy/compose.production.yaml --env-file /etc/refactra/refactra.env logs --tail 50 api
journalctl -u refactra-worker -n 50
```

The worker does not restart after an invalid setting or a missing gVisor runtime (exit code 2): fix it, then run `sudo systemctl start refactra-worker`. If Docker does not answer, for example while the server boots, systemd tries again every 10 seconds.

Stopping or restarting the worker waits for its current job, usually seconds to a few minutes and at most 15 minutes (`TimeoutStopSec`). A server reboot and a Docker restart wait for it too. To stop a stuck worker at once, run `sudo systemctl kill -s KILL refactra-worker`; the job is taken again after its lease ends. A killed worker can leave source folders and Git containers behind. The next worker removes the containers when it starts, and the folders once they are 2 hours old.

## Alerts

`refactra-monitor.timer` runs a health check every 5 minutes. It checks:
- the site answers at `https://<domain>/sign-in`;
- the worker's heartbeat is fresh and queued work is moving;
- the disk is less than 85% full;
- this month's model spending is under 80% of `REFACTRA_MONTHLY_USD` (it alerts again at 100%);
- a database backup succeeded in the last 26 hours.

When the set of problems changes, it pushes one notification to `REFACTRA_ALERT_URL`. A lasting problem alerts once, and an "all clear" follows when it's fixed. Alerts name the problem only, never secrets or user data.

Subscribe to the topic in the ntfy app or browser. Keep `/etc/refactra/monitor.env` owned by root with mode `0600`.
For a direct test, use a transient systemd service so systemd reads the private environment file and sends the
notification as the `refactra` user:

```bash
sudo systemd-run --wait --collect --expand-environment=no --property=User=refactra \
  --property=EnvironmentFile=/etc/refactra/monitor.env \
  /bin/bash -c 'printf "url = \"%s\"\n" "${REFACTRA_ALERT_URL:?}" |
    curl --config - --fail --silent --show-error --max-time 10 --output /dev/null \
      --header "Title: Refactra test" --data "Alerts work."'
```

Anyone who knows the topic name can read and post to it, so use a long random one. Run
`sudo systemctl start refactra-monitor` and inspect `sudo journalctl -u refactra-monitor -n 20`. A healthy check
with no previous alert sends no notification. On the isolated rehearsal target, use a missing backup marker to
exercise an alert, then run `sudo systemctl start refactra-backup` and rerun the monitor to verify the recovery
notification. Fix other reported problems before expecting an all-clear.

## 5. Check the live site

1. `https://<domain>/sign-in` loads with a valid certificate.
2. Sign in with GitHub. As an owner (`REFACTRA_ALLOWED_GITHUB_USER_IDS`) you reach the workspace; anyone else lands on the waitlist.
3. Run a small task on a test repository through to a draft pull request, then close it.
4. On the App's **Advanced** page, **Recent Deliveries** shows the webhook answered `2xx`.
5. Run a backup and a restore test (below).

### Invite people from the waitlist

After the private owner trial, list the waitlisted accounts and their numeric GitHub IDs:

```bash
cd /opt/refactra
sudo docker compose -f deploy/compose.production.yaml --env-file /etc/refactra/refactra.env exec api uv run --no-sync python -m refactra.access waitlist
```

To send an invitation to an approved tester, sign in as the owner, open
`https://<domain>/waitlist/review?user=<github-user-id>&decision=approve`, and confirm the approval.
Check the delivery status on the review page and have the tester follow the received sign-in link.

For a manual grant, run this from `/opt/refactra`. The CLI grants access without sending email.

```bash
read -r -p 'GitHub login to invite: ' github_login
sudo docker compose -f deploy/compose.production.yaml --env-file /etc/refactra/refactra.env exec api uv run --no-sync python -m refactra.access invite "$github_login"
```

## Updates

Confirm the existing PostgreSQL service is running and healthy before updating so `deploy.sh` can back it up.

```bash
cd /opt/refactra
sudo git pull --ff-only
sudo deploy/deploy.sh
```

`deploy/deploy.sh` deploys the commit that is checked out:

1. It takes a backup (`refactra-backup`), because migrations run when the API starts and this dump is the way back from one. If the backup fails, it stops before changing anything.
2. It syncs the worker's Python environment and keeps the running images as `refactra-backend:previous`, `refactra-web:previous`, `refactra-validation:previous`, `refactra-caddy:previous` and `refactra-postgres:previous`. The worker starts the validation sandbox on demand.
3. It gets the new images. With `REFACTRA_IMAGE_REGISTRY` set in `refactra.env`, it pulls the images the **Build and push images** job in **CI** built and checked for this exact commit. A failed pull leaves the running release in place. With the setting empty, the script builds the images on the server.
4. It starts the stack and restarts the worker. The worker finishes its current job first, so this step can take up to 15 minutes while the new site is already up. Then it runs a smoke test: within a minute, `https://$REFACTRA_DOMAIN/sign-in` must answer and `/api/v1/capabilities` must report a working worker.
5. If the start or the smoke test fails, it goes back to the previous release on its own: the previous commit is checked out (detached), the worker is synced to it and the `:previous` images are started again. Run `sudo git checkout main` before the next update. If the failed release ran a database migration, the previous code can't use the database and won't start; the script then says to restore the backup from step 1 (see [Backups and restore](#backups-and-restore)) or fix forward.

The script doesn't install systemd units. When an update changes a `deploy/refactra-*.service` or `.timer` file, copy it to `/etc/systemd/system/` and run `sudo systemctl daemon-reload` before the deploy. It doesn't restart the Docker policy proxy either: when an update changes `docker_proxy.py`, run `sudo systemctl restart refactra-docker-proxy` after the deploy, which also restarts the worker once its job is done. Until then the old proxy refuses the new worker's dependency installs.

To go back after a deploy that passed but misbehaves, run `sudo deploy/deploy.sh --rollback`. It keeps one previous release.

After a successful deploy it frees disk space: registry images of other commits, sandbox images of older backend images, sandbox dependency images unused for a week, untagged images and old build cache. The current and previous releases always stay.

**Pulling images from GitHub.** After checks pass on a push to `main`, CI publishes `refactra-backend`, `refactra-web`, `refactra-validation`, `refactra-caddy` and `refactra-postgres` under `ghcr.io/<owner>`, each tagged with the full commit SHA. Make all five packages public or log the server in with a read-only token. Set `REFACTRA_IMAGE_REGISTRY=ghcr.io/<owner>` (lowercase). Wait for **Build and push images** to pass for that commit and verify all five pulls before running `deploy/deploy.sh`.

To check a proxy update locally, run `docker build -t refactra-caddy:check deploy/caddy` from the repository root, then `docker run --rm refactra-caddy:check version`. The image runs Caddy directly. For a running deployment, use `docker compose exec caddy /usr/bin/caddy version` with the production Compose file and environment.

A server set up from an earlier version of this guide gave `/opt/refactra` to the `refactra` user; run `sudo chown -R root:root /opt/refactra` once before updating. If the backup fails, stop and fix it before you go on. Migrations run automatically before the API starts.

**Sandbox dependencies.** When a repository has a `requirements.lock`, the worker installs its packages into a Docker image of their own and reuses that image for the rest of the day (UTC). One install may take at most 1.5 GB and 60,000 files while it runs, and none starts or continues with less than 4 GB free on the disk. Every hour, `refactra-sandbox-cleanup.timer` removes the images more than 25 hours old and any build container left for over an hour. A server set up before this timer existed needs it once:

```bash
sudo cp deploy/refactra-sandbox-cleanup.service deploy/refactra-sandbox-cleanup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now refactra-sandbox-cleanup.timer
```

See what it removed with `sudo journalctl -u refactra-sandbox-cleanup -n 20`.

Disk space: each container keeps at most five 10 MB log files (`logging` in the Compose file). The worker logs to the systemd journal, which Ubuntu caps at 10% of the disk (at most 4 GB). Check free space with `df -h /`.

## Backups and restore

`refactra-backup.timer` writes a dump every night at about 03:30 UTC and keeps 14 days in `/var/backups/refactra`. Run one now with `sudo systemctl start refactra-backup`. `/etc/refactra/backup.env` configures two things:

- **Encryption (`REFACTRA_BACKUP_AGE_RECIPIENT`).** Each dump is encrypted to your [age](https://age-encryption.org) public key as it's written, so no unencrypted copy touches the disk. The private key never goes on the server. Create the pair on your own computer with `age-keygen -o refactra-backup.key`, keep that file somewhere safe and offline (a password manager), and put the printed public key (`age1…`) in `backup.env`. **Without the private key the backups can't be restored.**
- **Off-server copy (`REFACTRA_BACKUP_REMOTE`).** Each encrypted dump is copied to an rclone remote, such as a storage box over SFTP or an S3 bucket, and remote copies older than `REFACTRA_BACKUP_REMOTE_KEEP_DAYS` (30) are deleted. Set the remote up with `sudo rclone config --config /etc/refactra/rclone.conf`; that file holds its credentials and only root can read it. Unencrypted dumps never leave the server: a remote without a recipient is refused.

  **Cloudflare R2.** Create an R2 Account API token with **Object Read & Write** on the backup bucket only; the 30-day cleanup needs delete access. Leave the token's client IP address filter empty: in our setup, R2 returned `AccessDenied` even to the listed server address. `/etc/refactra/rclone.conf` should contain:

  ```ini
  [r2]
  type = s3
  provider = Cloudflare
  access_key_id = <ACCESS_KEY_ID>
  secret_access_key = <SECRET_ACCESS_KEY>
  region = auto
  endpoint = https://<ACCOUNT_ID>.r2.cloudflarestorage.com
  no_check_bucket = true
  no_head = true
  ```

  For a bucket in the EU jurisdiction, use `https://<ACCOUNT_ID>.eu.r2.cloudflarestorage.com`. Keep `no_head = true` with Ubuntu 24.04's rclone 1.60.1. Without it, rclone checks each upload with a `HEAD ...?versionId=<id>` request, R2 answers `501 Not Implemented` and the backup fails. Then set `REFACTRA_BACKUP_REMOTE=r2:<BUCKET>` in `backup.env`.

The health check counts a backup as done only after every configured step succeeded, so a failed off-server copy shows up as a backup alert. Without `backup.env`, dumps stay unencrypted on this server only, and the log warns about it.

Rehearse restores on an isolated recovery target. Start its PostgreSQL service with a fresh, dedicated database,
keep the API and worker stopped, and create the database logins and set their passwords using
[Database logins](#database-logins). The backup contains database objects and grants. PostgreSQL logins are
cluster-wide and must already exist on the target.

Download the encrypted archive to a trusted recovery workstation. Keep the age identity there and use SSH with
a verified host key to stream the decrypted archive to the isolated database. In this example,
`refactra-restore` is an SSH alias for the recovery host. The recovery account needs non-interactive sudo
for the Compose command because standard input carries the archive.

```bash
set -o pipefail
age --decrypt --identity /path/to/refactra-backup.key ./refactra-example.dump.age |
  ssh -T refactra-restore "sudo -n docker compose -f /opt/refactra/deploy/compose.production.yaml \
    --env-file /etc/refactra/refactra.env exec -T postgres sh -c \
    'exec pg_restore -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" --single-transaction --exit-on-error'"
```

For a local unencrypted `.dump`, redirect the archive into the same restore command. Keep sensitive data and
credentials on the isolated target until validation is complete. After a successful restore, run
`"${compose[@]}" run --rm migrate` on the recovery host using the [Compose command from step 2](#database-logins).
Verify the schema revision, representative rows, and access through the application logins. Record elapsed time
through successful verification. Bring the API and worker up only after confirming the recovery target and
approving the cutover.

For a dump from before the role split, rerun `database-roles.sql` after restoring and before running `migrate` to transfer the tables to the current migration role.

Account deletion clears live data only. Dumps keep deleted accounts until they age out: 14 days on the server, and `REFACTRA_BACKUP_REMOTE_KEEP_DAYS` off it.
