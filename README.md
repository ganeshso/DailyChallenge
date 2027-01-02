# Daily Challenge

A gamified learning platform that delivers daily learning challenges to students. The initial proof of concept focuses on Maths for Classes 3–5, with Telegram as the first messaging channel.

## Project status

- Repository bootstrap: in progress
- Initial implementation: in progress (DC-23/DC-24 frontend and DC-25 backend scaffold)
- Current delivery tracker: Jira project `DC`

## Technology stack

| Area             | Technology                                 |
| ---------------- | ------------------------------------------ |
| Web application  | Next.js, TypeScript, Tailwind CSS          |
| API              | Python, FastAPI, Pydantic v2               |
| Database         | Supabase PostgreSQL                        |
| ORM / migrations | SQLAlchemy 2.x / Alembic                   |
| Authentication   | Supabase Auth; API validates Supabase JWTs |
| Messaging        | Provider abstraction; Telegram first       |
| Testing          | pytest, Playwright                         |

## Repository layout

```text
apps/
  web/                 # Next.js application
  api/                 # uv-managed FastAPI application
docs/
  decisions/           # Architecture decision records
  changelog/           # Project change history
scripts/               # Developer and maintenance scripts
```

## Frontend setup

The frontend lives in `apps/web`. It currently provides the public landing-page scaffold; the staff dashboard architecture was approved by the product owner on 2 January 2027 and is documented in [Teacher Dashboard Design](docs/15-Teacher-Dashboard-Design.md) and [ADR-015](docs/decisions/ADR-015-teacher-dashboard-frontend-architecture.md). Start it locally from the repository root:

```bash
cd apps/web
cp .env.example .env.local
npm ci
npm run dev
```

Open `http://localhost:3000`; the public landing page stays available at `/` and staff sign-in is at `/staff/sign-in`. Configure the public Supabase URL/key and server-only FastAPI origin in `.env.local` using the placeholders in `.env.example`. From `apps/web`, run `npm test`, `npm run lint`, `npm run format:check`, `npm run typecheck`, and `npm run build` to verify changes. See [Frontend Setup](docs/12-Frontend-Setup.md) for configuration and security details.

## Backend setup

The FastAPI application lives in `apps/api`. Start it from the repository root:

```bash
cd apps/api
uv sync
cp .env.example .env  # PowerShell: Copy-Item .env.example .env
uv run uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs` for interactive API documentation. See [Backend Setup](docs/13-Backend-Setup.md) for settings, package layout, and code-quality commands.

### Prerequisites

- Git
- Node.js 20.9+ and npm ([Next.js system requirements](https://nextjs.org/docs/app/getting-started/installation#system-requirements))
- Python 3.11+
- uv
- A Supabase project (credentials must remain local and must never be committed)

### Environment variables

Copy each `.env.example` to the corresponding local environment file when its application is scaffolded. Never commit `.env`, `.env.local`, credentials, access tokens, or private keys.

## Product principles

1. Keep core challenge, participation, and scoring logic independent of messaging providers.
2. Start with a modular monolith; avoid premature microservices.
3. Use a manually approved question bank for the initial POC.
4. Keep student-facing APIs from exposing correct-answer flags.
5. Treat external messaging updates and notifications as idempotent operations.
6. Document architectural and database changes alongside implementation.

## Documentation

See [`docs/`](docs/) for requirements, architecture, database design, API design, security, deployment, and decisions.

## Work tracking

Implementation work is tracked in Jira under project key `DC`.

## Git workflow

The project follows a simplified GitFlow strategy with protected `main` and `develop` branches and pull-request-based integration. See [`docs/11-Git-Workflow.md`](docs/11-Git-Workflow.md) for branch naming, merge, release, and hotfix conventions.

## Continuous integration

GitHub Actions validates frontend and backend changes on pull requests and shared branches. See [`docs/14-CI-CD-Setup.md`](docs/14-CI-CD-Setup.md) for workflow triggers, checks, security settings, and local validation commands. Deployment/CD is not configured.
