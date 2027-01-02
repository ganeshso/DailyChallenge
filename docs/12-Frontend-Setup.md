# Frontend Setup

The current app remains a placeholder with no staff authentication or backend integration. The accepted staff architecture and wireframes are in [Teacher Dashboard Design](15-Teacher-Dashboard-Design.md); [ADR-015](decisions/ADR-015-teacher-dashboard-frontend-architecture.md) was accepted on 2 January 2027. Protected staff content must remain unrendered until session and active staff-role verification. Configure explicit local CORS origins; prefer same-origin production deployment. DC-90 adds no application implementation or dependencies.

The Daily Challenge web app is a minimal Next.js application. Its landing page is a student-facing preview for daily maths challenges for Classes 3–5. The initial proof of concept also includes teacher-facing functionality planned for later implementation. The current page is a placeholder and does not yet provide application features or backend integration.

## Prerequisites

- Node.js 20.9 or newer and npm. See the [Next.js system requirements](https://nextjs.org/docs/app/getting-started/installation#system-requirements).
- Git and a checkout of this repository.

## Structure

```text
apps/web/
  README.md               # Frontend-specific setup and commands
  public/                 # Static assets
  src/
    app/
      globals.css         # Tailwind CSS entry point
      layout.tsx          # Root layout and page metadata
      page.tsx            # Placeholder landing page
    components/
      layout/             # Shared application shell components
      ui/                 # Generated shared UI components
    lib/                  # Shared frontend utilities
  eslint.config.mjs       # Next.js ESLint configuration
  next.config.ts          # Next.js and Turbopack configuration
  components.json         # shadcn/ui generator paths and theme settings
  package.json            # npm scripts and dependencies
  tsconfig.json           # TypeScript settings and @/* alias
```

The App Router lives under `src/app`; shared layout components belong in `src/components/layout`, and generated reusable UI components belong in `src/components/ui`. Imports using `@/*` resolve from `src/`. Pages and layouts remain React Server Components unless interactivity requires a client component.

## Styling and components

Tailwind CSS v4 is imported once in `src/app/globals.css` and compiled through the `@tailwindcss/turbopack` loader configured in `next.config.ts`. Keep shared design values as CSS custom properties in `:root` and expose Tailwind utilities through `@theme inline`. The current semantic tokens are background, foreground, primary, secondary, muted, border, card, and accent. Use these tokens rather than repeating raw palette values across the app.

`components.json` prepares the `src/components/ui`, `src/lib`, and `src/hooks` aliases and CSS variable theme for future shadcn/ui components. The CLI and component packages are not installed, and no unused UI components are included. Add a component only when a feature needs it.

The root layout in `src/app/layout.tsx` sets the page language and shared metadata title and description. Keep route specific metadata with the relevant route. The landing page uses semantic landmarks, a single primary heading, responsive Tailwind utilities, and a visible focus style. Prefer local/system typography unless a product need justifies a font dependency.

## Install and run

From the repository root:

```bash
cd apps/web
npm install
npm run dev
```

Open [http://localhost:3000](http://localhost:3000) to view the landing page.

## Available commands

Run these from `apps/web`:

| Command | Purpose |
|---|---|
| `npm run dev` | Start the local development server. |
| `npm run lint` | Run ESLint. |
| `npm run format` | Format frontend files with Prettier. |
| `npm run format:check` | Check formatting without changing files. |
| `npm run typecheck` | Check TypeScript without emitting files. |
| `npm run build` | Create the production build. |
| `npm run start` | Serve the production build after running `npm run build`. |

ESLint checks code quality; Prettier owns formatting. Run both `npm run lint` and `npm run format:check` before opening the Story pull request.

## Dependencies and environment

The scaffold pins Next.js and `eslint-config-next` to 16.5.3, with React and React DOM 19.3.1. TypeScript and Tailwind CSS versions are recorded in `apps/web/package.json` and locked in `apps/web/package-lock.json`.

No environment variables are required for the placeholder page. Do not add secrets, credentials, or private backend URLs to browser code. Keep any future API configuration in environment variables and only expose values intended to be public.

For the proposed future staff experience, use Supabase Auth for identity/session lifecycle and send its access token to FastAPI. Never expose a service-role key or access API-owned tables directly from the browser. FastAPI remains authoritative for active profiles, stored roles, group ownership, and lifecycle gates. See the design document for route and API mapping, answer-key boundaries, and reporting semantics.
