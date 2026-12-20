# ADR-008 — Isolated PostgreSQL integration tests

- Status: Accepted for DC-42.
- Date: 2026-12-20

## Context

Database integration tests need a real PostgreSQL/Supabase environment for constraints, triggers, RLS, and migration behavior. The normal API configuration can target remote development, so using it implicitly or falling back to it would make destructive test setup unsafe. Tests also need to prove that a loopback connection reaches the dedicated DailyChallenge local PostgreSQL cluster without requiring Docker daemon access during each test.

## Decision

Use the repository-root local Supabase project on `127.0.0.1:55322`. Integration tests read only `DAILY_CHALLENGE_TEST_DATABASE_URL`, require `DAILY_CHALLENGE_RUN_INTEGRATION_TESTS=1`, and reject all URL destinations except the approved PostgreSQL host, port, database, and role. Query and fragment parameters are rejected.

Pin the database cluster using `DAILY_CHALLENGE_TEST_POSTGRES_SYSTEM_IDENTIFIER`. Obtain it independently from the verified DailyChallenge Docker container, never through the configured test URL:

```powershell
docker exec supabase_db_DailyChallenge psql -U postgres -d postgres -Atc "SELECT system_identifier FROM pg_control_system();"
```

Before capture, verify the container's Supabase project labels, compose working directory, and persistent database volume with `docker inspect`. Confirm they identify this repository's DailyChallenge local project. Record the identifier explicitly in ignored `.env.integration`; pytest never learns or fills it in. The value is an identity safeguard, not authentication. Each physical DBAPI connection is checked against it, plus current/session roles, database name, and `auth.users`. Fail closed if the function is unavailable or values differ. Docker daemon access is not needed during pytest.

Use a separate `DAILY_CHALLENGE_ALLOW_DESTRUCTIVE_TESTS=1` opt-in for migration downgrade/re-upgrade tests. The lifecycle test accepts only the known baseline/head, verifies expected objects and empty application tables, rejects unrelated public objects, and takes an advisory lock. It fingerprints Supabase schemas and unmanaged public objects before and after. It attempts restoration after failure, verifies final state on a fresh validated connection, preserves the original failure, and reports recovery failure for manual intervention. Never auto-reset the database. If recovery fails, stop integration runs, inspect `alembic current`, table/function/trigger presence and data manually, and restore with reviewed Alembic commands only after identity is independently confirmed.

Default pytest skips all integration items before fixtures can connect. Non-destructive integration tests use a shared guarded engine, apply Alembic head explicitly, use rollback-only transactions and unique synthetic Auth rows. Tests that commit across transactions must remove only their unique test identity in `finally` cleanup. Parallel destructive runs are unsupported; the advisory lock serializes lifecycle tests that honor the same key, but do not run any other process against the dedicated test database concurrently.

Alembic remains the application migration authority. Supabase CLI migrations and seeds stay disabled for this local project. The integration suite must never load or fall back to the regular `DAILY_CHALLENGE_DATABASE_URL`.

## Consequences

- The ignored `.env.integration` file is required for local opt-in and contains local credentials and the expected system identifier. Its checked-in example contains placeholders only.
- Integration tests require PostgreSQL 17 and the local Supabase Auth schema.
- The PostgreSQL role must be able to query `pg_control_system()`. If it cannot, tests stop instead of weakening identity verification.
- Migration lifecycle tests may destroy application tables in the dedicated test database and are isolated behind a second explicit opt-in.
- Future database stories reuse the shared fixture and guard modules rather than duplicating setup or target selection.
- Supabase-managed schemas and unrelated rows are not test cleanup targets.
- Physical connection verification runs on pool connection creation, including replacements; successful checks roll back their read transaction before use.
- Permission-denial tests accept only SQLSTATE `42501`; other database errors fail the test.

## Validation

Unit tests cover opt-in and URL rejection paths. The ordinary suite and test collection do not connect to PostgreSQL. Live integration execution is a separate, explicit local step and is not part of implementation validation.

## Current supported execution

The supported PowerShell runner executes ordinary integration tests only and supplies an isolated child process environment from .env.integration. It explicitly disables destructive execution. Pytest requires both DAILY_CHALLENGE_RUN_INTEGRATION_TESTS=1 and --run-integration; destructive marked tests are always skipped. The target is validated as the dedicated local PostgreSQL endpoint and each physical connection is checked against the pinned cluster identity. Alembic operations receive the checked connection after its identity SELECT transaction is ended. Tests use rollback-only transactions or unique synthetic Auth identities with targeted cleanup. Migration lifecycle testing remains deferred because destructive schema preflight, loss-safe recovery, and advisory lock loss handling have not completed. Advisory locking does not prevent arbitrary external database writers.
