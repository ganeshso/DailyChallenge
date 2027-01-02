# Backend Setup

## DC-87–88 one-shot automation and operator procedure

[Accepted ADR-014](decisions/ADR-014-scheduling-and-automation.md) is implemented by the bounded one-shot runner. `uv run python -m app.modules.automation.run_once` performs one pass and exits; it is disabled unless `DAILY_CHALLENGE_AUTOMATION_ENABLED=true`. The command fails closed unless `DAILY_CHALLENGE_AUTOMATION_DATABASE_URL` supplies the separately scoped runner database principal. Keep that credential in deployment secret configuration. The API database URL remains separate. Run the command from a deployment-selected external scheduler every 60 seconds, with a 50-second invocation budget and no overlapping work (the PostgreSQL advisory lock also rejects duplicate invocations). No recurring loop or FastAPI startup task is added.

The pass order is scheduled publication; inbound identity proof, poll answers and poll state; finalization and lifecycle closure; authorized settlement; and outbox dispatch. Settlement considers at most 50 closed challenges and creates at most 10 settlements. The same scoring service validates definitive evidence and current version-bound human authorization. Manual-only challenges continue to require manual settlement. Outbox scans are capped at 100 candidates per family and the whole pass makes at most one Telegram delivery attempt. Set `DAILY_CHALLENGE_TELEGRAM_ENABLED=true` and provide `DAILY_CHALLENGE_TELEGRAM_BOT_TOKEN` only when automated delivery is intended; without Telegram enabled, settlement still runs and outbox rows remain pending. Preserve the existing inbound bot identity setting for inbound stages.

### Safe enablement and failure recovery

1. Apply the normal Alembic head using the approved local/deployment database procedure. Provision a narrowly scoped runner database principal and store its URL as `DAILY_CHALLENGE_AUTOMATION_DATABASE_URL`; do not reuse the API URL or expose it to the web process.
2. Confirm `DAILY_CHALLENGE_AUTOMATION_ENABLED=true` only in the runner environment. Configure Telegram enablement and token through the existing secret manager if delivery is approved. Never place credentials in command-line arguments or logs.
3. Run one controlled invocation: `uv run python -m app.modules.automation.run_once`. Review only its sanitized aggregate stage counts and exit code. Schedule the same command at 60-second cadence only after independent review and the DC-70 pilot gate.
4. `disabled` is an intentional no-op. `already_running` means the overlapping invocation exited safely. A stage failure returns a sanitized failure result; fix the underlying configuration/database condition, then restart with a fresh one-shot invocation. Durable cursors and inbox leases resume bounded work.
5. An event left `processing` after a timeout or process interruption may have an unknown provider outcome. Do not reset it to pending or invoke a blind resend. Reconcile against Telegram and existing outbox evidence using the established operator procedure; confirmed failures continue through existing retry/backoff/exhaustion rules. Scoring is committed independently and is not rolled back by notification failure.

The runner reuses scheduled publication, durable inbox, and finalization services in fixed order. It claims up to 25 candidates per inbound kind, finalizes at most 50 participant responses across at most 25 publication associations and 200 participant rows, and asks finalization to scan at most 100 closure candidates and close at most 25. Settlement scans at most 50 closed challenge candidates and creates up to 10 settlements. Outbox dispatch examines up to 100 candidates per family and makes at most one provider attempt. Durable rotating keyset cursors let inbound, association, participant, closure, settlement and outbox scans continue fairly across invocations. It starts no new work after 45 seconds and uses five-second PostgreSQL statement and lock timeouts.

DC-89's guarded composite regression uses the pinned local database identity, rollback-isolated records, deterministic database timestamps and mocked Telegram transport. Successive real runner invocations publish the explicitly approved schedule, associate the original poll, process authenticated correct and incorrect answers, finalize both responses, early-close the challenge, confirm stopPoll, settle the authorized challenge with immutable 10/0 points and the applicable Daily Star, and deliver final group and private notifications. Repeated invocations preserve one settlement, one award per eligible student, one event per idempotency key and one delivery per provider intent. Full participation reaches the configured early-completion threshold, so threshold encouragement is suppressed by the existing lifecycle rule; final group explanation and eligible private messages are verified. Existing DC-76/DC-82 and DC-85 to DC-88 regressions remain the source for separate configuration, authorization, ambiguity, RLS, fairness and interruption recovery cases. Validation passed: focused composite regression (1 passed); full guarded local PostgreSQL suite (232 passed, 492 deselected; destructive tests disabled). Delivery has no exact deadline. DC-70 remains the mandatory live pre-pilot gate.

## DC-83 manual finalization processing

DC-84 adds no environment variable, dependency, scheduler, or worker. Run the existing one-shot inbound command with `uv run python -m app.modules.messaging.inbound_dispatch`; it processes private proofs and poll answers, finalizes due participants, and reevaluates private explanation eligibility. Run the existing one-shot Telegram outbox command with `uv run python -m app.modules.messaging.telegram_dispatch`; it dispatches eligible group and private intents after rechecking captured destinations. Exact notification timing is not promised. See [Accepted ADR-013](decisions/ADR-013-participation-answer-finalization-and-explanations.md); DC-70 remains the mandatory live pre-pilot gate.

The Daily Challenge API is a Python 3.11+ FastAPI application managed with uv. It provides Pydantic v2 settings, an application factory, a central `/api/v1` router, process health, and lazy SQLAlchemy 2.x connectivity to Supabase PostgreSQL using psycopg 3. Authentication, profile resolution, and role authorization are separated into feature modules.

Manual processing must reevaluate when the 60-minute encouragement/private delay elapses and on progress, not only upon threshold crossing. Early completion and expiry reuse existing closure/dispatch commands; no automatic scheduler or exact delivery SLA.

## Structure

```text
apps/api/
  app/
    api/v1/health.py
    core/config.py
    core/database.py
    db/base.py
    db/alembic_filters.py
    db/model_registry.py
    main.py
    modules/users/models.py
    modules/users/repository.py
    modules/users/schemas.py
    modules/users/services.py
    modules/users/routes.py
    modules/classes/models.py
    modules/classes/repository.py
    modules/classes/schemas.py
    modules/classes/services.py
    modules/classes/routes.py
    modules/students/models.py
    modules/students/repository.py
    modules/students/schemas.py
    modules/students/services.py
    modules/students/routes.py
    modules/groups/models.py
    modules/groups/repository.py
    modules/groups/schemas.py
    modules/groups/services.py
    modules/groups/routes.py
    modules/subjects/models.py
    modules/subjects/repository.py
    modules/subjects/schemas.py
    modules/subjects/services.py
    modules/subjects/routes.py
  alembic/
    env.py
    versions/0001_empty_baseline.py
    versions/0002_user_profiles.py
    versions/0003_students_and_classes.py
    versions/0004_groups_and_memberships.py
    versions/0005_subjects_and_topics.py
  alembic.ini
  tests/
    test_database.py
    test_health.py
    test_models_and_migrations.py
    test_group_models.py
    test_groups_api.py
    test_user_profiles.py
    test_student_class_api.py
  .env.example
  pyproject.toml
  uv.lock
```

Keep HTTP route registration in the central versioned router. Feature routes, schemas, services, repositories, and models belong within their feature module boundaries. Keep business logic out of route handlers. Add module packages as the corresponding feature work starts; avoid placeholder files for future modules.

## Prerequisites and local setup

- Python 3.11 or newer
- uv
- Access to the existing Supabase project

From the repository root:

```bash
cd apps/api
uv sync --locked --python 3.11
cp .env.example .env  # PowerShell: Copy-Item .env.example .env
uv run uvicorn app.main:app --reload
```

The API runs at `http://127.0.0.1:8000`. FastAPI serves interactive documentation at `/docs` and its OpenAPI schema at `/openapi.json`.

### Telegram inbound webhook (DC-65)

Inbound intake is disabled by default. To prepare an operator configuration, first run the existing `uv run python -m app.modules.messaging.telegram_check` command with the intended bot token and record its verified numeric bot ID and username. Configure the DC-65 webhook settings listed in `.env.example` using independent URL-safe secrets; never reuse the Bot API token. Set `DAILY_CHALLENGE_TELEGRAM_BOT_USERNAME` to the username returned by `getMe`, without `@`, so Admin-issued deep links target the bot verified by the configured bot ID. The optional previous webhook secret must have a timezone-aware expiry no more than 24 hours ahead. Remove a compromised secret immediately. Configure the HMAC pepper separately from the webhook secret and keep its version stable while 15-minute link proofs are pending.

The endpoint is `POST /api/v1/webhooks/telegram`. It requires the ASGI request scheme to be `https`, authenticates before parsing the body, streams at most 16 KiB, and acknowledges normalized supported events only after the database commit. It ignores forwarded headers, so a TLS-terminating proxy must be explicitly configured as trusted by the ASGI server to supply the HTTPS scheme; never infer HTTPS from arbitrary `X-Forwarded-Proto`. Its bounded in-process limiter defaults to 60 requests per socket peer per 60 seconds. This limiter is not shared across API processes. Do not register a public webhook or expose a tunnel as part of DC-65.

The one-shot processor can be invoked from `apps/api` with `uv run python -m app.modules.messaging.inbound_dispatch`. It claims due private `/start` proof rows for the configured Telegram bot account and atomically creates/consumes an identity link when the receipt and request remain eligible. It also resolves due poll answers against the original sent poll association, verifies identity validity at receipt time and snapshot participation, validates options, and returns an internal provider-neutral intent. Valid poll rows remain unresolved for DC-68; no current response, history, correctness, or Telegram message is written. Quarantined rows retain their minimized normalized payload until reviewed disposition. Use synthetic student records and consenting adult accounts for validation; the command makes no Telegram API call.

Profile endpoints are `GET` and `PATCH /api/v1/users/me`; class routes are under `/api/v1/classes`, the shared student roster is under `/api/v1/students`, group/membership routes are under `/api/v1/groups`, and subject/topic catalog routes are under `/api/v1/subjects` and `/api/v1/topics`. Every protected route resolves identity from the verified JWT and roles from stored `user_profile_roles`; JWT claims and request fields do not grant access. Admin and Teacher can read classes and manage students; only Admin can mutate classes or link/unlink login profiles. Admins manage all groups, while Teachers manage only their own. Admins and Teachers manage topics and their class applicability; only Admin can write subjects. See [API Documentation](06-API-Documentation.md) and [Security Design](09-Security-Design.md).

## Settings and Supabase connection

`app.core.config.Settings` reads environment variables with the `DAILY_CHALLENGE_` prefix and also loads `.env` from the API working directory. The required database setting is:

| Variable | Purpose |
| --- | --- |
| `DAILY_CHALLENGE_DATABASE_URL` | PostgreSQL URI for the existing Supabase project |
| `DAILY_CHALLENGE_SUPABASE_URL` | Supabase project origin used to derive JWT issuer and JWKS endpoint |
| `DAILY_CHALLENGE_SUPABASE_JWT_AUDIENCE` | Expected JWT audience; defaults to `authenticated` |

In the Supabase dashboard, open **Project Settings → Database → Connection string**, choose URI format, and copy the URI to `apps/api/.env`. Use the exact host, port, username, and database Supabase provides. If the password contains URI-reserved characters, percent-encode them. The checked-in `.env.example` uses placeholders only; never commit `.env`, credentials, or a real project URI.

The API uses SQLAlchemy 2.x and psycopg 3. `core/database.py` creates a cached engine only when a session or the database health route is requested. Creating the engine does not open a connection, and importing the application does not contact PostgreSQL. Connection attempts use a 10-second timeout, `pool_pre_ping` checks pooled connections before reuse, SQL parameters are hidden, and each request session is closed during dependency cleanup. Failed connectivity checks log a sanitized message and exception type only; exception messages and tracebacks are omitted because they may contain connection details.

### Isolated local Supabase instance

The repository-root `supabase/` config is a dedicated local DailyChallenge instance for future PostgreSQL integration testing. It uses Supabase CLI v2.117.0-compatible configuration and this port range:

| Service | Local port |
| --- | ---: |
| API | 55321 |
| PostgreSQL | 55322 |
| Shadow database | 55320 |
| Studio | 55323 |
| Email testing UI | 55324 |
| SMTP / POP3 | 55325 / 55326 |
| Analytics | 55327 |
| Pooler (disabled) | 55329 |
| Edge Runtime inspector | 8183 |

These ports keep this instance separate from other Supabase projects using the standard 5432x ports. Analytics is disabled because it is not required by database integration tests; the config change takes effect only after a subsequent controlled restart of the DailyChallenge instance. Do not restart it during this task. Docker Desktop/Engine must be available. From the repository root, use:

```powershell
supabase start
supabase status
supabase stop
```

Do not use `supabase link`; this project is local and independent. `supabase status` may print local keys and database credentials, so keep its output private. Keep Docker's unauthenticated TCP endpoint disabled and avoid exposing local database/API ports outside the development machine. The checked-in config disables Supabase CLI migrations and seeding. Alembic owns all DailyChallenge application migrations; do not add application schema migrations to `supabase/migrations` or use CLI database push/pull/reset workflows for application schema changes.

Do not change `apps/api/.env` to point at the local instance. The existing `DAILY_CHALLENGE_DATABASE_URL` may target remote development. A future integration harness must require a distinct `DAILY_CHALLENGE_TEST_DATABASE_URL`, refuse to fall back to the development URL, require explicit opt-in, and validate a loopback host plus the dedicated `55322` port before destructive setup. These runtime guards and the PostgreSQL integration suite are planned safeguards and are not implemented yet. Until then, use only a reviewed, command-scoped local URL for any manual integration command and confirm its host/port before running it.

## Health and local connectivity verification

`GET /api/v1/health` returns HTTP 200 with:

```json
{"status": "ok"}
```

This is a process-level check; it intentionally does not depend on PostgreSQL. To verify Supabase connectivity, start the API and request `http://127.0.0.1:8000/api/v1/health/database`. The route executes `SELECT 1` and returns `200 {"status":"ok"}` when it succeeds. Missing or invalid configuration and connection failures return `503 {"status":"unavailable"}`. The response never contains a connection URL, credential, host, or driver error.

### Troubleshooting

- Confirm `.env` is in `apps/api` and the setting is exactly `DAILY_CHALLENGE_DATABASE_URL`.
- Copy the full URI from the existing project's Database settings. Verify the host, port, username, database, and URI encoding.
- Include `sslmode=require` as shown in `.env.example` to require TLS.
- If the direct database host is unreachable because the network lacks IPv6 support, use the session pooler URI shown by Supabase. Match its supplied host, port, and username.
- Check VPN and firewall rules for outbound access to the selected database host and port.
- The health response intentionally hides the underlying driver error. Check local server diagnostics without printing the URL or credentials.
- Treat the URI as a password. Keep `.env` out of Git and rotate the database password if it is disclosed.

## Supabase Auth JWT verification

Set `DAILY_CHALLENGE_SUPABASE_URL` in `apps/api/.env` to the Supabase project origin, such as `https://your-project.supabase.co`. Settings derive the expected issuer (`<project-origin>/auth/v1`) and signing-key endpoint (`<project-origin>/auth/v1/.well-known/jwks.json`). Set `DAILY_CHALLENGE_SUPABASE_JWT_AUDIENCE` to the project's access-token audience when it differs from the standard `authenticated` value. Only public signing keys are fetched; do not add signing secrets, private keys, or service-role credentials to API settings.

Use `app.modules.auth.dependencies.get_current_user` as a FastAPI dependency on protected endpoints. It delegates ES256 signature and claim verification to framework-independent code in `app.core.security`, using the JWKS client. The dependency returns only the authenticated user ID from verified `sub`; it does not assign application roles. Missing/invalid tokens receive HTTP 401 with `WWW-Authenticate: Bearer`. Missing configuration or an unavailable signing-key endpoint receives a sanitized HTTP 503. Verification and JWKS errors are not logged with token content or returned to clients.

Verification tests generate local P-256 keys and supply an in-memory JWKS response, so the backend test suite does not call Supabase. To verify the live token flow locally, configure `DAILY_CHALLENGE_SUPABASE_URL` and (if not using the default) `DAILY_CHALLENGE_SUPABASE_JWT_AUDIENCE` in `apps/api/.env`, start the API, and obtain an access token by signing in through a Supabase Auth client configured for the existing project. Send the token to the endpoint:

```bash
curl http://127.0.0.1:8000/api/v1/auth/me \
  -H "Authorization: Bearer $SUPABASE_ACCESS_TOKEN"
```

PowerShell equivalent:

```powershell
$headers = @{ Authorization = "Bearer $env:SUPABASE_ACCESS_TOKEN" }
Invoke-RestMethod http://127.0.0.1:8000/api/v1/auth/me -Headers $headers
```

The response contains only the verified `user_id`. A missing, invalid, or expired token returns HTTP 401; missing/invalid auth configuration or unavailable JWKS returns a sanitized HTTP 503. Keep access tokens out of source control, logs, and shared shell history. This endpoint does not perform application role authorization.

## SQLAlchemy models and Alembic migrations

`app.db.Base` is the shared SQLAlchemy 2.x `DeclarativeBase`. Feature modules own their model classes and import `Base` from `app.db.base`. Import each model module in `app/db/model_registry.py`; Alembic imports this registry to populate `Base.metadata`. The registry must not be imported by feature model modules, which keeps imports one-way and avoids circular dependencies.

Application tables represent PostgreSQL's `public` default schema as `schema=None`. `app.db.alembic_filters.make_include_name` allows only that schema and registered application table names; it excludes Supabase-managed schemas and unregistered objects in `public` before reflection. It does not filter columns, indexes, constraints, or FKs on registered application tables. External FKs keep their explicit schema target (for example `auth.users`), while the external table itself stays outside application metadata. Review generated revisions and never treat Supabase-managed objects as application-owned. See [ADR-007](decisions/ADR-007-alembic-schema-ownership.md).

The empty `0001_empty_baseline` precedes `0002_user_profiles`. Read the [local Supabase prerequisites and rollback checks](../apps/api/README.md#sqlalchemy-models-and-migrations) before applying either revision.

Run from `apps/api` with `DAILY_CHALLENGE_DATABASE_URL` pointing to disposable local Supabase. Generate a revision only for future model changes.

```bash
# Apply checked-in revisions.
uv run alembic upgrade head

# After adding model classes, create a revision from registered metadata.
uv run alembic revision --autogenerate -m "describe schema change"

# Apply all pending revisions, including the new one.
uv run alembic upgrade head

# Inspect the revision currently applied to this database.
uv run alembic current

# Downgrade by one revision (review the migration's downgrade first).
uv run alembic downgrade -1

# Render the upgrade SQL without connecting to a database.
uv run alembic upgrade head --sql
```

Online migration commands use the existing `get_database_engine` and settings from DC-18. `alembic.ini` contains no database URL. URL parsing stays in SQLAlchemy's `URL` object rather than ConfigParser interpolation, so percent-encoded credentials are handled without writing them to the configuration or logs. Autogeneration requires a reachable development database to compare its schema; review generated operations before applying them. Do not use downgrade commands against a shared database without reviewing their effects.

### Profile database access diagnostics

The runtime API database user must be a trusted server-side principal, never `anon` or `authenticated`. It needs SELECT on both application tables and must either own the tables (with RLS enabled) or have an explicitly reviewed `BYPASSRLS` attribute. Browser roles remain revoked and no policies grant them access. Do not disable RLS or change grants as a diagnostic step. Connect with the same principal the API uses, run these read-only queries, and record results without printing the connection URL or credentials:

```sql
SELECT current_user AS current_database_user,
       session_user AS session_database_user,
       current_database() AS database_name;

SELECT rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb,
       rolcanlogin, rolreplication, rolbypassrls
FROM pg_roles
WHERE rolname IN (current_user, session_user, 'anon', 'authenticated')
ORDER BY rolname;

SELECT n.nspname AS schema_name, c.relname AS table_name,
       pg_get_userbyid(c.relowner) AS owner,
       c.relrowsecurity AS rls_enabled,
       c.relforcerowsecurity AS rls_forced
FROM pg_class AS c
JOIN pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND c.relname IN ('user_profiles', 'user_profile_roles')
ORDER BY c.relname;

SELECT grantee, table_name, privilege_type, is_grantable
FROM information_schema.role_table_grants
WHERE table_schema = 'public'
  AND table_name IN ('user_profiles', 'user_profile_roles')
ORDER BY table_name, grantee, privilege_type;

SELECT schemaname, tablename, policyname, roles, cmd, qual, with_check
FROM pg_policies
WHERE schemaname = 'public'
  AND tablename IN ('user_profiles', 'user_profile_roles')
ORDER BY tablename, policyname;

SELECT has_table_privilege(current_user, 'public.user_profiles', 'SELECT')
           AS can_select_profiles,
       has_table_privilege(current_user, 'public.user_profile_roles', 'SELECT')
           AS can_select_profile_roles,
       row_security_active('public.user_profiles'::regclass)
           AS profile_rls_active_for_current_user,
       row_security_active('public.user_profile_roles'::regclass)
           AS role_rls_active_for_current_user;

-- Execute as the actual runtime API principal. This checks effective access,
-- including RLS behavior, without exposing profile contents.
SELECT (SELECT count(*) FROM public.user_profiles) AS visible_profile_rows,
       (SELECT count(*) FROM public.user_profile_roles) AS visible_role_rows;
```

### Disposable PostgreSQL integration procedure

Use a dedicated **disposable local Supabase instance** with isolated test data. First confirm the target and current user, then upgrade to `head`, verify `alembic_version` is `0002_user_profiles`, and run `alembic check`. Create fresh Auth test accounts through the local Auth API; never reuse or delete existing accounts. For each new UUID, verify profile creation succeeds once; unknown Auth UUID, duplicate profile, invalid status, blank name, unsupported role, and duplicate role pair must fail. Insert both supported roles and verify both rows exist. Update the display name in a later transaction and verify `updated_at` advances while `created_at` remains unchanged; attempts to update `id` or `created_at` must fail. Delete one fresh profile and confirm role rows cascade, then delete a second fresh Auth account through the local Auth API and verify the profile cascade. Use a browser role connection to confirm SELECT is denied. Downgrade to `0001_empty_baseline` only after confirming the disposable database contains no other needed data, verify application tables/function are gone and `auth.users` remains, then upgrade again and run `alembic check`. Never run this destructive procedure on a shared or remote database.

The regular suite has no PostgreSQL service and does not run these checks. Offline SQL and SQLite baseline tests are not proof of PostgreSQL execution. PostgreSQL-aware validation is therefore an explicit local operational step; do not point it at an existing project database.

### Reusable integration test framework

Supported ordinary integration execution uses `./scripts/Invoke-IntegrationTests.ps1` from PowerShell in `apps/api`. The runner reads only `.env.integration`, validates its two required keys, rejects duplicates and unexpected keys, scopes integration variables to pytest execution, restores prior values in `finally`, and propagates pytest's exit code. It does not read `.env` or use stale integration settings. Destructive opt-in is set to `0`; pytest additionally requires `--run-integration`. Destructive migration lifecycle tests are unconditionally skipped and deferred. Ordinary test setup validates the dedicated local URL and pinned cluster identity before Alembic receives the explicit connection. Transactions roll back by default; committed audit tests clean up only their unique synthetic Auth identity. The session advisory lock coordinates cooperating integration runs only and does not prevent external database writers. Lock-loss recovery is not supported. For uv cache access issues, use `$env:UV_CACHE_DIR = "$env:LOCALAPPDATA\uv-dailychallenge-cache"`.

DC-63 automated checks use mocked Telegram transport plus this guarded local PostgreSQL runner; they never contact Telegram. The controlled live smoke test completed against the dedicated local instance, with publication and closure sent once and final dispatch processing zero events. See [Telegram Integration](08-Telegram-Integration.md#dc-63-live-validation-results-and-reproducible-procedure) for sanitized steps and results. The run left synthetic historical fixtures in that local database. Never substitute the remote development database or enable destructive tests for this procedure.

DC-69 adds a synthetic inbound-flow regression: issue and consume a private link, publish a participant-snapshot challenge through the Telegram adapter with mocked transport, persist the poll association, and process an answer, changed answer, withdrawal, duplicate, and stale update. A separate guarded PostgreSQL regression commits unique synthetic fixture rows, then starts a separate OS process. The child validates the dedicated database identity before access, replays the terminal receipt as a duplicate, and calls the existing inbound dispatch entry point; response fields, correctness, timestamps, history, and terminal inbox state remain unchanged. These synthetic fixtures remain in the dedicated local database because response history is append-only. Separate regressions cover webhook authentication and other invalid-event cases. Live inbound validation has not been performed; the product owner approved deferral to DC-70, the mandatory live gate before the student pilot. No live Telegram call, webhook change, or public ingress was used.

DC-69 validation used the verified `supabase_db_DailyChallenge` container and its independently pinned PostgreSQL identity. DC-72 adds `challenge_score_settlements` and `point_transactions` in revision `0017_scoring_ledger`. DC-73 adds the immutable validated poll association reference in revision `0018_inbound_poll_association` and implements provider-neutral challenge settlement at the staff API route. DC-74 adds immutable versioned badge definitions and awards in revision `0019_badges`, integrated atomically with settlement and reconciled only for an authorized retry of that settlement. DC-75 implements read-only staff group leaderboard and progress APIs using complete committed ledger evidence and group-scoped badge awards; no migration or pagination parameters are added. Automated synthetic coverage exercises aggregation, competition ties, historical snapshot participants, outcome rates, group and role boundaries, empty results, and incomplete-ledger failure. Validation results are recorded in the Unreleased changelog and Draft PR. Destructive tests remain disabled. Live inbound validation has not been performed; DC-70 remains the mandatory pre-pilot gate. No live webhook setting was changed.

DC-76 adds the guarded rollback-isolated `test_scoring_rewards_settlement_and_staff_reads_end_to_end` regression. It uses the existing synthetic challenge/publication fixtures and real response processor, settlement HTTP route, badge evaluation and leaderboard/progress HTTP routes. It validates correct, incorrect, changed, retracted and unanswered outcomes, a timely receipt processed after closure, exact zero-inclusive ledger rows, the five-correct group badge milestone, idempotent retry, historical group scope and response-field allowlists. Existing DC-72–75 PostgreSQL regressions are reused for constraints, authorization, strict receipt and sticky sequence safeguards, concurrency, atomic rollback and consistent read snapshots. This test adds no schema object or retained fixture. Leaderboard pagination remains outside the current POC requirement. Live inbound Telegram validation has not been performed; DC-70 remains the mandatory pre-pilot live validation gate.

DC-82 reuses the guarded response finalization, participation, group closure, messaging, scoring, reward and security regressions for end-to-end acceptance validation. Participation-v1 withdrawn and unanswered outcomes are actually finalized and settled, then checked for absence of both private intent types. The private explanation regression separately finalizes an incorrect answer after the frozen 60-minute personal delay with one of two eligible students answered, uses the manual outbox dispatcher and mocked Telegram transport, verifies the original recipient and a single delivery after rerun, and confirms scoring settlement/ledger evidence remains unchanged. PostgreSQL fixtures are synthetic and rollback-isolated. Validation passed with `uv lock --check`, Ruff lint and format, ordinary pytest (450 passed, 204 guarded skips), the guarded PostgreSQL runner (203 passed, 451 deselected), Alembic head verification (`0025_private_message_outbox`), offline SQL generation and the runner's metadata consistency check. Destructive tests remained disabled. Finalization and outbox dispatch are manual one-shot operations, so delivery timing depends on operator invocation and provider response and has no exact deadline guarantee. This automated coverage does not exercise live Telegram; DC-70 remains the mandatory live pre-pilot gate.

DC-54 challenge service checks use this same guarded runner and synthetic records. Do not load `.env.integration` into `DAILY_CHALLENGE_DATABASE_URL` or run standalone online Alembic commands with it: the ordinary runner scopes the approved test URL and pinned system identifier. Its migrations are non-destructive upgrades to current head inside the test fixture and its metadata comparison is part of the guarded integration setup.

`tests/integration_support/database.py` is the shared fail-closed target and connection helper for database integration tests. It reads only `DAILY_CHALLENGE_TEST_DATABASE_URL`; it does not call `get_settings()` and cannot fall back to the normal development URL. The URL must use PostgreSQL, username/database `postgres`, host exactly `127.0.0.1`, port `55322`, and no query or fragment parameters. `DAILY_CHALLENGE_RUN_INTEGRATION_TESTS=1` is mandatory. Migration lifecycle tests additionally require `DAILY_CHALLENGE_ALLOW_DESTRUCTIVE_TESTS=1`.

Pin `DAILY_CHALLENGE_TEST_POSTGRES_SYSTEM_IDENTIFIER` independently from the database URL. First inspect the local Docker container labels, compose working directory, and persistent volume with `docker inspect`; confirm they identify this repository's DailyChallenge project. Then capture the identifier directly from that container:

```powershell
docker exec supabase_db_DailyChallenge psql -U postgres -d postgres -Atc "SELECT system_identifier FROM pg_control_system();"
```

Set that value explicitly in ignored `.env.integration`. Pytest never learns or fills in the expected value. The system identifier is an identity safeguard, not authentication. Every newly established physical connection compares its live identifier and also checks current/session role, database name and `auth.users`; it fails closed if `pg_control_system()` is unavailable. Docker access is not needed during test execution.

#### Prepare the ignored local integration environment

After the controlled local instance is running, copy the example and fill in its URL from the local-only output of `supabase status`. Keep that output private:

```powershell
Set-Location apps/api
Copy-Item .env.integration.example .env.integration
# Edit .env.integration locally: set the 127.0.0.1:55322 URL; leave opt-ins at 0.
Get-Content .env.integration | ForEach-Object {
  if ($_ -match '^\s*([A-Z0-9_]+)=(.*)$') {
    Set-Item -Path "Env:$($Matches[1])" -Value $Matches[2]
  }
}
```

Do not obtain the expected identifier through the configured test URL. Capture it from the independently verified Docker container and copy the value explicitly into `.env.integration`:

```powershell
docker inspect supabase_db_DailyChallenge --format '{{json .Config.Labels}}'
docker inspect supabase_db_DailyChallenge --format '{{.Config.WorkingDir}}'
docker inspect supabase_db_DailyChallenge --format '{{json .Mounts}}'
docker exec supabase_db_DailyChallenge psql -U postgres -d postgres -Atc "SELECT system_identifier FROM pg_control_system();"
```

Reload `.env.integration` after saving. The example file is tracked and contains placeholders only; `.env.integration` is ignored. The normal `apps/api/.env` is never read by the integration helper and must remain unchanged.

#### Execute tests

Ordinary pytest runs unit tests only; integration items are skipped before fixture setup and never connect to a database. Supported PowerShell integration execution uses an isolated child process:

```powershell
uv run pytest
uv run pytest --collect-only -q
./scripts/Invoke-IntegrationTests.ps1
```

For non-destructive PostgreSQL integration tests, explicitly opt in. The session fixture verifies the target, upgrades the isolated database to Alembic head, and each test uses a rollback-only transaction except the audit timestamp test, which performs targeted cleanup for its unique synthetic Auth identity:

```powershell
$env:DAILY_CHALLENGE_RUN_INTEGRATION_TESTS = '1'
./scripts/Invoke-IntegrationTests.ps1
```

For the migration lifecycle test, which downgrades application tables and reapplies them, set the second opt-in and run only that test module:

```powershell
$env:DAILY_CHALLENGE_ALLOW_DESTRUCTIVE_TESTS = '1'
```

The lifecycle test accepts only the known baseline or DC-42 head, rejects unrelated public application objects and nonempty profile tables, takes an advisory lock, and fingerprints protected Supabase schemas and unmanaged public objects. It verifies identity before Alembic operations and verifies final state using a fresh connection. Restoration is attempted after test failure; if it fails, the original failure and recovery problem are reported. Never run a reset automatically. Stop test execution and inspect revision/schema state manually before any recovery command. Do not run another database process concurrently; parallel destructive runs are unsupported.

Expected privilege-denial assertions require PostgreSQL SQLSTATE `42501`; constraint and other errors are not accepted. Committed synthetic data cleanup must target only that test's generated UUID, preserve the original test failure, and report cleanup failure. Do not use table truncation or broad deletes.

Future database stories should reuse `integration_engine`, `migrated_integration_engine`, and `integration_session` from `tests/integration/conftest.py`, add the `integration` marker, and use unique synthetic data with rollback or targeted cleanup. Do not add another test URL fallback or duplicate migration/identity setup. `pytest` default behavior is a safety property; do not remove the collection-time skip.

Troubleshooting: a target rejection means check the exact host/port and that the expected system identifier was captured from this local instance. An identity query failure may mean the local `postgres` role cannot read `pg_control_system()`; do not bypass that check. If port 55322 is unavailable, do not point tests at another project: resolve the local port assignment and update the guard/config as one reviewed change. Do not enable Docker's unauthenticated TCP socket. Do not run `supabase db reset` as a test fixture.

## Code quality

Run these commands from `apps/api`:

```bash
uv sync --locked --python 3.11
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

Tests use fakes and do not require a live database, Supabase credentials, or external services. Dependencies are declared in `pyproject.toml` and resolved in `uv.lock`.

Revision `0006_questions_and_options` adds Question and QuestionOption persistence, historical class classification, lifecycle/immutability triggers, parent-row locking, deferred answer-set checks, partial uniqueness, RLS, and browser-role denial.

DC-51 adds staff-authenticated question-bank routes through `app.modules.questions`. The module uses the shared request-scoped SQLAlchemy session and stored Admin/Teacher dependencies. Catalog eligibility locks subject, topic, and class before question writes; option replacement commits atomically. Student-safe response schemas are isolated from staff answer-key responses. No migration or new dependency is required.

Revision `0007_challenges` implements the SQLAlchemy `Challenge` model and database-owned lifecycle rules, restrictive group/question/creator FKs, one challenge per group/date, RLS, and browser-role denial. Revisions `0008_challenge_participants`, `0009_message_outbox`, and `0010_outbox_refs` implement immutable eligibility snapshots and provider-neutral lifecycle outbox events. DC-59 implements disabled-by-default Telegram connectivity configuration: `DAILY_CHALLENGE_TELEGRAM_ENABLED` defaults false, `DAILY_CHALLENGE_TELEGRAM_BOT_TOKEN` is an optional `SecretStr` supplied only through server-side secret configuration, and `DAILY_CHALLENGE_TELEGRAM_TIMEOUT_SECONDS` defaults to 10 and is bounded from 1 to 30 seconds. From `apps/api`, an operator can run `uv run python -m app.modules.messaging.telegram_check` to explicitly invoke `getMe`; it prints only a numeric bot ID on success or a sanitized error code on failure. It accepts no token argument. No check runs at application startup. DC-60 implements group mapping in `0011_telegram_group_mappings`; DC-61 implements poll and group messaging operations, but no provider is registered automatically. DC-62 adds a separate one-shot command, `uv run python -m app.modules.messaging.telegram_dispatch`, which performs group → mapping → publication outbox locking, commits before provider I/O, and leaves ambiguous outcomes for operator reconciliation. It does not configure a background worker.
# Telegram mapping setup (DC-60)

Set the server-side `DAILY_CHALLENGE_TELEGRAM_ENABLED=true` and provide the bot token through the local secret environment described above before an Admin confirms a destination. The integration remains disabled unless explicitly enabled. Automated tests use mocked transports and do not require credentials or contact Telegram. The `0011_telegram_group_mappings` migration is applied through the normal Alembic workflow; never grant browser roles direct table access. DC-61's provider supports Regular Poll publication/closure and approved group messaging. DC-62 hands the destination captured under group → mapping → publication outbox locks to the adapter through a call-scoped `TelegramDispatchContext`; after claim commit, the adapter does not re-resolve it. Private messages remain unavailable pending secure student identity registration.

Alembic revision `0020_challenge_settings` adds validated lifecycle settings and publication snapshots while retaining legacy rows without backfilled policy values. DC-81 extends the existing `uv run python -m app.modules.messaging.telegram_dispatch` one-shot command to deliver staged participation encouragement and final group explanation. It captures the original Telegram destination under group → active mapping → outbox locks, commits before provider I/O, rechecks event readiness on each claim/retry, and records bounded outcomes. It adds no command, scheduler, worker, migration, or credential setting; automated delivery tests use mocked Telegram transport and guarded local PostgreSQL only.
