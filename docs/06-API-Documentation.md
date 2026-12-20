# API Documentation

API version prefix: `/api/v1`

Planned endpoint groups:

- Authentication: `/auth`
- User profiles: `/users`
- Classes: `/classes`
- Students: `/students`
- Groups: `/groups`
- Questions: `/questions`
- Challenges: `/challenges`
- Reports: `/reports`
- Telegram webhook: `/webhooks/telegram`

The live FastAPI OpenAPI document will become the source of truth once the API scaffold is implemented.

## Authentication dependency

Protected endpoints use `app.modules.auth.dependencies.get_current_user`. It accepts a Supabase-issued Bearer access token and delegates JWT/JWKS verification to framework-independent primitives in `app.core.security`. The dependency returns an identity based on the validated `sub` claim only.

### `GET /api/v1/auth/me`

Returns the minimal identity from the verified access token. The endpoint does not accept a user ID or role in query parameters or a request body, and it does not return other token claims.

Authentication: `Authorization: Bearer <supabase-access-token>`

Successful response (`200 OK`):

```json
{
  "user_id": "verified-user-123"
}
```

Error responses:

| Status | Meaning | Example |
| --- | --- | --- |
| `401 Unauthorized` | Missing, malformed, invalid, or expired Bearer token. Includes `WWW-Authenticate: Bearer`. | Missing: `{"detail":"Not authenticated."}`; invalid/expired: `{"detail":"Invalid authentication credentials."}` |
| `503 Service Unavailable` | Supabase JWT configuration is missing/invalid or the signing-key service cannot be reached. | Misconfigured: `{"detail":"Authentication is not configured."}`; JWKS unavailable: `{"detail":"Authentication service is unavailable."}` |

For local configuration and a token-based `curl` example, see [Backend Setup](13-Backend-Setup.md#supabase-auth-jwt-verification).

## User profiles

Both profile endpoints require `Authorization: Bearer <supabase-access-token>`. The verified JWT `sub` is the only identity source. The API resolves the matching application profile and roles from PostgreSQL; JWT role claims and caller-supplied IDs or roles do not grant authorization. Missing, suspended, or deactivated profiles receive `403 Forbidden`. A malformed verified subject receives `401 Unauthorized`. Database failures return a sanitized `503 Service Unavailable`.

### `GET /api/v1/users/me`

Returns the active caller's application profile and stored roles:

```json
{
  "user_id": "00000000-0000-0000-0000-000000000000",
  "display_name": "A Teacher",
  "account_status": "active",
  "roles": ["teacher"]
}
```

The `roles` array may be empty. Admin and Teacher role checks use reusable `require_roles(...)` dependencies and authorize when the profile has any requested stored role. Profiles without assignments receive no staff privileges.

### `PATCH /api/v1/users/me`

Updates only the authenticated caller's display name:

```json
{"display_name":"A Teacher"}
```

Names are trimmed and must contain 1–120 characters after trimming. Additional properties such as `user_id`, `account_status`, or `roles` are rejected with `422 Unprocessable Entity`. The response has the same allowlisted profile shape as `GET /api/v1/users/me`.
