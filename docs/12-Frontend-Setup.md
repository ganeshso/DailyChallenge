# Frontend Setup

The Daily Challenge web app is a minimal Next.js application for the teacher-facing proof of concept. It currently contains a placeholder landing page and no business functionality or backend integration.

## Prerequisites

- Node.js 20.9 or newer and npm. See the [Next.js system requirements](https://nextjs.org/docs/app/getting-started/installation#system-requirements).
- Git and a checkout of this repository.

## Structure

```text
apps/web/
  public/                 # Static assets
  src/
    app/
      globals.css         # Tailwind CSS entry point
      layout.tsx          # Root layout and page metadata
      page.tsx            # Placeholder landing page
  eslint.config.mjs       # Next.js ESLint configuration
  next.config.ts          # Next.js and Turbopack configuration
  package.json            # npm scripts and dependencies
  tsconfig.json           # TypeScript settings and @/* alias
```

The App Router lives under `src/app`. Imports using `@/*` resolve from `src/`. Tailwind CSS v4 is integrated with the Next.js Turbopack CSS loader. UI component libraries are not configured as part of this scaffold.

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
| `npm run typecheck` | Check TypeScript without emitting files. |
| `npm run build` | Create the production build. |
| `npm run start` | Serve the production build after running `npm run build`. |

## Dependencies and environment

The scaffold pins Next.js and `eslint-config-next` to 16.5.3, with React and React DOM 19.3.1. TypeScript and Tailwind CSS versions are recorded in `apps/web/package.json` and locked in `apps/web/package-lock.json`.

No environment variables are required for the placeholder page. Do not add secrets, credentials, or private backend URLs to browser code. Keep any future API configuration in environment variables and only expose values intended to be public.
