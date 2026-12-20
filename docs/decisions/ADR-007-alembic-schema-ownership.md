# ADR-007 — Alembic schema ownership and comparison

- Status: Accepted for DC-42.
- Date: 2026-12-20

## Context

The Supabase PostgreSQL database contains application-owned objects alongside objects managed by Supabase in schemas such as `auth`, `realtime`, `storage`, and `vault`. The application uses `public` as PostgreSQL's default schema. Live Alembic comparison must detect application drift without proposing operations against Supabase-owned objects or treating equivalent schema names as different foreign-key targets.

## Decision

Application models represent the configured `public` default schema with SQLAlchemy `schema=None`. Alembic runs with schema comparison enabled and a reusable `include_name` filter that permits the default/public schema and registered application tables only. All other schemas and unmanaged objects within `public` are excluded before reflection.

Keep external foreign-key targets explicitly schema-qualified. For example, `UserProfile.id` references `auth.users.id`, but `auth.users` is declared in separate, non-application metadata and is never registered for Alembic DDL. Application-to-application FKs use unqualified default-schema names to match PostgreSQL reflection.

## Consequences

- Alembic continues to compare columns, indexes, constraints, and foreign keys on registered application tables. The filter does not disable foreign-key or schema comparison globally.
- New application models must be imported into the central registry to enter comparison. Unregistered public objects are deliberately ignored.
- Because the filter is metadata-driven, a table removed from the registry is no longer considered application-managed by autogeneration. Table removal must therefore be delivered through an explicit reviewed migration, and model registry edits require review against migration history.
- Supabase-managed schemas are never candidates for generated create, alter, or drop operations.
- This filter is not a database security control and does not replace grants or RLS.

## Validation

Tests cover schema allowlisting, unmanaged public object exclusion, external Auth FK preservation, and genuine application column/FK drift. Live `alembic check` is the final verification against the configured development database. Do not apply generated migrations as a way to resolve comparison output without identifying a real database defect.
