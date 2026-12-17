# Daily Challenge

A gamified learning platform that delivers daily learning challenges to students. The initial proof of concept focuses on Maths for Classes 3–5, with Telegram as the first messaging channel.

## Project status

- Repository bootstrap: in progress
- Initial implementation: in progress (DC-23 frontend scaffold and DC-24 frontend foundation)
- Current delivery tracker: Jira project `DC`

## Technology stack

| Area | Technology |
|---|---|
| Web application | Next.js, TypeScript, Tailwind CSS |
| API | Python, FastAPI, Pydantic v2 |
| Database | Supabase PostgreSQL |
| ORM / migrations | SQLAlchemy 2.x / Alembic |
| Authentication | Supabase Auth; API validates Supabase JWTs |
| Messaging | Provider abstraction; Telegram first |
| Testing | pytest, Playwright |

## Repository layout

```text
apps/
  web/                 # Next.js application
  api/                 # FastAPI application
docs/
  decisions/           # Architecture decision records
  changelog/           # Project change history
scripts/               # Developer and maintenance scripts
```

## Initial setup

The frontend lives in `apps/web`. Start it locally from the repository root:

```bash
cd apps/web
npm install
npm run dev
```

Open `http://localhost:3000`. From `apps/web`, run `npm run lint`, `npm run format:check`, `npm run typecheck`, and `npm run build` to verify changes. See [Frontend Setup](docs/12-Frontend-Setup.md) for formatting, styling, and command details. The API scaffold and its setup instructions will be added as that work begins.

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
