# System Architecture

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

Challenge and scoring services must not call Telegram SDK methods directly. They should depend on a messaging-provider interface so another provider can be added without changing core business logic.

## Background work

Start with a database-backed transactional outbox. Manual publishing is sufficient for the first POC. Add a lightweight scheduler only when required; avoid Redis/Celery initially.

## Accepted DC-52 challenge architecture design (not implemented)

The accepted challenge-domain design is documented in [ADR-009](decisions/ADR-009-challenge-lifecycle-and-outbox.md), [Database Design](04-Database-Design.md), and [Database ERD](05-Database-ERD.md). `challenges`, `challenge_participants`, and `message_outbox` are accepted design entities only; they are not implemented tables, models, or services.

Challenge domain services will own group/question compatibility, role and owner authorization, state transitions, and publication-time student snapshots. Publishing a challenge, inserting its immutable eligible-student snapshot, and adding its provider-neutral outbox event must commit in one PostgreSQL transaction. Provider adapters run only after commit; delivery state remains independent from challenge state. A worker, scheduler, Telegram integration, scoring, and APIs are future implementation work, not part of DC-52.

For a mixed-grade group, one grade-specific question applies only to active students at that question's grade. Staff see the eligible grade and current count before publication; publication recalculates eligibility transactionally and rejects an empty set. The immutable snapshot controls response eligibility but cannot guarantee that a future group messaging provider restricts poll visibility. `Asia/Kolkata` is the POC application default, and every challenge stores an explicit IANA timezone.

DC-54 implements authenticated staff challenge endpoints and draft management in `app.modules.challenges`. The service applies ownership checks, follows the shared row-lock order below, validates eligibility, and maps database conflicts to sanitized API errors. Publication with eligible students and first-time closure return 503 without changing state until DC-55 supplies participant snapshot persistence and DC-57 supplies transactional outbox persistence. Both stories must integrate their writes into the same transaction as each lifecycle transition; there is no partial publish/close path.

Challenge and related staff workflows use a consistent lock order: eligible student rows (UUID order), group rows (UUID order), subject rows (UUID order), topic rows, academic-class rows (UUID order), question rows, challenge rows, and membership rows when needed. Membership changes keep their existing student-before-group order; draft edits lock their old and target groups in UUID order and take the challenge lock last. The challenge date and close deadline must share a calendar day in the stored IANA timezone. Publication preflight also requires the current local date to match `challenge_date`; a timezone-only draft edit preserves the absolute deadline and rechecks its local date.
