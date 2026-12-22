# Changelog

## Unreleased

- DC-62 integrates the Telegram provider with the transactional outbox through a one-shot operator command. Publication claims lock group, mapping, then outbox; pass the captured destination internally after commit; validate configuration before any claim; page closure candidates in deterministic order while filtering blocked references before applying the dispatch limit; keep provider calls outside transactions; and leave invalid/stale/ambiguous outcomes for explicit reconciliation. No migration or background worker is added.
- DC-61 implements an explicitly injected Telegram provider for regular poll publication, historical poll closure, and approved group messages. Poll options use minimal `InputPollOption` objects; versioned opaque references are validated for round-trip closure compatibility. It preserves provider-neutral contracts, validates content before calls, and leaves ambiguous outcomes for reconciliation. Private messaging remains deferred.
- DC-60 adds Admin-confirmed Telegram group registration, secure chat and bot-permission verification, owner-scoped mapping reads, soft deactivation, guarded mapping-change locking, and RLS-protected persistence in revision `0011_telegram_group_mappings`. Poll dispatch and closure remain deferred.
- DC-59 adds disabled-by-default Telegram bot configuration and a manually invoked, sanitized `getMe` connectivity command using fixed-host HTTPS, verified TLS, bounded timeout, disabled redirects, and no automatic retries. It does not wire a provider or add poll/group operations.
- DC-58 records the proposed Telegram Bot API adapter, Admin-confirmed group mapping, security controls, and outbox handoff in ADR-010 and integration documentation. Sprint 5 uses Regular Poll mode; Quiz mode remains a possible future standalone practice/assessment feature. Group explanation participation is configurable with a 60% default, using distinct eligible snapshot students with valid current responses and upward rounding. No application behavior or schema changes are included.
- DC-57 adds the API-owned message outbox in revisions `0009_message_outbox` and `0010_outbox_refs`, including nonblank poll-reference integrity. Atomic challenge publication/closure events use a manually invoked injected-provider dispatcher with `SKIP LOCKED`, after-commit provider calls, retry scheduling, and fail-closed reconciliation for ambiguous outcomes. Threshold generation, automatic scheduling, and live adapters remain deferred.
- DC-56 adds typed provider-neutral poll/message contracts, an asynchronous messaging protocol, sanitized delivery error categories, and an instance-local deterministic fake. Open poll payloads reject answer-key fields. No live adapter or production wiring is added.
- DC-55 adds immutable eligible-student challenge snapshots, service-side complete-roster verification under lock, and database checks for nonempty publication and participant immutability. Snapshot staging remains internal and caller-transaction-owned; publication remains fail-closed until DC-57 adds the outbox.
- DC-54 adds authenticated challenge management endpoints and validated draft lifecycle operations. Publication and first-time closure fail closed with `503` until their required transactional outbox component is implemented.
- DC-54 review follow-up establishes student/group/catalog/question/challenge lock ordering, validates local challenge-day/deadline alignment, and tests timezone-only deadline preservation.
- Concurrent draft PATCH requests now reject stale validation inputs with `409` after comparing all date/timezone/deadline source fields under the final challenge row lock.

- DC-53 adds the registered Challenge model and revision `0007_challenges`, with restrictive references, group/date uniqueness, timezone-aware lifecycle checks and triggers, explicit delete rejection, RLS/browser-role restrictions, and guarded PostgreSQL coverage. Repeat-close idempotency remains a DC-54 service behavior; message outbox persistence remains unimplemented.

- DC-52 accepts the challenge lifecycle, timezone, mixed-grade eligibility snapshot, idempotent closure, immutable question reference, and provider-independent outbox design. DC-53 and DC-55 implement challenge and snapshot persistence; outbox and operational publication remain deferred to DC-57.
- DC-51 adds staff-only question-bank listing, author-scoped editing, lifecycle review/publication, active topic/class eligibility, atomic option replacement, and explicit answer-key-safe response schemas with API and PostgreSQL coverage.
- DC-50 adds registered Question and QuestionOption models with revision `0006_questions_and_options`, class-specific indexes, restrictive references, RLS/browser-role denial, immutable lifecycle triggers, and deferred transaction-level answer-option integrity.

- DC-49 adds authenticated subject/topic CRUD and class applicability filters with stored Admin/Teacher authorization, normalized validation, row-locked lifecycle checks, atomic association replacement, and sanitized conflict/database responses.
- DC-48 adds Subject, Topic, and TopicAcademicClass persistence in revision `0005_subjects_and_topics`, including case-insensitive catalog indexes, restrictive grade associations, seeded Mathematics topics for existing grades 3–5, audit triggers, RLS, and browser-role access denial. Subject/topic APIs remain DC-49 scope.
- DC-47 adds owner-scoped group and membership APIs with stored Admin/Teacher authorization, active-class/student eligibility, soft membership removal and rejoin history, lifecycle conflict checks, transaction row locks, and focused API/PostgreSQL tests.
- DC-46 adds registered LearningGroup and GroupMembership models with a reversible `0004_groups_and_memberships` migration, restrictive foreign keys, membership lifecycle constraints, partial indexes, immutable audit triggers, and RLS/browser-role restrictions. APIs and ownership or membership lifecycle services remain deferred to DC-47.
- DC-45 adds Admin/Teacher class and student roster APIs with strict request/response schemas, transaction-locked class/student lifecycle checks, active-class reactivation validation, Admin-only login-profile linking, and database-free authorization/error tests.
- DC-44 adds registered Student and AcademicClass models, a reversible `0003_students_and_classes` migration, grades 3–5 seed data, audit triggers, RLS/browser-role restrictions, and metadata/offline migration coverage. HTTP endpoints remain deferred to DC-45.
- DC-43 adds active-profile resolution, stored Admin/Teacher role dependencies, and authenticated profile GET/PATCH endpoints with allowlisted display-name updates and automated authorization tests.
- Hardened DC-42 PostgreSQL integration checks with per-physical-connection identity verification, independent Docker cluster pinning guidance, destructive migration preflight/recovery, SQLSTATE-specific permission assertions and targeted cleanup reporting.
- Added reusable opt-in PostgreSQL integration fixtures, cluster identity and loopback guards, DC-42 database/security/migration tests, and disabled local Supabase Analytics; ordinary pytest remains database-free.
- Configured an isolated local Supabase project for DC-42 PostgreSQL integration work with dedicated ports, Alembic-only application migration ownership, disabled CLI seeding, and documented remote-fallback safeguards.
- DC-42 resolves live Alembic false positives by filtering schema/table ownership and representing `public` application tables as PostgreSQL default-schema metadata; live `alembic check` reports no new operations.
- DC-42 review follow-up gives the profile audit trigger a migration-owned name, excludes the Supabase Auth schema from Alembic autogeneration, and documents trusted API principal diagnostics plus disposable PostgreSQL validation.
- DC-42 adds Supabase-linked profiles, explicit Admin and Teacher assignments, verified-subject lookup and the reversible PostgreSQL migration. HTTP behavior is unchanged.

- Designed the nine-entity core domain model, documented PostgreSQL constraints and lifecycle conventions, added the Mermaid ERD, and recorded the decisions in ADR-005.
- Added authenticated `GET /api/v1/auth/me`, returning only the verified JWT subject as `user_id`, with token-free endpoint tests and local verification guidance.
- Added environment-driven Supabase ES256 JWT verification through JWKS, separated framework-independent verification from the auth module's FastAPI dependency, sanitized 401/503 responses, and isolated key-rotation and credential-safety tests.
- Added the SQLAlchemy declarative Base and Alembic setup with application settings, explicit model registry, and an empty baseline migration; documented schema migration commands.
- Added sanitized database connectivity failure logging and a 10-second PostgreSQL connection timeout.
- Added secure, environment-based Supabase PostgreSQL connectivity using SQLAlchemy 2.x and psycopg 3, lazy engine/session setup, sanitized database health checks, isolated tests, and local connection guidance.
- Added frontend and backend GitHub Actions CI workflows with pull request path filtering from the merge base, read-only permissions, and weekly Dependabot updates; documented branch protection and repository security settings. Deployment/CD remains out of scope.
- Added a reusable Daily Challenge development skill for Jira work and standalone project maintenance, with non-Jira commit guidance.
- Added the DC-26 process health endpoint at `/api/v1/health`, explicit FastAPI debug configuration, and isolated pytest coverage for health and OpenAPI behavior.
- Scaffolded the DC-25 FastAPI backend with uv-managed dependencies, Pydantic settings, an application factory, and a central `/api/v1` router; documented backend setup and package boundaries.
- Replaced the frontend starter README, clarified student-facing landing and planned teacher-facing POC functionality, and exposed the sample challenge question and answer choices to screen readers.
- Configured the DC-24 frontend foundation with Tailwind v4 theme tokens, a responsive student landing page, shadcn/ui generator settings, and Prettier formatting scripts.
- Documented one feature branch and one pull request per Jira Story, including shared subtask work, across the Git workflow, agent, and Cursor guidance.
- Scaffolded the DC-23 frontend with TypeScript, App Router, Tailwind CSS, and a minimal landing page.
- Added frontend prerequisites, structure, and commands to docs/12-Frontend-Setup.md.
- Added root-level agent guidance for project architecture, coding, security, Git workflow, and documentation practices.
- Documented the simplified GitFlow branching, pull request, release, and hotfix workflow.
- Bootstrapped the initial repository structure and project documentation.
- Recorded the initial architecture decisions and security principles.

- Restricted DC-42 integration execution to the ordinary PostgreSQL suite through an isolated PowerShell runner; destructive lifecycle tests are disabled pending complete safeguards. Added explicit pytest integration opt-in and documented target identity, transaction handling, cleanup, and deferred limitations.
- DC-57: enforce durable poll-reference integrity and cover guarded outbox retry, failure, concurrency, and reconciliation paths.
