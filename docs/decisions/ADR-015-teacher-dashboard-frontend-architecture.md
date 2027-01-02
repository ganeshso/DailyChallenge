# ADR-015: Teacher Dashboard Frontend Architecture

- **Status:** Proposed — awaiting product-owner approval
- **Date:** 2027-01-02
- **Decision owners:** Product owner and project maintainers
- **Related:** [ADR-001](ADR-001-modular-monolith.md), [ADR-004](ADR-004-authentication.md), [ADR-006](ADR-006-profile-role-assignments.md), [ADR-014](ADR-014-scheduling-and-automation.md), [Teacher Dashboard Design](../15-Teacher-Dashboard-Design.md)

## Context

The existing web application is a minimal Next.js App Router, React, TypeScript, and Tailwind scaffold with a public student-facing landing page. It has no staff authentication, dashboard routes, or FastAPI client. FastAPI already provides staff-authenticated and, where applicable, group-owner-scoped APIs for groups, students, catalog data, questions, challenges, schedules, settlement, leaderboard, progress, and Telegram mappings. There is no dashboard aggregate, topic-performance report, or staff directory/role assignment API.

## Proposed decision

Build staff pages in the existing Next.js application under a distinct `/staff` route group while preserving `/`. Use the official Supabase Auth browser SDK for sign-in/session management and a typed client to call FastAPI with the current access token. FastAPI JWT validation, active profile lookup, stored roles, ownership checks, and lifecycle/readiness gates remain authoritative. The browser does not query API-owned Supabase tables and never contains a service-role credential.

Use a responsive shared shell with role-aware navigation, reusable accessible forms/tables/filters/dialogs/status and explicit loading/empty/error states. Role-aware UI is presentation only. Admin and Teacher permissions follow existing API contracts; no assumed staff role-management workflow is added. Reports use immutable participant snapshots, finalization/settlement and ledger-backed read models. Do not infer correctness or participation from current membership or browser-held answer state.

Add dashboard aggregate and topic-performance APIs only through separately approved, scoped work. An aggregate must be ownership-scoped and use settled/immutable evidence where it reports outcomes. Until available, omit unsupported metrics rather than computing them from broad client list calls.

This ADR is a proposal and authorizes no implementation or API change until product-owner approval.

## Consequences

- The current public landing page can remain independently accessible.
- Authentication and authorization use Supabase-issued JWTs, but stored application roles and per-resource ownership are checked by FastAPI on every request.
- Teacher views are restricted to owned groups; Admin views span groups, consistent with APIs.
- Staff question editing may display an answer key only in its authorized context. Keys and student responses are excluded from general reports, telemetry, and public/student surfaces.
- Useful overview cards and topic comparisons depend on narrowly designed aggregate APIs; current settled leaderboard and student progress APIs are all-time and unpaginated.
- Staff account administration cannot be implemented as a complete directory/role workflow until provisioning and API ownership are decided.
- No new scheduler, direct database client, dependency, or backend functionality is introduced by the proposal itself.

## Alternatives considered

1. **Build a separate staff application:** rejected for the POC because the existing Next.js application is the approved frontend boundary and a second app would duplicate auth and deployment.
2. **Authorize routes from client role claims:** rejected because browser state is not authoritative and claims can be stale; FastAPI resolves stored roles and ownership.
3. **Read tables directly through Supabase from the browser:** rejected because API-owned data and business lifecycle rules must remain behind FastAPI.
4. **Compute analytics by downloading all records:** rejected because it is inefficient, risks scope leakage, and cannot safely reproduce immutable settlement semantics.

## Approval

Product-owner review is required for the proposed route vocabulary, staff administration boundary, dashboard/report definitions, and deployment origin strategy. Record acceptance by changing the status and date after approval; until then this remains a proposal.
