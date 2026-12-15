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

## Messaging boundary

Challenge and scoring services must not call Telegram SDK methods directly. They should depend on a messaging-provider interface so another provider can be added without changing core business logic.

## Background work

Start with a database-backed transactional outbox. Manual publishing is sufficient for the first POC. Add a lightweight scheduler only when required; avoid Redis/Celery initially.
