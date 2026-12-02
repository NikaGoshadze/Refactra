-- Run as the PostgreSQL bootstrap administrator in Refactra's dedicated database.
-- The application logins receive their passwords separately with psql's \password.
DO $$
DECLARE
    login text;
    app_table text;
BEGIN
    FOREACH login IN ARRAY ARRAY[
        'refactra_migrate', 'refactra_api', 'refactra_worker', 'refactra_monitor'
    ] LOOP
        IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = login) THEN
            EXECUTE format('CREATE ROLE %I LOGIN', login);
        ELSIF EXISTS (
            SELECT FROM pg_roles
            WHERE rolname = login AND (
                NOT rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole
                OR rolreplication OR rolbypassrls
                OR EXISTS (SELECT FROM pg_auth_members WHERE member = pg_roles.oid)
            )
        ) THEN
            RAISE EXCEPTION 'Expected a separate unprivileged login for %', login;
        END IF;
    END LOOP;

    EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
    EXECUTE format(
        'GRANT CONNECT ON DATABASE %I TO refactra_migrate, refactra_api, refactra_worker, refactra_monitor',
        current_database()
    );
    ALTER SCHEMA public OWNER TO refactra_migrate;
    REVOKE ALL ON SCHEMA public FROM PUBLIC;
    GRANT USAGE ON SCHEMA public TO refactra_api, refactra_worker, refactra_monitor;

    -- Transfer only Refactra's own existing objects when upgrading a pre-role database.
    FOR app_table IN
        SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename IN (
            'alembic_version', 'auth_sessions', 'github_webhook_deliveries', 'deleted_usage',
            'user_access', 'runs', 'run_analysis_contexts', 'model_reservations',
            'run_analysis_results', 'run_plans', 'run_plan_approvals', 'run_generated_candidates',
            'run_candidate_results', 'run_publication_targets', 'run_commands', 'run_events',
            'worker_heartbeats'
        )
    LOOP
        EXECUTE format('ALTER TABLE public.%I OWNER TO refactra_migrate', app_table);
    END LOOP;
END;
$$;
