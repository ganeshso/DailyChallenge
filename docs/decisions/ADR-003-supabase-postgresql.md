# ADR-003: Use Supabase PostgreSQL

- Status: Accepted
- Decision: Use Supabase PostgreSQL for the POC database.
- Context: It provides a managed PostgreSQL service with a minimal setup burden.
- Consequences: Use SQLAlchemy and Alembic for application persistence and schema migrations; keep credentials out of source control.
