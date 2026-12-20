# ADR-006 — Explicit application role assignments

Accepted for DC-42 under DC-35.

ADR-005 separates identity from authorization. A profile can hold both initial roles or neither. A single profile column cannot express this without combining values.

Store one row per grant in `public.user_profile_roles`. The composite key prevents duplicates. Grant by trusted insert and revoke by deleting that pair. Profile deletion removes all grants. Suspension preserves assignments but must prevent access. No automatic provisioning, default grants or role-management endpoints are introduced. This table records current grants only, without grant history.

Both application tables use RLS with no browser policies and revoke `PUBLIC`, `anon`, and `authenticated` privileges. FastAPI connects through a trusted server-side PostgreSQL principal; it must have the required table privileges and either own the tables or have a deliberate RLS bypass arrangement. Do not weaken RLS to accommodate the backend. Verify the actual principal and effective access using the read-only queries in Backend Setup before integrating profile reads.

The profile audit trigger is owned by this migration and calls `public.dc_user_profiles_update_audit_fields()`. Downgrade drops the named trigger before its table, then drops the profile-specific function without `CASCADE`.

DC-43 must translate the repository's malformed Supabase subject `ValueError` into a controlled authentication response at the service or route boundary. The persistence layer remains independent of HTTP exceptions.
