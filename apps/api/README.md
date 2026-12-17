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

Settings use the `DAILY_CHALLENGE_` environment variable prefix. Copy `.env.example` to `.env` for local development; the example contains only non-secret defaults. Keep credentials out of source control and add integrations only in their planned stories.

## Code quality

Run these from `apps/api`:

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The application debug setting defaults to `false`. It is only enabled when explicitly configured, not automatically for production. Tests use pytest and Starlette's `TestClient` with its current `httpx2` backend.

API modules and shared settings live under `app/`. Versioned HTTP routes are collected in `app/api/v1/router.py` and included centrally at `/api/v1`. Add feature logic to its module rather than putting business logic in route handlers. See [Backend Setup](../../docs/13-Backend-Setup.md) and [System Architecture](../../docs/03-System-Architecture.md).
