# Backend Setup

The Daily Challenge API is a Python 3.11+ FastAPI application managed with uv. It provides Pydantic v2 settings, an application factory, a central `/api/v1` router, process health, and lazy SQLAlchemy 2.x connectivity to Supabase PostgreSQL using psycopg 3. Authentication and business feature functionality are separate implementation stories.

## Structure

```text
apps/api/
  app/
    api/v1/health.py
    core/config.py
    core/database.py
    main.py
  tests/
    test_database.py
    test_health.py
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

## Code quality

Run these commands from `apps/api`:

```bash
uv sync --locked --python 3.11
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

Tests use fakes and do not require a live database, Supabase credentials, or external services. Dependencies are declared in `pyproject.toml` and resolved in `uv.lock`.
