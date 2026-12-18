# Backend Setup

The Daily Challenge API is a Python 3.11+ FastAPI application managed with uv. It provides Pydantic v2 settings, an application factory, a central `/api/v1` router, process health, and lazy SQLAlchemy 2.x connectivity to Supabase PostgreSQL using psycopg 3. Authentication and business feature functionality are separate implementation stories.

## Structure

```text
apps/api/
  app/
    api/v1/health.py
    core/config.py
    core/database.py
    db/base.py
    db/model_registry.py
    main.py
  alembic/
    env.py
    versions/0001_empty_baseline.py
  alembic.ini
  tests/
    test_database.py
    test_health.py
    test_models_and_migrations.py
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

## Settings and Supabase connection

`app.core.config.Settings` reads environment variables with the `DAILY_CHALLENGE_` prefix and also loads `.env` from the API working directory. The required database setting is:

| Variable | Purpose |
| --- | --- |
| `DAILY_CHALLENGE_DATABASE_URL` | PostgreSQL URI for the existing Supabase project |
| `DAILY_CHALLENGE_SUPABASE_URL` | Supabase project origin used to derive JWT issuer and JWKS endpoint |
| `DAILY_CHALLENGE_SUPABASE_JWT_AUDIENCE` | Expected JWT audience; defaults to `authenticated` |

In the Supabase dashboard, open **Project Settings → Database → Connection string**, choose URI format, and copy the URI to `apps/api/.env`. Use the exact host, port, username, and database Supabase provides. If the password contains URI-reserved characters, percent-encode them. The checked-in `.env.example` uses placeholders only; never commit `.env`, credentials, or a real project URI.

The API uses SQLAlchemy 2.x and psycopg 3. `core/database.py` creates a cached engine only when a session or the database health route is requested. Creating the engine does not open a connection, and importing the application does not contact PostgreSQL. Connection attempts use a 10-second timeout, `pool_pre_ping` checks pooled connections before reuse, SQL parameters are hidden, and each request session is closed during dependency cleanup. Failed connectivity checks log a sanitized message and exception type only; exception messages and tracebacks are omitted because they may contain connection details.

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

The initial revision `0001_empty_baseline` deliberately creates no domain tables. No domain models exist in this story's scope. Alembic records the applied revision in its own `alembic_version` table.

Run commands from `apps/api`, with `DAILY_CHALLENGE_DATABASE_URL` configured in `.env` or the process environment. On a new development database, apply the checked-in empty baseline first. After adding model classes, generate and inspect a revision before applying it:

```bash
# Initialize a new development database with the empty baseline.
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

## Code quality

Run these commands from `apps/api`:

```bash
uv sync --locked --python 3.11
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

Tests use fakes and do not require a live database, Supabase credentials, or external services. Dependencies are declared in `pyproject.toml` and resolved in `uv.lock`.
