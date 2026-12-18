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
