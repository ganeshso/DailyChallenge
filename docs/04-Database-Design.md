# Database Design

## Initial entity candidates

- users
- classes
- students
- groups
- student_groups
- topics
- questions
- question_options
- challenges
- challenge_polls
- poll_responses
- response_events
- badges
- student_badges
- point_transactions
- messaging_identities
- messaging_groups
- telegram_updates
- notification_outbox

## Data rules

- Use UUID primary keys for application entities.
- Store external Telegram identifiers as text.
- Enforce one daily challenge per group and challenge date.
- Enforce one current response per student per challenge; preserve response history separately.
- Snapshot eligible student count at publish time.
- Do not expose `is_correct` in student-facing question-option responses.
- Use an auditable points ledger rather than storing only a mutable balance.
- Make webhook updates and outbound notifications idempotent.

This document is an initial design baseline. Update it when the implemented schema is agreed.

## SQLAlchemy metadata and migration baseline

The shared SQLAlchemy 2.x declarative base is `app.db.Base`. Feature-owned model modules are registered for Alembic by importing them from `app/db/model_registry.py`; model modules import the base directly to avoid a reverse dependency. The initial Alembic revision is intentionally empty because no domain models have been approved for implementation. Applying it records the revision in Alembic's `alembic_version` table and does not create or alter domain tables. See [Backend Setup](13-Backend-Setup.md) for migration commands.
