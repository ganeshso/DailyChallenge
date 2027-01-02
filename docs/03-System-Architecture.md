# System Architecture

DC-78 implements six configurable challenge lifecycle settings and immutable publication-time participant/count snapshots. DC-83 adds receipt-time-based answer finalization and frozen-answer settlement for `participation-v1`; DC-79 stages a once-only provider-neutral encouragement intent; DC-80 closes early-complete or expired challenges and stages the final explanation only after authoritative original-poll closure and complete finalization. DC-81 delivers both group intents through the existing transactional outbox and Telegram adapter. DC-84 stages delayed/full-participation incorrect explanations and post-settlement congratulations per student, then rechecks the pinned verified identity before Telegram delivery. Legacy scoring remains unchanged.

## DC-77 proposed lifecycle design

Timed answer finalization and explanation lifecycle are accepted design decisions in [ADR-013](decisions/ADR-013-participation-answer-finalization-and-explanations.md). DC-83 implements immutable participant finalization and frozen-evidence settlement using existing inbound/manual processing; DC-79 evaluates frozen thresholds and stages one non-revealing encouragement event; DC-80 reconciles closure evidence and stages one final group explanation intent; DC-81 claims and delivers both with the existing manual dispatcher. Manual one-shot processing has no scheduler or exact five-minute dispatch promise. DC-70 remains the pre-pilot live gate.

All six frozen settings and the accepted notification rules are in ADR-013. The manual lifecycle processor reevaluates due encouragement and incorrect explanations; early-completion closes the poll before the group solution. Correct congratulations with earned badge(s) are staged after settlement. DC-84 performs private provider I/O only after the outbox claim commits and captures the recipient from the exact active identity linked to immutable answer history.

## Architectural style

Use a modular monolith with a separately deployed web frontend and API. Do not split business capabilities into microservices for the POC.

## Components

- Web: Next.js + TypeScript
- API: FastAPI + Pydantic v2
- Persistence: Supabase PostgreSQL
- ORM and migrations: SQLAlchemy 2.x and Alembic
- Identity: Supabase Auth; FastAPI validates access-token JWTs
- Messaging: provider interface with Telegram as the first adapter
- Tests: pytest and Playwright

## Backend module boundaries

Feature modules should own their routes, schemas, services, repositories, and models. Initial modules include users, students, classes, groups, topics, questions, challenges, responses, scoring, badges, and reports.

The initial FastAPI scaffold lives under `apps/api/app`: `main.py` creates the application and registers `api/v1/router.py`, `core/config.py` loads environment-based settings, and `core/database.py` provides a lazy SQLAlchemy 2.x engine, session factory, request-scoped cleanup, and safe connectivity check for Supabase PostgreSQL. `db/base.py` defines shared declarative metadata and `db/model_registry.py` is Alembic's explicit import point for feature-owned model modules. Alembic uses the existing database engine and settings. The process health route remains independent from the database; a separate database health route runs `SELECT 1`. Feature packages are added under `modules/` as their stories begin; do not create empty implementation packages for future modules. See [Backend Setup](13-Backend-Setup.md) for the package layout and local commands.

The agreed core database model is documented in [Database Design](04-Database-Design.md) with its [ERD](05-Database-ERD.md) and [ADR-005](decisions/ADR-005-core-domain-data-model.md). Those are design artifacts; feature stories introduce their own SQLAlchemy models and Alembic migrations without changing the empty baseline.

## Messaging boundary

Challenge and scoring services must not call Telegram SDK methods directly. DC-56 implements `app.modules.messaging.provider.MessagingProvider`, a provider-independent asynchronous interface for poll publication/closure and group/private messages. DC-57 implements the outbox and a manually invoked dispatcher; callers inject a provider and provider calls occur after lifecycle commit. The deterministic in-memory fake is not wired in production. DC-60 implements approved group mappings, DC-61 implements the Telegram provider, and DC-62 adds a one-shot dispatcher command. No inbound processor, worker, or scheduler is implemented.

### Telegram component flow

```mermaid
graph LR
    Staff[Admin or Teacher] --> ChallengeService[Challenge service]
    ChallengeService -->|atomic lifecycle and event transaction| Outbox[(message_outbox)]
    Operator[Manual operator] --> Dispatcher[Outbox dispatcher]
    Dispatcher -->|claim, commit, then call| Contract[MessagingProvider]
    Contract --> TelegramAdapter[TelegramMessagingProvider]
    TelegramAdapter --> MappingRepo[Telegram group mapping repository]
    MappingRepo --> MappingDB[(telegram_group_mappings - DC-60)]
    TelegramAdapter -->|HTTPS Bot API| Telegram[Telegram Bot API]
    Telegram -->|Message and poll identifiers| TelegramAdapter
    TelegramAdapter -->|opaque provider reference| Dispatcher
    Dispatcher -->|separate result transaction| Outbox
```

The adapter owns Telegram IDs, HTTP transport, Bot API response parsing, and the versioned provider reference. The challenge service and provider-neutral event payload retain only logical challenge/group/question IDs and student-visible poll content. DC-62 locks the learning group, then the approved mapping, before locking and claiming a publication outbox row. It passes the captured destination to the adapter in a call-scoped internal `TelegramDispatchContext` alongside the unchanged `PublishPollRequest`; the adapter does not re-resolve the mapping after claim commit. A close event is eligible only after publication is sent with a valid provider reference. If publication is terminally unsuccessful, stale, or ambiguous, closure stays blocked for explicit operator resolution. See [Telegram Integration](08-Telegram-Integration.md) for the detailed dispatch and closure rules.

### Inbound identity and response flow (DC-65 through DC-68)

The messaging boundary normalizes provider updates before any provider-neutral response service sees them. Telegram webhook authentication and Bot API identifiers remain in the messaging adapter. DC-66 implements Admin-issued private deep links and atomically consumes one-time proof into an active verified external identity. DC-67 persists each original poll association atomically with publication finalization and resolves poll answers into provider-neutral validated intents. DC-68 atomically persists current responses, append-only history, and terminal inbox state while deriving correctness only inside the server. All six ADR-011 tables are implemented and API-owned.

The webhook stores a minimized inbox event and commits before acknowledging. A separately invoked one-shot processor consumes private link proofs, records validated current and stale-sequence response history, and then freezes due participant outcomes only when all relevant evidence is definitive. A publication still in processing returns to pending with bounded backoff; terminal missing/failed/ambiguous associations and invalid stored references are quarantined with their payload until reconciliation. No worker, scheduler, or new infrastructure is added. Telegram remains disabled by default; webhook registration and any public HTTPS endpoint are outside this story. See [ADR-011](decisions/ADR-011-secure-inbound-responses-and-student-identity-linking.md) and ADR-013.

```mermaid
flowchart LR
    TG[Telegram Bot API] -->|HTTPS Update + secret header| WH[Telegram webhook adapter]
    WH -->|normalized, deduplicated receipt| Inbox[(messaging_inbound_updates - implemented)]
    Inbox -->|operator invokes one-shot processor| Proc[Identity and poll resolution - DC-67]
    Dispatcher[Outbox dispatcher] -->|atomic publish result| Assoc[(provider_poll_associations - implemented)]
    Proc --> Assoc
    Proc --> Identity[(student_external_identities - implemented)]
    Proc --> Snapshot[(challenge_participants - implemented)]
    Proc -->|same transaction| Current[(challenge_responses - implemented)]
    Proc -->|append accepted updates| History[(challenge_response_history - implemented)]
```

## Background work and accepted automation design

DC-86 implements approved schedule persistence and bounded scheduled publication. DC-87 adds the disabled-by-default `app.modules.automation.run_once` command; DC-88 completes its final stages by settling only closed, eligible challenges with current human automation grants, then attempting at most one eligible outbox delivery. One pass runs publication, inbound proof/poll-answer/poll-state, finalization and lifecycle closure, authorized settlement, and outbox dispatch in that order. Existing account locks, claim leases, immutable receipt evidence and poll confirmation rules remain authoritative. Durable keyset cursors rotate through inbox, settlement, lifecycle and outbox candidates. The runner uses a separately configured database principal, an advisory lock for overlapping invocations, bounded work and PostgreSQL statement/lock timeouts. It does not start from FastAPI or contain a recurring loop.

## Challenge lifecycle and participant snapshot implementation

The accepted challenge-domain design is documented in [ADR-009](decisions/ADR-009-challenge-lifecycle-and-outbox.md), [Database Design](04-Database-Design.md), and [Database ERD](05-Database-ERD.md). DC-53 implements `challenges`; DC-55 implements `challenge_participants` and the internal snapshot staging helper; DC-57 implements `message_outbox` and atomic publication/closure events.

Challenge domain services own group/question compatibility, role and owner authorization, state transitions, and publication-time student snapshot staging. The snapshot helper requires the locked publication context from the same active transaction, acquires the challenge row last, and does not commit. The service verifies that staged rows match the full eligible roster; deferred database constraints require a nonempty snapshot for publication and reject participant rows left on a draft. DC-57 commits challenge publication, immutable eligible snapshot, and provider-neutral outbox event atomically. Challenge closure and its event also commit atomically. Provider delivery occurs after the lifecycle transaction; API publication confirms database state, not delivery confirmation. Delivery state remains independent from challenge state.

For a mixed-grade group, one grade-specific question applies only to active students at that question's grade. Staff see the eligible grade and current count before publication; publication recalculates eligibility transactionally and rejects an empty set. The immutable snapshot controls response eligibility but cannot guarantee that a future group messaging provider restricts poll visibility. `Asia/Kolkata` is the POC application default, and every challenge stores an explicit IANA timezone.

DC-54 implements authenticated staff challenge endpoints and draft management in `app.modules.challenges`. The service applies ownership checks, follows the shared row-lock order below, validates eligibility, and maps database conflicts to sanitized API errors. DC-55 supplies participant snapshot persistence and under-lock roster validation. DC-57 replaces publication and first-time closure fail-closed responses with atomic lifecycle/outbox transactions.

Challenge and related staff workflows use a consistent lock order: eligible student rows (UUID order), group rows (UUID order), subject rows (UUID order), topic rows, academic-class rows (UUID order), question rows, challenge rows, and membership rows when needed. Membership changes keep their existing student-before-group order; draft edits lock their old and target groups in UUID order and take the challenge lock last. The challenge date and close deadline must share a calendar day in the stored IANA timezone. Publication preflight also requires the current local date to match `challenge_date`; a timezone-only draft edit preserves the absolute deadline and rechecks its local date.

## Accepted scoring and rewards architecture and implementation status

[ADR-012](decisions/ADR-012-scoring-and-rewards-architecture.md) was accepted with product-owner approval on 2026-12-28. DC-72 implements `challenge_score_settlements` and `point_transactions` in revision `0017_scoring_ledger`; DC-73 adds the validated immutable inbox association reference in `0018_inbound_poll_association` and implements manual settlement and scoring. DC-74 adds immutable versioned badge definitions and transactional award evidence in `0019_badges`. DC-75 implements read-only staff leaderboard and student progress APIs. Each response, including ledger-completeness validation, reads totals, participant labels, and badge counts from one PostgreSQL statement snapshot so concurrent settlement cannot mix generations of evidence. Current responses, immutable response history, successful original poll association, and publication participant snapshots remain the only response/eligibility sources. The ledger stores one immutable row per participant, including zero-point outcomes; group totals are derived from those rows. No mutable balance or duplicate response model exists. Read APIs use the settled historical population, preserve competition ties, and count only group-scoped badge evidence.

The provider-neutral scoring service remains available at `POST /api/v1/challenges/{challenge_id}/settle` and is also called by the runner through an internal capability tied to the current schedule grantor. Both paths use `effective_cutoff = min(closes_at, closed_at)`, fail closed while relevant evidence is indeterminate, and commit settlement and ledger rows atomically. Automatic settlement rechecks the fresh grantor profile, role and ownership; revoked, stale, missing, or manual-only grants cannot settle. No JWT is fabricated and no Admin is impersonated. Manual settlement remains available for all authorized staff and manual-only challenges.

The first policy version awards 10 for a correct final accepted answer and zero otherwise. Daily Star is repeatable per correct settled challenge; Maths Explorer is one-time per group after five distinct correct settled challenges; badges add no points. DC-74 evaluates and persists these awards atomically with settlement and ledger rows under the learning-group lock. Settlement and read APIs are staff-only and Admin/owned-Teacher scoped. The leaderboard is all-time, includes zero-point students from settled participant snapshots, and uses competition rank without a tie-breaker. DC-72 implements persistence, DC-73 implements inbound association/proof coordination and settlement, DC-74 implements badges, DC-75 implements read APIs, and DC-76 owns end-to-end validation. DC-70 remains a mandatory live inbound gate before the student pilot.

# DC-90 accepted staff frontend architecture

The accepted [ADR-015](decisions/ADR-015-teacher-dashboard-frontend-architecture.md) places staff routes under `/staff` in the existing Next.js App Router app and retains the public landing route and Learning Management navigation. Protected staff content is not rendered before session and active staff-role verification. FastAPI remains authoritative for each request's stored role, resource ownership, and lifecycle gates. DC-94 includes authorized dashboard summaries and settled topic-performance APIs using immutable participant and ledger evidence. The approved delivery sequence is DC-91 authentication and shell; DC-92 learning management and staff administration; DC-93 question bank and challenge scheduling; DC-94 dashboard and performance reports; DC-95 end-to-end frontend validation. Staff directory and role assignment APIs are deferred. Initial reporting uses group filters and the all-time leaderboard; advanced date filters, exports, and pagination are deferred. Cross-origin browser API access uses explicit origins; the DC-91 standard setup uses a same-origin Next.js rewrite and needs no CORS policy. Production should prefer same-origin deployment.

DC-91 implements Supabase Auth sign-in/sign-out and a client-side protected route gate that waits for the authenticated `GET /api/v1/users/me` response before rendering the shared staff shell. The official SDK owns session persistence, refresh, and expiration events. The typed API client sends bearer tokens only to the same-origin `/api/v1` path, uses no-store fetches, omits cookies, and rejects redirects. Next.js rewrites that path to a server-configured FastAPI origin; the origin is not public. The shell is responsive and role-aware, with DC-92–DC-94 navigation marked as deferred. No backend route, CORS policy, or database integration was added.
