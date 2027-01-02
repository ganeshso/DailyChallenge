# Frontend Setup

The Next.js app preserves the public landing page and now includes the DC-91 staff sign-in and protected shell. Staff content is withheld until Supabase session and active Admin/Teacher profile checks complete through FastAPI. The accepted architecture and wireframes are in [Teacher Dashboard Design](15-Teacher-Dashboard-Design.md) and [ADR-015](decisions/ADR-015-teacher-dashboard-frontend-architecture.md). Management and reports remain future DC-92–DC-95 work.

The Daily Challenge web app uses the existing Next.js, React, TypeScript, and Tailwind stack. It preserves the public student-facing landing page and includes a Supabase Auth staff sign-in and protected application shell. The protected shell requires an active stored Admin/Teacher profile confirmed by FastAPI before displaying staff content.

## Prerequisites

- Node.js 20.9 or newer and npm. See the [Next.js system requirements](https://nextjs.org/docs/app/getting-started/installation#system-requirements).
- Git and a checkout of this repository.

## Structure

```text
apps/web/
  README.md               # Frontend-specific setup and commands
  public/                 # Static assets
  .env.example            # Public Supabase settings and server API origin placeholder
  src/
    app/
      page.tsx            # Public landing page (unchanged)
      staff/
        layout.tsx        # Supabase Auth provider
        sign-in/          # Staff sign-in
        (protected)/      # Profile-authorized shell and staff home
    components/
      auth/               # Session/profile verification and route gate
      layout/             # Responsive staff application shell
    lib/
      api/                # Same-origin, no-store FastAPI client
      auth/               # Supabase browser client and profile contract
  eslint.config.mjs       # Next.js ESLint configuration
  next.config.ts          # Next.js and Turbopack configuration
  components.json         # shadcn/ui generator paths and theme settings
  package.json            # npm scripts and dependencies
  tsconfig.json           # TypeScript settings and @/* alias
```

## Local environment and API proxy

From `apps/web`, create a local environment file from the placeholder example:

```powershell
Copy-Item .env.example .env.local
```

Set `NEXT_PUBLIC_SUPABASE_URL` and `NEXT_PUBLIC_SUPABASE_ANON_KEY` to the public project URL and anon/publishable key. These values allow the browser to use Supabase Auth; never add a service-role key or private credentials. The browser API path defaults to `NEXT_PUBLIC_API_BASE_URL=/api/v1` and must remain same-origin. Set server-only `DAILY_CHALLENGE_API_ORIGIN` to the FastAPI origin; local development may use `http://127.0.0.1:8000`, while non-loopback origins require HTTPS. Next.js rewrites `/api/v1/*` to that configured origin and forwards the bearer header. Missing API-origin configuration disables the rewrite and staff API calls cannot succeed.

This same-origin proxy avoids browser CORS for the staff API. If a future deployment intentionally calls FastAPI cross-origin, configure only the exact web origin, required methods, and `Authorization`/`Content-Type` headers; do not use wildcard origins with credentials.

The App Router lives under `src/app`; shared layout components belong in `src/components/layout`, and generated reusable UI components belong in `src/components/ui`. Imports using `@/*` resolve from `src/`. Pages and layouts remain React Server Components unless interactivity requires a client component.

## Styling and components

Tailwind CSS v4 is imported once in `src/app/globals.css` and compiled through the `@tailwindcss/turbopack` loader configured in `next.config.ts`. Keep shared design values as CSS custom properties in `:root` and expose Tailwind utilities through `@theme inline`. The current semantic tokens are background, foreground, primary, secondary, muted, border, card, and accent. Use these tokens rather than repeating raw palette values across the app.

`components.json` prepares the `src/components/ui`, `src/lib`, and `src/hooks` aliases and CSS variable theme for future shadcn/ui components. The CLI and component packages are not installed, and no unused UI components are included. Add a component only when a feature needs it.

The root layout in `src/app/layout.tsx` sets the page language and shared metadata title and description. Keep route specific metadata with the relevant route. The landing page uses semantic landmarks, a single primary heading, responsive Tailwind utilities, and a visible focus style. Prefer local/system typography unless a product need justifies a font dependency.

## Install and run

From the repository root:

```bash
cd apps/web
cp .env.example .env.local
npm ci
npm run dev
```

Open [http://localhost:3000](http://localhost:3000) to view the landing page.

## Available commands

Run these from `apps/web`:

| Command                | Purpose                                                              |
| ---------------------- | -------------------------------------------------------------------- |
| `npm run dev`          | Start the local development server.                                  |
| `npm run lint`         | Run ESLint.                                                          |
| `npm test`             | Run auth, API client, and public landing component regressions once. |
| `npm run test:watch`   | Run Vitest in watch mode.                                            |
| `npm run format`       | Format frontend files with Prettier.                                 |
| `npm run format:check` | Check formatting without changing files.                             |
| `npm run typecheck`    | Check TypeScript without emitting files.                             |
| `npm run build`        | Create the production build.                                         |
| `npm run start`        | Serve the production build after running `npm run build`.            |

ESLint checks code quality; Prettier owns formatting. Run both `npm run lint` and `npm run format:check` before opening the Story pull request.

### Existing formatting backlog candidate

The repository-wide check currently reports nine unchanged scaffold files:
`apps/web/.prettierrc.json`, `apps/web/AGENTS.md`, `apps/web/components.json`,
`apps/web/eslint.config.mjs`, `apps/web/src/app/globals.css`,
`apps/web/src/app/layout.tsx`, `apps/web/src/app/page.tsx`,
`apps/web/src/components/layout/site-header.tsx`, and `apps/web/tsconfig.json`.
These files are byte-for-byte unchanged from `develop`. Track consistent
formatting of the existing scaffold as a separate maintenance backlog
candidate; DC-91 changed and added files pass the targeted Prettier check.

## Dependencies and environment

The scaffold pins Next.js and `eslint-config-next` to 16.5.3, with React and React DOM 19.3.1. TypeScript and Tailwind CSS versions are recorded in `apps/web/package.json` and locked in `apps/web/package-lock.json`.

The public landing page needs no environment variables. Staff authentication requires the public Supabase settings and server-only FastAPI origin above. Keep tokens in the Supabase SDK-managed session; the API client attaches them only to same-origin `/api/v1` requests, uses `credentials: omit`, disables caching, and rejects redirects. No Supabase database tables are queried from the browser.

For the proposed future staff experience, use Supabase Auth for identity/session lifecycle and send its access token to FastAPI. Never expose a service-role key or access API-owned tables directly from the browser. FastAPI remains authoritative for active profiles, stored roles, group ownership, and lifecycle gates. See the design document for route and API mapping, answer-key boundaries, and reporting semantics.
