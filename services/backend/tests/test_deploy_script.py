"""Run deploy/deploy.sh against fake docker, git, curl and systemctl commands."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

# The repository root is a few levels up; the backend image ships without deploy/.
ROOT = next(
    (
        parent
        for parent in Path(__file__).resolve().parents
        if (parent / "deploy" / "deploy.sh").is_file()
    ),
    None,
)
REGISTRY = "ghcr.io/owner"
BACKEND, WEB = "refactra-backend:local", "refactra-web:production"
SANDBOX = "refactra-validation:local"
CADDY = "refactra-caddy:production"
POSTGRES = "refactra-postgres:production"
IMAGES = (BACKEND, WEB, SANDBOX, CADDY, POSTGRES)
# One command, so that systemd stops the worker before the proxy it still needs for its last job.
RESTART = "systemctl restart refactra-docker-proxy refactra-worker"

# Images are files named after their reference; the content stands for the image ID. A web
# image whose ID contains "bad" fails the smoke test, and the worker of a backend image whose ID
# contains "idle" never starts.
FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >>"$FAKE_LOG"
store=$FAKE_STATE/images
file() { echo "$store/${1//\//%}"; }
case $1 in
  image)
    [[ $2 == prune ]] && exit 0
    shift 2
    if [[ $1 == --format ]]; then
      shift 2
      for ref; do [[ -f $(file "$ref") ]] && echo "sha256:$(cat "$(file "$ref")")"; done
      exit 0
    fi
    for ref; do [[ -f $(file "$ref") ]] || exit 1; done ;;
  tag) [[ -f $(file "$2") ]] && cp "$(file "$2")" "$(file "$3")" ;;
  pull)
    [[ -n ${FAKE_PULL_FAIL:-} ]] && exit 1
    echo "$FAKE_NEW_ID" >"$(file "$2")" ;;
  rmi) rm -f "$(file "$2")" ;;
  images)
    repo=${!#}
    for path in "$store/${repo//\//%}":*; do
      [[ -f $path ]] || continue
      ref=$(basename "$path"); ref=${ref//%//}
      if [[ $3 == *Repository* ]]; then echo "$ref"; else echo "${ref##*:}"; fi
    done ;;
  builder) ;;
  compose)
    case " $* " in
      *" build "*) echo "$FAKE_NEW_ID" >"$(file refactra-backend:local)"
                   echo "$FAKE_NEW_ID" >"$(file refactra-web:production)"
                   echo "$FAKE_NEW_ID" >"$(file refactra-validation:local)"
                   echo "$FAKE_NEW_ID" >"$(file refactra-caddy:production)"
                   echo "$FAKE_NEW_ID" >"$(file refactra-postgres:production)" ;;
      *" images -q postgres "*) echo "${FAKE_POSTGRES_IMAGE:-}" ;;
      *" up "*) [[ -n ${FAKE_UP_FAIL:-} ]] && exit 1 ;;
      *" ps "*) [[ -z ${FAKE_FIRST_START:-} ]] && echo postgres-container ;;
    esac ;;
esac
exit 0
"""
FAKE_CURL = r"""#!/usr/bin/env bash
echo "curl ${*: -1}" >>"$FAKE_LOG"
grep -q bad "$FAKE_STATE/images/refactra-web:production" && exit 22
worker=true
grep -q idle "$FAKE_STATE/images/refactra-backend:local" && worker=false
[[ ${*: -1} == */capabilities ]] && echo "{\"publication_worker_available\":$worker}"
exit 0
"""
FAKE_GIT = r"""#!/usr/bin/env bash
echo "git $*" >>"$FAKE_LOG"
[[ $1 == rev-parse ]] && echo "$FAKE_HEAD"
exit 0
"""
FAKE_LOGGED = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >>"$FAKE_LOG"
"""


@pytest.fixture
def deploy(tmp_path):
    if ROOT is None:
        if os.getenv("GITHUB_ACTIONS"):
            pytest.fail("CI must run the deploy script test.")
        pytest.skip("Requires the repository deploy files.")
    if os.name == "nt" or shutil.which("bash") is None:
        pytest.skip("Requires bash on Linux.")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fakes = {"docker": FAKE_DOCKER, "curl": FAKE_CURL, "git": FAKE_GIT}
    fakes |= {name: FAKE_LOGGED for name in ("systemctl", "uv", "sleep")}
    for name, body in fakes.items():
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    (tmp_path / "images").mkdir()
    state = tmp_path / "deploy-state"
    state.mkdir()
    (state / "current-commit").write_text("aaa\n")
    for ref in IMAGES:
        image(tmp_path, ref).write_text("v1\n")
    env_file = tmp_path / "refactra.env"
    env_file.write_text(f'REFACTRA_DOMAIN=refactra.example\nREFACTRA_IMAGE_REGISTRY="{REGISTRY}"\n')

    def run(*args, new_id="v2", **extra):
        environment = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_LOG": str(tmp_path / "log"),
            "FAKE_STATE": str(tmp_path),
            "FAKE_HEAD": "bbb",
            "FAKE_NEW_ID": new_id,
            "REFACTRA_ENV_FILE": str(env_file),
            "REFACTRA_DEPLOY_STATE": str(state),
            "REFACTRA_SMOKE_ATTEMPTS": "2",
            **extra,
        }
        result = subprocess.run(
            ["bash", str(ROOT / "deploy" / "deploy.sh"), *args],
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
        )
        log = (tmp_path / "log").read_text() if (tmp_path / "log").exists() else ""
        return result, log.splitlines()

    run.tmp = tmp_path
    run.state = state
    run.env_file = env_file
    return run


def image(tmp_path, ref):
    return tmp_path / "images" / ref.replace("/", "%")


def starts_stack(line):
    return line.startswith("docker compose") and " up " in line


def image_id(tmp_path, ref):
    path = image(tmp_path, ref)
    return path.read_text().strip() if path.exists() else None


def test_deploy_pulls_this_commit_keeps_the_old_release_and_checks_the_site(deploy):
    stale_base = image(deploy.tmp, "refactra-python-base:v0")
    stale_base.write_text("v0\n")
    image(deploy.tmp, "refactra-python-base:v1").write_text("v1\n")
    result, log = deploy()
    assert result.returncode == 0, result.stdout + result.stderr
    assert all(image_id(deploy.tmp, ref) == "v2" for ref in IMAGES)
    assert f"docker pull {REGISTRY}/refactra-postgres:bbb" in log
    assert image_id(deploy.tmp, "refactra-postgres:previous") == "v1"
    assert f"docker pull {REGISTRY}/refactra-caddy:bbb" in log
    assert image_id(deploy.tmp, "refactra-caddy:previous") == "v1"
    assert f"docker pull {REGISTRY}/refactra-validation:bbb" in log
    assert image_id(deploy.tmp, "refactra-validation:previous") == "v1"
    assert image_id(deploy.tmp, "refactra-backend:previous") == "v1"
    assert image_id(deploy.tmp, "refactra-web:previous") == "v1"
    assert f"docker pull {REGISTRY}/refactra-backend:bbb" in log
    assert not any(line.endswith(" build") for line in log)
    # Back up before anything changes, then start, restart the worker and check through Caddy.
    backup = log.index("systemctl start refactra-backup")
    up = next(i for i, line in enumerate(log) if starts_stack(line))
    assert backup < up < log.index(RESTART)
    assert "curl https://refactra.example/api/v1/capabilities" in log
    assert (deploy.state / "current-commit").read_text().strip() == "bbb"
    assert (deploy.state / "previous-commit").read_text().strip() == "aaa"
    # Sandbox bases of the current and previous backend images stay; older ones go.
    assert not stale_base.exists()
    assert image_id(deploy.tmp, "refactra-python-base:v1") == "v1"


@pytest.mark.parametrize("new_id", ["v2-bad", "v2-idle"])
def test_a_failed_smoke_test_goes_back_to_the_previous_release(deploy, new_id):
    result, log = deploy(new_id=new_id)
    assert result.returncode == 1
    assert "Smoke test failed" in result.stdout
    assert all(image_id(deploy.tmp, ref) == "v1" for ref in IMAGES)
    # Each release's worker gets the proxy of the same release.
    restarts = [i for i, line in enumerate(log) if line == RESTART]
    assert restarts[0] < log.index("git checkout --quiet --detach aaa") < restarts[1]
    assert (deploy.state / "current-commit").read_text().strip() == "aaa"
    assert "Back on aaa" in result.stdout


def test_the_worker_unit_lets_a_job_finish_and_owns_its_temp_folder():
    if ROOT is None:
        pytest.skip("Requires the repository deploy files.")
    unit = (ROOT / "deploy" / "refactra-worker.service").read_text(encoding="utf-8").splitlines()
    # The stop signal reaches only the worker, never the docker and git commands of its job.
    assert "KillMode=mixed" in unit and "TimeoutStopSec=15min" in unit
    assert "RestartPreventExitStatus=2" in unit
    # worker_leftovers cleans a temp folder only if systemd made it for this unit.
    assert "StateDirectory=refactra refactra/tmp" in unit
    assert "Environment=TMPDIR=/var/lib/refactra/tmp" in unit


def test_the_worker_stops_before_the_docker_proxy_and_starts_after_it():
    if ROOT is None:
        pytest.skip("Requires the repository deploy files.")
    worker, proxy = (
        (ROOT / "deploy" / f"refactra-{name}.service").read_text(encoding="utf-8")
        for name in ("worker", "docker-proxy")
    )
    after = next(line for line in worker.splitlines() if line.startswith("After="))
    assert "refactra-docker-proxy.service" in after
    assert "/python -P -m refactra.docker_proxy" in proxy


def test_the_cleanup_unit_leaves_running_jobs_alone():
    from refactra.repository_validation import _CACHE_LABEL, ALL_CHECKS_TIMEOUT, CONTAINER_DEADLINE

    if ROOT is None:
        pytest.skip("Requires the repository deploy files.")
    unit = (ROOT / "deploy" / "refactra-sandbox-cleanup.service").read_text(encoding="utf-8")
    containers, images = (line for line in unit.splitlines() if line.startswith("ExecStart="))
    for command in (containers, images):
        assert f" --filter label={_CACHE_LABEL} " in command  # Never anything else in Docker.
    # An image is used on the day it is made, and by a job that began before midnight.
    assert " container prune " in containers and containers.endswith(" until=1h")
    assert CONTAINER_DEADLINE < 3600
    assert " image prune --all " in images and images.endswith(" until=25h")
    assert ALL_CHECKS_TIMEOUT + 2 * CONTAINER_DEADLINE < 3600


def test_rollback_from_first_patched_database_keeps_the_upstream_image(deploy):
    image(deploy.tmp, POSTGRES).unlink()
    image(deploy.tmp, "upstream").write_text("v1\n")
    result, log = deploy(new_id="v2-bad", FAKE_POSTGRES_IMAGE="upstream")
    assert result.returncode == 1
    assert "docker tag upstream refactra-postgres:previous" in log
    assert image_id(deploy.tmp, POSTGRES) == "v1"
    assert "Back on aaa" in result.stdout


def test_a_release_that_cannot_start_is_rolled_back_with_a_restore_hint(deploy):
    result, _ = deploy(FAKE_UP_FAIL="1")
    assert result.returncode == 1
    assert "restore the backup taken before this deploy" in result.stdout
    assert (deploy.state / "current-commit").read_text().strip() == "aaa"


def test_a_failed_pull_leaves_the_running_release_alone(deploy):
    result, log = deploy(FAKE_PULL_FAIL="1")
    assert result.returncode != 0
    assert not any(starts_stack(line) for line in log)
    assert all(image_id(deploy.tmp, ref) == "v1" for ref in IMAGES)
    assert (deploy.state / "current-commit").read_text().strip() == "aaa"


def test_without_a_registry_the_images_are_built_on_the_server(deploy):
    deploy.env_file.write_text("REFACTRA_DOMAIN=refactra.example\n")
    result, log = deploy()
    assert result.returncode == 0, result.stdout + result.stderr
    assert any(line.startswith("docker compose") and line.endswith(" build") for line in log)
    assert not any(line.startswith("docker pull") for line in log)
    assert image_id(deploy.tmp, CADDY) == "v2"
    assert image_id(deploy.tmp, POSTGRES) == "v2"
    assert image_id(deploy.tmp, "refactra-backend:previous") == "v1"


def test_a_first_start_has_no_database_to_back_up(deploy):
    result, log = deploy(FAKE_FIRST_START="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "systemctl start refactra-backup" not in log
    assert "first start" in result.stdout


def test_manual_rollback_needs_a_previous_release(deploy):
    result, _ = deploy("--rollback")
    assert result.returncode == 1 and "No previous release" in result.stdout
    assert deploy()[0].returncode == 0
    result, log = deploy("--rollback")
    assert result.returncode == 0, result.stdout + result.stderr
    assert image_id(deploy.tmp, BACKEND) == "v1"
    assert image_id(deploy.tmp, CADDY) == "v1"
    assert "git checkout --quiet --detach aaa" in log
