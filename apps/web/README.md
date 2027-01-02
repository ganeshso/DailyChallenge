# Daily Challenge Web Frontend

This Next.js app currently provides a student-facing landing page for daily maths challenges for Classes 3–5. It has no staff authentication or backend integration. The accepted staff architecture and wireframes are documented in [Teacher Dashboard Design](../../docs/15-Teacher-Dashboard-Design.md); [ADR-015](../../docs/decisions/ADR-015-teacher-dashboard-frontend-architecture.md) was accepted by the product owner on 2 January 2027.

## Run locally

Prerequisites: Node.js 20.9 or newer and npm.

From the repository root:

```bash
cd apps/web
npm install
npm run dev
```

Open [http://localhost:3000](http://localhost:3000).

## Commands

Run these from `apps/web`:

- `npm run lint` — check code with ESLint.
- `npm run format` — format files with Prettier.
- `npm run format:check` — verify formatting without changing files.
- `npm run typecheck` — check TypeScript.
- `npm run build` — create the production build.

See the [Frontend Setup guide](../../docs/12-Frontend-Setup.md) for project structure, styling conventions, and setup details.
