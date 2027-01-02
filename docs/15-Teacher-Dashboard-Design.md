# Teacher Dashboard Design (DC-90)

**Status:** Proposed design; product-owner approval is required before implementation.
**Scope:** Staff web application architecture and UX. The existing public student landing page remains separate and unchanged.

## Goals and boundaries

The staff experience supports Teachers and Admins in managing learning groups, rosters, question content, daily challenges, publication schedules, and settled performance. The browser is a FastAPI client. It does not query API-owned tables through Supabase, and it never receives service-role credentials. FastAPI remains authoritative for active profile, stored role, resource ownership, lifecycle readiness, and reporting scope.

The current `apps/web` is a Next.js 16 App Router scaffold with React 19, TypeScript, Tailwind CSS 4, and no authentication or API integration. Keep the current `/` public landing route. Staff routes live below `/staff`; a later product decision may choose different labels, but route and permission behavior should remain equivalent.

## Navigation and routes

| Route | Screen | Teacher | Admin |
| --- | --- | --- | --- |
| `/staff/sign-in` | Staff sign-in | Yes | Yes |
| `/staff` | Dashboard | Owned groups | All groups |
| `/staff/learning/groups` | Group list and details | Owned groups | All groups |
| `/staff/learning/groups/[groupId]/members` | Memberships | Owned groups | All groups |
| `/staff/learning/classes` | Class catalog | Read | Manage |
| `/staff/learning/students` | Shared student roster | Manage | Manage, including profile links |
| `/staff/learning/subjects` | Subject/topic catalog | Read subjects, manage topics | Manage |
| `/staff/questions` | Question bank | Manage | Manage |
| `/staff/challenges` | Challenge list | Owned groups | All groups |
| `/staff/challenges/[challengeId]` | Challenge detail and lifecycle | Owned groups | All groups |
| `/staff/challenges/[challengeId]/schedule` | Publication schedule | Owned groups | All groups |
| `/staff/reports/groups/[groupId]` | Settled group leaderboard | Owned groups | All groups |
| `/staff/reports/groups/[groupId]/students/[studentId]` | Settled student progress | Owned groups | All groups |
| `/staff/admin/telegram-mappings` | Group provider mappings | Read owned mappings | Read and manage all |
| `/staff/admin/student-identities` | Student Telegram identity links | Hidden | Admin only |
| `/staff/profile` | Own profile | Yes | Yes |

Navigation is role-aware for usability, but a hidden item is never treated as access control. A user with both roles sees the union of permitted navigation. Teacher lists and selectors show only server-authorized owned resources. Admin-only actions are disabled or omitted for Teachers and remain enforced by the API.

## Low-fidelity wireframes

### Shared shell and dashboard

```text
┌──────────────────────────────────────────────────────────────────┐
│ Daily Challenge     [Group: All authorized ▾]       [Profile ▾]  │
├───────────────┬──────────────────────────────────────────────────┤
│ Dashboard     │ Dashboard                         [Today ▾]      │
│ Learning      │ ┌──────────────┐ ┌──────────────┐ ┌───────────┐  │
│  Groups       │ │ Groups       │ │ Drafts       │ │ Published │  │
│  Students     │ └──────────────┘ └──────────────┘ └───────────┘  │
│  Classes      │ Upcoming schedules / blocked items               │
│  Subjects     │ Recent settled activity                           │
│ Questions     │ Empty, loading, and retry states occupy same area  │
│ Challenges    │                                                  │
│ Reports       │                                                  │
│ Admin*        │                                                  │
└───────────────┴──────────────────────────────────────────────────┘
 * Admin-only items. Mobile: menu button opens an accessible drawer.
```

Dashboard cards are summaries, not a second source of truth. Until a dashboard aggregate API exists, use modest counts from existing bounded list APIs and omit metrics that cannot be computed correctly. Never infer participation or correctness from current roster membership or raw answer data.

### Learning management

```text
Learning / Groups                         [New group]
[Search name…] [Status ▾] [Class ▾] [Clear]
┌───────────────┬───────────────┬──────────┬────────────┐
│ Group         │ Class         │ Members  │ Status     │
├───────────────┼───────────────┼──────────┼────────────┤
│ Morning Maths │ Class 4       │ 24       │ Active     │ [Open]
└───────────────┴───────────────┴──────────┴────────────┘

Group detail: [Overview] [Members] [Challenges] [Telegram mapping]
Members: [Add student] [Search] rows with name, class, membership action
```

Classes and subjects/topics use the same list/detail pattern. Class create, update, and deactivation controls are Admin-only. Student roster creation and edits use the API’s role-specific contract; profile association stays Admin-only. Subject management reflects that only Admins create/update subjects while Teachers can maintain topics.

### Question bank

```text
Question bank                                      [New question]
[Search text…] [Class ▾] [Topic ▾] [Difficulty ▾] [Status ▾]
┌────────────────────────┬──────────┬────────────┬────────────┐
│ Question               │ Topic    │ Difficulty │ Status     │
├────────────────────────┼──────────┼────────────┼────────────┤
│ 3/4 of 20 is…          │ Fractions│ Easy       │ Draft      │ [Edit]
└────────────────────────┴──────────┴────────────┴────────────┘

Editor: class, topic, prompt, options (one correct), explanation,
        preview, save draft, lifecycle action with confirmation.
```

Correctness is visible only in this authenticated staff surface because the staff question response explicitly includes `is_correct`. Do not reuse that response in student routes, public landing data, analytics payloads, or client logs. Publishing/review transitions must match actual API rules; the UI cannot silently approve a question as a side effect of scheduling.

### Challenges and schedule

```text
Challenges                                  [Create draft]
[Group ▾] [Status ▾] [Date range] [Apply]
┌───────────────┬──────────┬───────────┬────────────┬────────────┐
│ Group         │ Date     │ Question  │ Lifecycle  │ Schedule   │
├───────────────┼──────────┼───────────┼────────────┼────────────┤
│ Morning Maths │ 2 Jan    │ Fractions │ Draft      │ Approved*  │ [Open]
└───────────────┴──────────┴───────────┴────────────┴────────────┘

Detail: Draft → Published → Closed; selected question summary; frozen
participant count after publication; lifecycle settings; settlement action
only when closed and server readiness says operation can proceed.

Schedule: local time [17:00] timezone [Asia/Kolkata] grace [15 min]
         [Save] [Approve automation] [Pause] [Resume] [Cancel]
         Explicit authorization warning and version/reapproval status.
```

The screen presents publication and settlement as distinct actions. Schedule creation does not publish or approve a question. Automation authorization is an explicit human action, defaults off, and schedule edits invalidate prior approval as defined by ADR-014. Runner execution remains backend/operator infrastructure; no browser-triggered scheduler is introduced.

### Reports and staff administration

```text
Reports / Morning Maths                 [As of timestamp]
Settled challenges: N   Answer rate: %   Correctness: %
┌──────┬──────────────┬────────┬─────────┬──────────┬──────────────┐
│ Rank │ Student      │ Points │ Answered│ Correct  │ Badges       │
└──────┴──────────────┴────────┴─────────┴──────────┴──────────────┘
Select a student → settled progress detail; no option text or key.

Admin: staff/identity operations (only where API contract exists),
       Telegram mappings (verification state, never bot secret/token).
```

## Reusable component architecture

```text
src/app/(public)/page.tsx             existing landing page
src/app/staff/(auth)/sign-in/         sign-in route
src/app/staff/(protected)/layout.tsx  session/profile gate and AppShell
src/app/staff/(protected)/**          role-aware pages
src/components/layout/                AppShell, Sidebar, MobileNav, Header
src/components/ui/                    Button, Field, Select, Dialog, Badge
src/components/data/                  DataTable, FilterBar, Pagination
src/lib/auth/                         Supabase browser session adapter
src/lib/api/                          typed FastAPI fetch client and errors
src/lib/permissions/                  presentation helpers only
```

Keep pages mostly server-rendered where useful; use client components for interactive forms, filters, dialogs, and session-bound fetches. A shared DataTable supports responsive row cards, sorting only where API ordering is stable, pagination, empty/loading/error states, and accessible row actions. Forms use labelled controls, inline field errors, dirty-state confirmation, and server validation mapping. Dialogs trap focus, restore focus, support Escape where safe, and state irreversible effects. Status badges use text plus color and never rely on color alone. All controls have visible keyboard focus; tables and forms use semantic markup and announce async status changes.

## Session, API, and security boundary

1. Use the official Supabase Auth browser SDK for sign-in and session lifecycle. No service-role key exists in browser environment or bundle. Only explicitly public project URL/anon configuration may be exposed.
2. Send the current Supabase access token as `Authorization: Bearer` to FastAPI. Keep the token in the SDK-managed session; do not copy it to local storage, URLs, analytics, or logs. Do not persist API responses containing student details in shared caches.
3. FastAPI verifies JWT signature/claims and derives `sub`; it resolves active `UserProfile` and stored role from PostgreSQL. JWT role claims and UI-supplied IDs/roles are not authority.
4. Each API operation applies role and resource ownership checks. Teachers are scoped to groups they own; Admins may operate across groups. A 403/404 response is handled without leaking cross-owner resource existence.
5. The browser calls FastAPI only. It does not access API-owned tables via Supabase client or rely on RLS as a substitute for API authorization. RLS and browser-role restrictions remain defense in depth.
6. Never put question keys, student selections, inbound payloads, Telegram credentials, or raw provider errors in client logs, URLs, telemetry, or error UI. Staff question editing is an authorized exception for viewing the key in context; reporting APIs return aggregates and settled evidence only.

Use same-origin deployment/proxy configuration where available. If cross-origin deployment is required, allow only the explicit web origin and required headers/methods. CSRF protections must be reviewed if auth moves to cookies; bearer requests must not be copied into server-rendered caches. On 401 clear the session and return to sign-in; on 403 show access denied; never optimistically grant a role from client state.

## Role and permission matrix

| Capability | Teacher | Admin |
| --- | --- | --- |
| Read class/subject catalog | Yes | Yes |
| Create/update classes and subjects | No | Yes |
| Manage topics, students, groups, membership | Yes, API scope applies | Yes |
| Set/clear student profile association | No | Yes |
| Read/write question bank | Yes | Yes |
| Manage challenge and publication schedule | Owned groups | All groups |
| Approve/revoke schedule automation | Owned groups | All groups |
| Settle closed challenge | Owned groups, readiness enforced | All groups, readiness enforced |
| Read settled group/student reports | Owned groups | All groups |
| Read Telegram mapping | Owned groups | All groups |
| Write/deactivate Telegram mapping | No | Yes |
| Issue/revoke student Telegram identity | No | Yes |
| Manage staff role assignment | No API contract | No API contract currently |

## Screen-to-API mapping and gaps

All paths are prefixed `/api/v1`. Existing endpoints are authenticated with a Supabase Bearer token and active stored profile as described in [API Documentation](06-API-Documentation.md).

| Screen | Existing API contracts | Design note |
| --- | --- | --- |
| Profile | `GET/PATCH /users/me` | Profile display name and stored roles |
| Groups/members | `/groups`, `/groups/{id}`, `/groups/{id}/members` | Teacher owner scoping is server-side |
| Classes/students | `/classes`, `/students` and resource routes | Classes writable by Admin; roster shared; profile linking Admin-only |
| Subjects/topics | `/subjects`, `/topics` and resource routes | Subject writes Admin-only; topic writes staff |
| Questions | `/questions` and resource routes/status | Staff response includes answer key; keep out of non-editor consumers |
| Challenges | `/challenges` list (limit/offset and filters), detail/create/patch/publish/close | Challenge body omits question text/options/key |
| Schedules | `/challenges/{id}/publication-schedule` plus reapprove/pause/resume/cancel/revoke-automation | Explicit versioned approval and authorization |
| Settlement | `POST /challenges/{id}/settle` | Closed/readiness gates remain server-authoritative |
| Reports | `/groups/{id}/leaderboard`; `/groups/{id}/students/{id}/progress` | All-time settled evidence; no date range or pagination today |
| Telegram mappings | `/groups/{id}/telegram-mapping` | Read staff-scoped; mutation Admin-only |
| Identity operations | `/admin/students/{id}/telegram-identity-link` and revoke route | Admin-only; deep link is one-time/no-store; omit from routine UI telemetry |

**Minimum API gaps for useful aggregate dashboard/reporting:**

1. Add a role/ownership-scoped dashboard summary read model for counts of groups, challenge lifecycle buckets, due/paused schedule counts and recent settled activity. Return only aggregates and authorized resource IDs/labels; do not expose inbox diagnostics or student answer evidence. Without it, dashboard cards should link to lists and avoid expensive client-side aggregation.
2. Add a settled topic-performance read model if product confirms topic comparison is required. It must aggregate only committed settlement participant/ledger evidence joined to the immutable challenge question/topic reference, preserve group ownership, disclose denominator and null-rate semantics, and exclude unsettled/current answers. No such endpoint exists now.
3. Add staff listing/role assignment endpoints only if staff administration means managing other staff accounts. Current `/users/me` supports only self profile; no staff directory or role mutation API exists. Until separately designed and authorized, “Staff administration” is limited to own profile and existing Admin-only student identity/mapping operations, not staff account management.

Do not add API changes as part of this design-only work.

## Reporting definitions

- **Eligible participants:** count from immutable publication-time participant snapshot (`eligible_participant_count`), never current group roster.
- **Settled challenge:** one successful immutable settlement exists; a closed or published challenge is not included as a settled result.
- **Answered / incorrect / correct / retracted / unanswered:** use the settled point ledger outcome counts and the accepted read model definitions. `unanswered` includes final no-response; retracted is separately shown and is a subset of unanswered participation semantics as documented by the API.
- **Answer rate:** answered / settled participant challenges; null if denominator is zero.
- **Correctness rate:** correct / answered; null if no answers exist.
- **Points:** sum immutable settled `PointTransaction.points`, including explicit zero-point outcomes.
- **Daily Star:** settled challenge award count; **Maths Explorer:** one-time learning-group milestone award. Read persisted badge counts, do not rederive in the browser.
- Existing reports are all-time and not paginated. Add date filters/exports only with a separately scoped API contract and explicit timezone/denominator decisions.

## Loading, empty, and error behavior

Use skeletons only for stable page structure; mark busy regions and keep an announced textual loading label. Empty states distinguish “no records” from “filters returned none” and offer a relevant clear/create action only when authorized. Errors show a short safe message and retry for transient reads; preserve form input and map FastAPI 422 field errors. Handle 401 by reauthentication, 403 with access denied, 404 with unavailable/not found, 409 as stale state or lifecycle conflict with refresh guidance, 422 as field validation, 429 with bounded retry guidance, and 5xx with a generic message and correlation ID only if the server provides a safe one. Never automatically retry non-idempotent mutations without an idempotency contract. For schedule and settlement mutations, refresh authoritative state after completion.

## Delivery sequence (DC-91–DC-95)

1. **DC-91 — Staff auth and application shell:** Supabase sign-in/session boundary, `/staff` route protection, profile resolution, role-aware responsive shell, API client/error handling, accessibility baseline. Keep landing page intact.
2. **DC-92 — Learning management:** groups, memberships, classes, students, subjects/topics; wire existing endpoints and preserve Admin/Teacher write distinctions.
3. **DC-93 — Question bank:** filters/editor/status lifecycle and explicit staff-only answer-key handling.
4. **DC-94 — Challenge and schedule management:** draft lifecycle, settings, explicit schedule approvals, pause/cancel/reapprove, settlement readiness UX; no browser scheduler.
5. **DC-95 — Reports and dashboard:** settled leaderboard/progress first; implement aggregate dashboard/topic APIs only after separately approved contracts. Profile and scoped Admin mapping/identity tools may be included if acceptance and authorization are explicit.

Every implementation story must include role/ownership tests, loading/error/empty UX, keyboard checks, API contract verification, and no answer-key leakage. Live messaging remains outside browser validation; DC-70 remains the mandatory live pre-pilot gate.

## Open design decisions

1. Product owner: approve route terminology and whether “Learning management” is the preferred top-level label.
2. Product owner: define staff account provisioning/role assignment ownership and whether an Admin staff directory is required.
3. Product owner: confirm dashboard cards and topic performance dimensions, date ranges, timezone, and denominator semantics before API design.
4. Product owner: decide if settled report pagination/date filters are needed for the POC.
5. Deployment owner: confirm same-origin proxy versus explicit CORS deployment and production Supabase redirect origins.
6. Product owner: confirm whether Teachers can edit all shared roster/student records as current API behavior allows, or whether future ownership rules are needed.
