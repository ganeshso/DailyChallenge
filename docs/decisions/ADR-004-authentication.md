# ADR-004: Use Supabase Auth

- Status: Accepted
- Decision: Use Supabase Auth for identity; FastAPI validates Supabase-issued JWTs.
- Context: Avoid building a custom authentication system for the POC.
- Consequences: Authorization remains enforced by the API, including role and resource ownership checks.
