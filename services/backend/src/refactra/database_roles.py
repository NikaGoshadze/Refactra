"""Migrate the production database and grant each runtime its required data access."""

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection

from refactra.config import Settings
from refactra.db import make_engine

# Explicit grants keep new tables private until their production access is reviewed. Reapply
# after each migration so both fresh installs and upgrades get the same permissions.
GRANTS = """
GRANT SELECT ON alembic_version, model_reservations, worker_heartbeats TO refactra_api;
GRANT SELECT, INSERT, UPDATE ON runs TO refactra_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON auth_sessions, deleted_usage, user_access, run_commands
    TO refactra_api;
GRANT SELECT, INSERT, DELETE ON github_webhook_deliveries, run_plan_approvals, run_events
    TO refactra_api;
GRANT SELECT, UPDATE ON run_analysis_contexts TO refactra_api;
GRANT SELECT, DELETE ON run_analysis_results, run_plans, run_generated_candidates,
    run_candidate_results, run_publication_targets TO refactra_api;

GRANT SELECT ON user_access TO refactra_worker;
GRANT SELECT, DELETE ON deleted_usage TO refactra_worker;
GRANT SELECT, UPDATE, DELETE ON runs TO refactra_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON run_commands, run_analysis_contexts, model_reservations,
    run_generated_candidates, worker_heartbeats TO refactra_worker;
GRANT SELECT, INSERT, DELETE ON run_analysis_results, run_plans, run_candidate_results,
    run_publication_targets, run_events TO refactra_worker;
-- Saving a publication target locks the result row, which requires UPDATE on one column.
GRANT UPDATE (id) ON run_candidate_results TO refactra_worker;
GRANT SELECT, DELETE ON run_plan_approvals TO refactra_worker;
-- Session GC uses these columns to identify expired rows. The worker cannot read token fields.
GRANT SELECT (expires_at, revoked_at), DELETE ON auth_sessions TO refactra_worker;

GRANT SELECT ON worker_heartbeats TO refactra_monitor;
GRANT SELECT (status, available_at, lease_until) ON run_commands TO refactra_monitor;
GRANT SELECT (budget_month, actual_cost_usd, maximum_cost_usd) ON model_reservations
    TO refactra_monitor;
"""


def upgrade_database(connection: Connection) -> None:
    """Upgrade and publish the runtime grants in the caller's transaction."""
    connection.exec_driver_sql("SET LOCAL search_path TO public")
    config = Config("alembic.ini")
    config.attributes["connection"] = connection
    command.upgrade(config, "head")
    connection.exec_driver_sql(GRANTS, execution_options={"no_parameters": True})


def main() -> None:
    engine = make_engine(Settings.from_env().database_url)
    try:
        with engine.begin() as connection:
            if connection.exec_driver_sql("SELECT current_user").scalar_one() != "refactra_migrate":
                raise RuntimeError("Production migrations must connect as refactra_migrate.")
            upgrade_database(connection)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
