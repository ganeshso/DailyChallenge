# API Documentation

API version prefix: `/api/v1`

Planned endpoint groups:

- Authentication: `/auth`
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
