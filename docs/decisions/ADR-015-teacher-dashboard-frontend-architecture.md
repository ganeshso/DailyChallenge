# ADR-015: Teacher Dashboard Frontend Architecture

- **Status:** Accepted
- **Decision date:** 2027-01-02
- **Decision owners:** Product owner and project maintainers
- **Related:** [ADR-001](ADR-001-modular-monolith.md), [ADR-004](ADR-004-authentication.md), [ADR-006](ADR-006-profile-role-assignments.md), [ADR-014](ADR-014-scheduling-and-automation.md), [Teacher Dashboard Design](../15-Teacher-Dashboard-Design.md)

## Context

The existing web application is a minimal Next.js App Router, React, TypeScript, and Tailwind scaffold with a public student-facing landing page. It has no staff authentication, dashboard routes, or FastAPI client. FastAPI already provides staff-authenticated and, where applicable, group-owner-scoped APIs for groups, students, catalog data, questions, challenges, schedules, settlement, leaderboard, progress, and Telegram mappings. Dashboard aggregate and topic-performance endpoints do not yet exist. No staff directory or role-assignment API exists.

## Decision

Build staff pages in the existing Next.js application under `/staff`, preserve `/`, and use **Learning Management** as the navigation label. Use the official Supabase Auth browser SDK for sign-in and session lifecycle, then call FastAPI with the current access token. Protected staff content must not be rendered until session validation and active staff-role verification succeed. FastAPI JWT validation, active profile lookup, stored roles, ownership checks, and lifecycle/readiness gates remain the authoritative authorization boundary. The browser must not query API-owned Supabase tables or contain a service-role credential.

Use a responsive shared shell with role-aware navigation, reusable accessible forms/tables/filters/dialogs/status indicators, and explicit loading/empty/error states. Client-side role checks only shape navigation after server verification; they do not grant access. Admin and Teacher capabilities follow current API contracts. Preserve current shared student-roster permissions.

Question-bank behavior follows API ownership and lifecycle rules: both roles may create drafts; Teachers edit only their own draft or in-review questions, while Admins can edit any such question. Teachers may submit their own complete drafts for review and archive only their own questions. Review/publication transitions require complete options; lifecycle transition validation is authoritative. Only the authenticated staff question editor may render answer-key flags. Never reuse answer-key data in public, student, analytics, or general-report surfaces.

DC-94 includes essential authorized dashboard summaries and settled topic-performance metrics. Summary results must be scoped to the caller's authorized groups. Topic performance must aggregate committed settlement/ledger evidence joined to the immutable challenge question/topic reference, state its denominator and null-rate semantics, and exclude unsettled/current answers. Initially provide group filters and the existing all-time leaderboard model. Advanced date filters, exports, and pagination are deferred. Do not download broad records and aggregate them in the browser.

Do not add a staff directory or role-assignment API in this sequence. Staff administration screens remain limited to the caller's profile and existing Admin-authorized mapping and student-identity operations.

The DC-91 same-origin Next.js rewrite needs no browser CORS policy. If local or production browser requests are configured cross-origin, allow only the exact web origin and required methods/headers. Prefer same-origin production deployment or proxying; if production is cross-origin, allow only the explicit deployed web origin. Do not use wildcard origins with credentials.

## Approved product decisions

The product owner approved the following on 2 January 2027:

1. Retain `/staff` routes and the **Learning Management** navigation label.
2. Defer new staff directory and role-assignment APIs.
3. Include essential authorized dashboard summaries and settled topic-performance metrics in DC-94.
4. Start with group filters and the all-time leaderboard; defer advanced date filters, exports, and pagination.
5. Use explicit origins for any cross-origin browser API requests and prefer same-origin production deployment.
6. Preserve existing shared student-roster permissions.

## Consequences

- The public landing page stays independently accessible.
- Staff content is gated on session and active staff-role verification before rendering, and FastAPI still checks role and resource ownership on every request.
- Teachers remain scoped to owned groups for group resources; Admins may operate across groups, consistent with existing APIs.
- Question editing follows the API's author and lifecycle restrictions; scheduling cannot implicitly approve question content.
- DC-94 requires narrowly scoped dashboard and settled topic read models. Reporting uses immutable participant and ledger evidence.
- Staff account provisioning and role assignment remain out of scope.
- No new scheduler, direct browser database client, service-role credential, or dependency is introduced by this decision.

## Alternatives considered

1. **Build a separate staff application:** rejected for the POC because the existing Next.js application is the approved frontend boundary and a second app would duplicate auth and deployment.
2. **Authorize routes from client role claims:** rejected because browser state is not authoritative and claims can be stale; FastAPI resolves stored roles and ownership.
3. **Read tables directly through Supabase from the browser:** rejected because API-owned data and business lifecycle rules must remain behind FastAPI.
4. **Compute analytics by downloading all records:** rejected because it is inefficient, risks scope leakage, and cannot safely reproduce immutable settlement semantics.

## DC-91 implementation status

DC-91 implements Supabase Auth in the existing Next.js app, `/staff/sign-in`, a profile-gated `/staff` shell, role-aware deferred navigation, and a typed same-origin no-store API client. Profile authorization is resolved only through FastAPI `GET /api/v1/users/me`; the SDK handles session refresh/expiration, while request generation checks prevent stale profile responses from restoring access after sign-out or account switching. The public landing page remains independent. Local configuration examples use public Supabase settings plus a server-only FastAPI origin consumed by a narrowly validated Next.js rewrite. No backend, CORS, database, or additional auth-system changes were required.
