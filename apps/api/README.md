# Daily Challenge API

FastAPI backend scaffold for the Daily Challenge modular monolith. This scaffold provides environment-based settings and a central `/api/v1` router; feature routes will be added in their respective modules.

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
