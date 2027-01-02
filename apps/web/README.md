# Daily Challenge Web Frontend

This Next.js app preserves the public student-facing landing page and provides the DC-91 staff sign-in and protected application shell. Staff access uses Supabase Auth and is confirmed through FastAPI `GET /api/v1/users/me`; future management and reporting screens remain deferred to DC-92–DC-95. The approved design is documented in [Teacher Dashboard Design](../../docs/15-Teacher-Dashboard-Design.md) and [ADR-015](../../docs/decisions/ADR-015-teacher-dashboard-frontend-architecture.md).

## Run locally

Prerequisites: Node.js 20.9 or newer and npm.

From the repository root:

```bash
cd apps/web
cp .env.example .env.local
npm ci
npm run dev
```

Open [http://localhost:3000](http://localhost:3000).

## Commands

Run these from `apps/web`:

- `npm run lint` — check code with ESLint.
- `npm test` — run authentication, API-client, and landing-page component tests.
- `npm run test:watch` — run the tests in watch mode.
- `npm run format` — format files with Prettier.
- `npm run format:check` — verify formatting without changing files.
- `npm run typecheck` — check TypeScript.
- `npm run build` — create the production build.

Copy `.env.example` to `.env.local` and set the public Supabase project URL and anon/publishable key. Set `DAILY_CHALLENGE_API_ORIGIN` to the FastAPI origin (local default example: `http://127.0.0.1:8000`). The browser calls the same-origin `/api/v1` path; Next.js rewrites that path server-side. `DAILY_CHALLENGE_API_ORIGIN` is server-only. Never set a service-role key in `NEXT_PUBLIC_*` variables.

See the [Frontend Setup guide](../../docs/12-Frontend-Setup.md) for environment, routing, and security details.
