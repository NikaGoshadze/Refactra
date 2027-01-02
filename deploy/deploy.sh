#!/usr/bin/env bash
# Deploys the checked-out commit, checks it, and goes back to the previous release if it fails.
#
#   sudo deploy/deploy.sh             deploy the commit /opt/refactra has checked out
#   sudo deploy/deploy.sh --rollback  go back to the release before the last deploy
#
# With REFACTRA_IMAGE_REGISTRY set in /etc/refactra/refactra.env (for example ghcr.io/nikagoshadze),
# it pulls the images CI built and pushed for this exact commit, so nothing compiles on the server.
# Without it, it builds them here as before. Either way the running images are first kept as
# :previous, so a failed start or smoke test puts the old site back within a minute. The worker
# first finishes its current job (TimeoutStopSec in refactra-worker.service), up to 15 minutes.
set -euo pipefail

ENV_FILE=${REFACTRA_ENV_FILE:-/etc/refactra/refactra.env}
STATE_DIR=${REFACTRA_DEPLOY_STATE:-/var/lib/refactra-deploy}
SMOKE_ATTEMPTS=${REFACTRA_SMOKE_ATTEMPTS:-12}
SMOKE_DELAY=${REFACTRA_SMOKE_DELAY:-5}
# Local tag of each image -> its name in the registry. The worker runs Git on
# refactra-backend:local (repository_validation.IMAGE) and repository tests on
# refactra-validation:local (CHECK_IMAGE), so both keep those exact tags.
declare -A IMAGES=(
  [refactra-backend:local]=refactra-backend
  [refactra-web:production]=refactra-web
  [refactra-validation:local]=refactra-validation
  [refactra-caddy:production]=refactra-caddy
  [refactra-postgres:production]=refactra-postgres
)

log() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*"; }

# One setting from the env file, without loading the rest of it.
setting() {
  sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | tr -d '"'"'"'\r'
}

compose() {
  docker compose -f deploy/compose.production.yaml --env-file "$ENV_FILE" "$@"
}

# The worker restarts last, so the new site is already up while the old worker finishes its job.
# The Docker policy proxy gets this release's code too. Both go in one command: the worker's unit
# is ordered after the proxy, so systemd stops the worker first, while the old proxy still serves
# its last job, and starts the new proxy before the new worker.
start_stack() {
  compose up -d --no-build --wait || return 1
  log "Restarting the worker. It finishes its current job first, which can take up to 15 minutes."
  systemctl restart refactra-docker-proxy refactra-worker
}

# Through Caddy, as a visitor would: the page itself and an API call the website forwards. That
# call also answers 200 without a worker, so its answer must say that a worker with a fresh
# heartbeat can take runs all the way to publication.
smoke_test() {
  local domain attempt answer
  domain=$(setting REFACTRA_DOMAIN)
  for ((attempt = 1; attempt <= SMOKE_ATTEMPTS; attempt++)); do
    if curl -fsS --max-time 10 -o /dev/null "https://$domain/sign-in" \
      && answer=$(curl -fsS --max-time 10 "https://$domain/api/v1/capabilities") \
      && [[ $answer == *'"publication_worker_available":true'* ]]; then
      log "Smoke test passed on https://$domain."
      return 0
    fi
    sleep "$SMOKE_DELAY"
  done
  log "Smoke test failed: https://$domain did not answer correctly or reports no working worker."
  log "For the worker, see: journalctl -u refactra-worker -n 50"
  return 1
}

sync_worker() {
  env UV_CACHE_DIR=/var/cache/refactra-uv UV_PYTHON_PREFERENCE=only-system \
    uv sync --project services/backend --frozen --group validation
}

fetch_images() {
  local commit=$1 registry ref
  registry=$(setting REFACTRA_IMAGE_REGISTRY)
  if [[ -z $registry ]]; then
    log "No REFACTRA_IMAGE_REGISTRY: building the images on this server."
    compose build
    return
  fi
  for ref in "${!IMAGES[@]}"; do
    docker pull "$registry/${IMAGES[$ref]}:$commit"
  done
  for ref in "${!IMAGES[@]}"; do
    docker tag "$registry/${IMAGES[$ref]}:$commit" "$ref"
  done
}

# Frees disk space without touching the two releases a rollback needs (:local and :previous). A
# plain "image prune -a" would also delete a :previous image older than its age filter.
clean_up() {
  local commit=$1 registry keep tag image
  registry=$(setting REFACTRA_IMAGE_REGISTRY)
  if [[ -n $registry ]]; then
    for image in "${IMAGES[@]}"; do
      docker images --format '{{.Repository}}:{{.Tag}}' "$registry/$image" | while read -r tag; do
        [[ $tag == *":$commit" ]] || docker rmi "$tag" >/dev/null || true
      done
    done
  fi
  # The worker tags each backend image it builds sandboxes on as refactra-python-base:<image id>;
  # tags for older backend images would keep those images forever.
  keep=" $(docker image inspect --format '{{.Id}}' refactra-backend:local refactra-backend:previous 2>/dev/null \
    | sed 's/^sha256://' | tr '\n' ' ') "
  docker images --format '{{.Tag}}' refactra-python-base | while read -r tag; do
    [[ $keep == *" $tag "* ]] || docker rmi "refactra-python-base:$tag" >/dev/null || true
  done
  # Sandbox dependency images unused for a week; the worker rebuilds any it needs.
  docker image prune -af --filter "label=org.refactra.python-lock-cache" --filter "until=168h" >/dev/null
  docker image prune -f >/dev/null
  docker builder prune -f --filter "until=168h" >/dev/null
}

rollback() {
  local previous ref
  previous=$(cat "$STATE_DIR/previous-commit" 2>/dev/null || true)
  for ref in "${!IMAGES[@]}"; do
    if ! docker image inspect "${ref%:*}:previous" >/dev/null 2>&1; then
      log "No previous release to go back to."
      return 1
    fi
  done
  log "Going back to ${previous:-the previous release}."
  if [[ -n $previous ]]; then
    git checkout --quiet --detach "$previous"
    sync_worker
  fi
  for ref in "${!IMAGES[@]}"; do
    docker tag "${ref%:*}:previous" "$ref"
  done
  if start_stack && smoke_test; then
    [[ -n $previous ]] && echo "$previous" >"$STATE_DIR/current-commit"
    log "Back on ${previous:-the previous release}. /opt/refactra is on a detached commit;"
    log "run 'git checkout main' before the next update."
    return 0
  fi
  log "The previous release did not start either. If the failed release ran a database migration,"
  log "the previous code cannot use the database: restore the backup taken before this deploy"
  log "(deploy/README.md, Backups and restore) or fix forward."
  return 1
}

deploy() {
  local commit ref postgres_image
  commit=$(git rev-parse HEAD)
  mkdir -p "$STATE_DIR"
  log "Deploying $commit."
  # Migrations run when the API starts; this dump is the way back from one. A first start has no
  # database to back up yet.
  if [[ -n $(compose ps --status running --quiet postgres) ]]; then
    systemctl start refactra-backup
  else
    log "PostgreSQL is not running yet: first start, nothing to back up."
  fi
  sync_worker
  # Older releases used the upstream PostgreSQL image directly, without our local tag.
  postgres_image=$(compose images -q postgres)
  # Keep what runs now before anything replaces it.
  for ref in "${!IMAGES[@]}"; do
    if [[ $ref == refactra-postgres:production && -n $postgres_image ]]; then
      docker tag "$postgres_image" refactra-postgres:previous
    elif docker image inspect "$ref" >/dev/null 2>&1; then
      docker tag "$ref" "${ref%:*}:previous"
    fi
  done
  if [[ -f $STATE_DIR/current-commit ]]; then
    cp "$STATE_DIR/current-commit" "$STATE_DIR/previous-commit"
  else
    rm -f "$STATE_DIR/previous-commit"
  fi
  fetch_images "$commit"
  if start_stack && smoke_test; then
    echo "$commit" >"$STATE_DIR/current-commit"
    log "Deployed $commit."
    clean_up "$commit"
    return 0
  fi
  log "Deploy of $commit failed."
  rollback || true
  return 1
}

# Bash reads a script as it runs it. Everything is in functions and the last line calls them, so a
# rollback can check out another version of this file safely.
main() {
  cd "$(dirname "$0")/.."
  case ${1:-} in
    "") deploy ;;
    --rollback) rollback ;;
    *) echo "Usage: $0 [--rollback]" >&2; return 2 ;;
  esac
}

main "$@"; exit
