# Daily Challenge API

## One-shot lifecycle automation

DC-87 to DC-89 add and validate `uv run python -m app.modules.automation.run_once`. It exits without database access unless `DAILY_CHALLENGE_AUTOMATION_ENABLED=true`. Enabled runs require the separately scoped `DAILY_CHALLENGE_AUTOMATION_DATABASE_URL` and Telegram bot identity. The runner takes a PostgreSQL advisory lock, uses five-second statement and lock timeouts, and runs one pass in publication, proof, poll-answer, poll-state, finalization/closure, authorized settlement, and outbox order. Settlement reuses the scoring transaction service and current human schedule grant; outbox dispatch shares the configured Telegram provider and makes at most one delivery attempt per pass. DC-89 validates the same scheduled challenge through successive runner invocations: authorized publication and poll association, authenticated correct/incorrect answers, finalization, early closure, confirmed poll closure, authorized 10/0 settlement and Daily Star, eligible final group/private messages, and duplicate-free reruns. The guarded fixtures roll back and use mocked Telegram; DC-76/DC-82 and DC-85 to DC-88 tests retain separate recovery and security coverage. DC-70 remains the mandatory live pre-pilot gate. The runner does not start with FastAPI. See [Backend Setup](../../docs/13-Backend-Setup.md) for operation and recovery.

FastAPI backend for the Daily Challenge modular monolith. Telegram inbound webhook intake is disabled by default. DC-65 provides `POST /api/v1/webhooks/telegram`, durable inbox deduplication, and the manual one-shot handoff described in the repository documentation. It does not register a live Telegram webhook or process identity links or votes.

## Prerequisites

- Python 3.11 or newer
- [uv](https://docs.astral.sh/uv/)

## Install and run

From the repository root:

```bash
cd apps/api
uv sync
Copy-Item .env.example .env  # PowerShell
# cp .env.example .env        # macOS/Linux
uv run uvicorn app.main:app --reload
```

The interactive Swagger UI is at [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs), and the OpenAPI schema is at [http://127.0.0.1:8000/openapi.json](http://127.0.0.1:8000/openapi.json). `GET /api/v1/health` returns `{"status":"ok"}` to report that the API process is available; it does not check external services.

## Configuration

Settings use the `DAILY_CHALLENGE_` environment variable prefix. Copy `.env.example` to `.env` for local development. Set `DAILY_CHALLENGE_DATABASE_URL` to the PostgreSQL URI for the existing Supabase project. In the Supabase dashboard, open **Project Settings → Database → Connection string**, select URI format, and copy the value into the local `.env`; never put the real value in `.env.example` or source control. If a password contains URI-reserved characters, percent-encode it before using it in the URL.

The API uses SQLAlchemy 2.x with psycopg 3. Its engine is created only when a database session or database health check is requested; importing the application does not open a connection. Connection attempts time out after 10 seconds. `GET /api/v1/health` remains a process-only check. Use `GET /api/v1/health/database` to run `SELECT 1`; it returns `200 {"status":"ok"}` or a sanitized `503 {"status":"unavailable"}` without exposing driver errors or connection details. Failed checks log only the exception type, not its message or traceback.

For protected routes, `app.modules.auth.dependencies.get_current_user` verifies Supabase ES256 Bearer tokens through the project's JWKS endpoint using the verification primitives in `app.core.security`. Configure `DAILY_CHALLENGE_SUPABASE_URL` and, if needed, `DAILY_CHALLENGE_SUPABASE_JWT_AUDIENCE` in `.env`. The dependency returns a user ID from the verified `sub` claim and does not interpret provider roles as application roles. See [Security Design](../../docs/09-Security-Design.md) and [Backend Setup](../../docs/13-Backend-Setup.md).

`GET /api/v1/users/me` returns the caller's active profile and database-stored roles. `PATCH /api/v1/users/me` updates only that profile's display name. Use `app.modules.users.services.require_roles(ApplicationRole.ADMIN)` or the corresponding Teacher role dependency for staff-only operations. Missing or inactive profiles are forbidden; JWT role claims and client-supplied IDs/roles are not used for authorization. See [API Documentation](../../docs/06-API-Documentation.md#user-profiles).

DC-54 adds staff challenge management at `/api/v1/challenges`. Admins can access all groups; Teachers are restricted to owned groups. Draft creation and editing validate current group/question/catalog eligibility and timezone-aware close times. The challenge date and deadline must be on the same day in the stored timezone. A timezone-only edit preserves the deadline instant and revalidates its local day; publication is allowed only on the challenge's local date. Challenge writes follow the documented student, group, catalog, question, challenge row lock order. The response omits question content and answer keys. DC-55 adds immutable participant snapshot persistence, a caller-transaction-owned staging helper, and roster revalidation under the ordered locks. DC-57 publishes a challenge, writes its complete eligible snapshot, changes lifecycle state, and inserts a provider-neutral outbox event in one transaction. Closure and its event are also atomic. These API operations report database lifecycle state, not provider delivery confirmation.

DC-86 adds one explicitly approved publication schedule per draft challenge at `/api/v1/challenges/{challenge_id}/publication-schedule`. The API supports retrieve, modify/reapprove, pause, resume, cancel and automation-grant revocation. Defaults are 17:00 Asia/Kolkata and 15 minutes of missed-publication grace. Draft changes to question, group, date, close time or frozen lifecycle settings invalidate schedule approval. The internal bounded `app.modules.challenges.scheduling.publish_due_schedules` service performs mapping preflight outside the transaction and reuses the existing atomic publication, participant snapshot and outbox transaction. It scans no more than 100 schedules and publishes no more than 10 per pass. No recurring runner or external scheduler is included; no operation runs at API startup.

DC-56 adds the provider-neutral async `MessagingProvider` protocol and typed contracts in `app.modules.messaging`, plus an in-memory `FakeMessagingProvider` for tests. The poll request only accepts student-visible question/options fields; it rejects answer-key metadata. Provider failures have sanitized stable codes, and unknown delivery outcome is not considered safely retryable. Fake idempotency and references are deterministic only within the lifetime of one provider instance. No provider is registered in production. DC-57 provides the manually invoked dispatcher; callers inject the provider explicitly. The successful publication poll reference is stored in the outbox so a later close event can resolve it.

DC-59 adds Telegram settings and a manually invoked `getMe` connectivity check. DC-62 adds a separate one-shot outbox dispatch command. Telegram is disabled by default, and settings or imports never call Telegram. To check a locally configured bot, set `DAILY_CHALLENGE_TELEGRAM_ENABLED=true` and `DAILY_CHALLENGE_TELEGRAM_BOT_TOKEN` in your private `apps/api/.env`, then run from `apps/api`:

```powershell
uv run python -m app.modules.messaging.telegram_check
```

The command accepts no arguments and prints only `Telegram connectivity verified (bot id: 123456789).` on success. A controlled failure prints a sanitized code such as `Telegram connectivity failed: configuration_error.` and returns a nonzero exit code. Disable the integration by setting `DAILY_CHALLENGE_TELEGRAM_ENABLED=false`; an empty token is valid while disabled. When enabled, blank or malformed tokens fail before network I/O. Keep the token in a local secret store or ignored `.env`; never place it in source control, command arguments, logs, or tickets. DC-61 adds an explicitly injected Telegram provider for regular poll publication, historical poll closure, and approved group messages. DC-62's one-shot dispatch command uses the group → mapping → publication outbox lock order and passes the captured destination internally after claim commit. It validates the enabled flag and token before opening a database session; invalid configuration exits without claiming outbox rows or changing attempts. Closure references are validated against their challenge before claim, and invalid references remain pending. From `apps/api`, run `uv run python -m app.modules.messaging.telegram_dispatch` to process due events once. It is not an application startup hook or worker; unknown outcomes remain for operator reconciliation. Private messages remain unavailable until secure student identity registration exists. Tests use mocked transport only; live connectivity was not exercised by the automated suite.

DC-63 live validation completed on 2026-12-24 against the dedicated local Supabase database and private Telegram test group. The Admin-only mapping API registered the verified destination; challenge publication stored an immutable three-participant snapshot and sent exactly one poll (one attempt, provider reference persisted). Correct content and option order, absence of correctness data and explanations, adult voting, and a single visible poll were confirmed. Authenticated challenge closure dispatched from a fresh Python process and closed the original poll (one attempt, original reference preserved; further voting was prevented). A final dispatcher invocation processed zero events; attempt counts and delivery timestamps stayed unchanged, with zero unresolved events. The test used real local Supabase ES256 JWT verification and synthetic fixtures. Synthetic historical fixtures remain in the dedicated local database. Do not put identifiers, credentials, provider references, or participant details in logs or documentation. Automated tests remain isolated from Telegram through mocked transport. See [Telegram Integration](../../docs/08-Telegram-Integration.md#dc-63-live-validation-results-and-reproducible-procedure) for safeguards and procedure.

To verify local connectivity, start the API and request `http://127.0.0.1:8000/api/v1/health/database`. If it reports unavailable, verify that `.env` is in `apps/api`, the variable name is exactly `DAILY_CHALLENGE_DATABASE_URL`, the URI is copied completely, the password is URI-encoded, the selected Supabase host and port match the connection type, and the network allows that host and port. Supabase direct connections may require IPv6-capable networking; choose the project's session pooler URI when direct connectivity is unavailable. Keep `.env` private and rotate the database password if it is exposed.

## Code quality

Run these from `apps/api`:

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The application debug setting defaults to `false`. It is only enabled when explicitly configured, not automatically for production. Tests use pytest and Starlette's `TestClient` with its current `httpx2` backend.

API modules and shared settings live under `app/`. Versioned HTTP routes are collected in `app/api/v1/router.py` and included centrally at `/api/v1`. Add feature logic to its module rather than putting business logic in route handlers. See [Backend Setup](../../docs/13-Backend-Setup.md) and [System Architecture](../../docs/03-System-Architecture.md).

## SQLAlchemy models and migrations

Feature models subclass `app.db.base.Base`. Alembic discovers them through `app/db/model_registry.py`. Models use the default-schema representation for the configured `public` schema. Alembic autogeneration compares registered application tables only, ignoring Supabase schemas and unmanaged objects inside `public`; explicit external FK targets such as `auth.users` remain intact. Revision `0002_user_profiles` follows the empty baseline. It creates profiles keyed by verified Supabase subject and separate, explicit `admin` and `teacher` assignments. Authentication creates neither. The profile API and reusable stored-role checks are implemented in the users module.

Revision `0003_students_and_classes` adds the minimal `Student` and canonical `AcademicClass` models, seeds grades 3–5, and enables RLS with direct browser-role privileges revoked. DC-45 adds the authenticated class and shared student roster APIs using stored Admin/Teacher roles. Revision `0004_groups_and_memberships` adds registered `LearningGroup` and `GroupMembership` persistence, restrictive foreign keys, partial active-membership indexes, immutable audit fields, and RLS with browser-role privileges revoked. DC-47 adds `/api/v1/groups` and membership endpoints. Admins manage all groups; Teachers manage only groups they own. Membership leave preserves inactive history, and rejoining creates a new row. Active group, class, and student lifecycle checks use transaction-scoped PostgreSQL row locks. Request schemas reject client ownership, role, and audit fields; responses expose only group and roster fields needed by callers.

Revision `0005_subjects_and_topics` adds registered Subject, Topic, and TopicAcademicClass persistence with case-insensitive catalog indexes, restrictive grade associations, seeded Mathematics topics for existing grades 3–5, audit triggers, RLS, and browser-role privilege revocation. DC-49 adds `/api/v1/subjects` and `/api/v1/topics` endpoints with stored Admin/Teacher authorization, class applicability filters, and transaction-safe lifecycle checks. Only Admin can write subjects; Admin and Teacher can manage topics and class associations.

From `apps/api`, confirm `DAILY_CHALLENGE_DATABASE_URL` targets a **disposable local Supabase** instance before running online commands. Verify that `auth.users(id uuid PRIMARY KEY)`, `anon` and `authenticated` exist. The migration principal needs schema usage, REFERENCES on the Auth key, public schema creation rights and PL/pgSQL. Never create Auth objects with Alembic. The runtime API principal is a trusted server-side role, separate from browser roles; it must have profile/role SELECT privileges and table-owner or deliberate `BYPASSRLS` behavior because no RLS policies are defined. Do not weaken RLS or browser restrictions to make runtime queries work. Run the read-only diagnostics in [Backend Setup](../../docs/13-Backend-Setup.md#profile-database-access-diagnostics).

```bash
# Inspect offline, then apply locally.
uv run alembic upgrade head --sql
uv run alembic upgrade head
uv run alembic current
uv run alembic check
```

Use a local test account created through Supabase Auth. As table owner, insert a profile using its UUID and a display name. Confirm active status and zero assignments. Check that duplicate and unknown IDs, blank names, invalid statuses, duplicate assignments and unsupported roles fail. Both supported roles should coexist. Update the name in a later transaction and verify only `updated_at` changes among audit fields. Verify browser roles lack access. Delete the test account through Auth and confirm both cascades.

On that disposable instance only, `uv run alembic downgrade 0001_empty_baseline` destroys profile and role data. Confirm the two tables and profile audit function are gone and Auth is intact, then upgrade again. Automated tests use metadata, mocked sessions, offline PostgreSQL SQL and SQLite for the empty baseline only; PostgreSQL constraint and principal checks require the documented opt-in disposable database procedure.

Review every generated revision before applying it. `DAILY_CHALLENGE_DATABASE_URL` comes from the same `.env`/settings as the API; no database URL is stored in `alembic.ini`. `uv run alembic upgrade head --sql` renders offline SQL without connecting. See [Backend Setup](../../docs/13-Backend-Setup.md) for more details.

## Isolated local Supabase for PostgreSQL integration

The repository-root `supabase/` project is reserved for DailyChallenge integration work and uses a separate port range so it can coexist with other local Supabase projects. It requires Docker Desktop/Engine and Supabase CLI v2.117.0 or compatible. Start, inspect status, and stop only this project from the repository root:

```powershell
supabase start
supabase status
supabase stop
```

The local API is at `http://127.0.0.1:55321`, PostgreSQL at `127.0.0.1:55322`, Studio at `http://127.0.0.1:55323`, and the local email UI at `http://127.0.0.1:55324`. Analytics is disabled and requires a controlled DailyChallenge restart to take effect; do not restart other Supabase projects. Read `supabase status` locally to obtain connection details; never paste its credential-bearing output into tickets, logs, or chat. Do not run `supabase link` for this local project or expose Docker's unauthenticated TCP endpoint.

The supported ordinary PostgreSQL integration command is `./scripts/Invoke-IntegrationTests.ps1`. It loads only `.env.integration`, scopes integration variables to the test execution, validates the dedicated endpoint and pinned cluster identity, and explicitly disables destructive execution. It restores prior process environment values in `finally`. Plain pytest requires `--run-integration` plus its environment opt-in; destructive marked tests are always skipped. Tests use rollback-only transactions or unique synthetic Auth rows with targeted cleanup. Migration lifecycle testing is deferred until schema preflight, recovery, and lock-loss safety are complete. If the default uv cache is inaccessible, set `$env:UV_CACHE_DIR` to `$env:LOCALAPPDATA\uv-dailychallenge-cache`.

Before enabling destructive integration tests, verify Docker container labels, compose working directory and persistent volume, then obtain the PostgreSQL system identifier directly from `supabase_db_DailyChallenge` as documented in Backend Setup. The identifier is not a credential. If lifecycle recovery reports failure, stop test execution and inspect database identity, `alembic current`, profile tables, trigger/function and table contents manually; do not reset the database or retry until the state is understood.

Alembic remains authoritative for DailyChallenge application tables. Supabase CLI migrations and seeds are disabled in `supabase/config.toml`; do not add application schema files under `supabase/migrations`. The local project does not change the existing API `.env`. Integration tests require a separate `DAILY_CHALLENGE_TEST_DATABASE_URL`, explicit opt-in, the exact loopback host/port and a pinned PostgreSQL system identifier. They never fall back to `DAILY_CHALLENGE_DATABASE_URL`. Migration lifecycle tests require a second destructive opt-in. The framework and DC-42 integration tests are implemented; they are skipped by default and do not connect during ordinary pytest runs.

Revision `0006_questions_and_options` adds Question and QuestionOption persistence. Questions retain a required academic class, restrictive topic/class/author references, and a database-enforced lifecycle. Published content is immutable and archived records retain a valid answer set. Parent-row locking and deferred PostgreSQL constraints validate option mutations at commit; a partial unique index permits one correct answer. RLS and browser-role access restrictions match prior modules.

DC-51 adds staff-only `/api/v1/questions` endpoints. Admins manage all questions; Teachers edit their own draft/in-review content and archive their own published questions, while Admins and Teachers can review any in-review question. Creation and classification changes validate active subject/topic/class applicability with catalog row locks. Option replacement is atomic. Staff responses explicitly include correctness and explanation fields; reusable student-safe schemas exclude them and no student question endpoint is exposed. See [API Documentation](../../docs/06-API-Documentation.md#teacher-question-bank).

Revision `0007_challenges` persists daily challenges and enforces lifecycle integrity, retained references, timezone-aware timestamps, RLS, and browser-role restrictions. Revision `0008_challenge_participants` persists immutable eligible-student snapshots, with deferred database checks requiring snapshot rows and publication state to commit together. Revision `0009_message_outbox` persists provider-neutral lifecycle events and their manual delivery state; revision `0010_outbox_refs` enforces nonblank stored poll references and requires one for sent publication events. Revision `0011_telegram_group_mappings` persists Admin-confirmed, RLS-protected Telegram group mappings. Publication, snapshot insertion, and event creation commit atomically; first-time closure and its event do as well. Mapping management does not dispatch outbox events.

DC-72 adds `challenge_score_settlements` and the zero-inclusive immutable `point_transactions` ledger in Alembic revision `0017_scoring_ledger`. DC-73 adds manual settlement and DC-74 adds immutable versioned badge definitions and award evidence in revision `0019_badges`, evaluated atomically under the learning-group lock. DC-75 adds read-only staff leaderboard and progress APIs from settled participant, ledger, and badge evidence. Settlement, ledger, definitions, and awards enable RLS, revoke browser-role privileges, and reject updates/deletes. Badge awards add no points; no student-facing badge API is provided.
