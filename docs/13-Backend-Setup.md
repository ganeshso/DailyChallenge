# Backend Setup

The Daily Challenge API is a Python 3.11+ FastAPI application managed with uv. The current scaffold provides Pydantic v2 settings, OpenAPI metadata, and an empty central `/api/v1` router. No health endpoint, database connection, authentication, or feature behavior is included in this subtask.

## Structure

```text
apps/api/
  app/
    api/v1/router.py   # Central version 1 API router
    core/config.py     # Environment-based settings
    modules/           # Feature packages are added with their stories
    main.py            # Application factory and ASGI entry point
  .env.example         # Non-secret local defaults
  pyproject.toml       # Dependencies and Ruff configuration
  uv.lock              # Resolved dependencies
```

Keep HTTP route registration in the central versioned router. Feature routes, schemas, services, repositories, and models belong within their feature module boundaries. Keep business logic out of route handlers. Add module packages as the corresponding feature work starts; avoid placeholder files for future modules.

## Prerequisites and local setup

- Python 3.11 or newer
- uv

From the repository root:

```bash
cd apps/api
uv sync
cp .env.example .env  # PowerShell: Copy-Item .env.example .env
uv run uvicorn app.main:app --reload
```

The API runs at `http://127.0.0.1:8000`. FastAPI serves interactive documentation at `/docs` and its OpenAPI schema at `/openapi.json`.

## Settings

`app.core.config.Settings` reads environment variables with the `DAILY_CHALLENGE_` prefix and also loads `.env` for local development. Defaults are safe for local development. `.env.example` contains only non-secret values. Do not add credentials to source control.

The application factory in `app.main` supplies the configured application name, version, and debug value to FastAPI and registers the central router under `/api/v1`. Debug defaults to `false`; production does not enable it automatically. Future endpoints should be added through the central router or a feature router included by it.

## Health endpoint

`GET /api/v1/health` returns HTTP 200 with the small response schema:

```json
{"status": "ok"}
```

This process-level check does not connect to the database or check authentication, messaging, or other external services. It appears in Swagger UI and the generated OpenAPI schema.

## Code quality

Run these commands from `apps/api`:

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The `dev` dependency group provides pytest, `httpx2` for Starlette's current FastAPI `TestClient`, and Ruff linting and formatting. Tests run without a database, secrets, or external services. Dependencies are declared in `pyproject.toml` and resolved in `uv.lock`; use `uv sync` after changing the dependency manifest.
