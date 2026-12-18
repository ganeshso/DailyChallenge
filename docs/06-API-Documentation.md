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

Protected endpoints can use `app.core.security.get_current_user`, which accepts a Supabase-issued Bearer access token verified against the project's ES256 JWKS. It returns an identity based on the validated `sub` claim only. Missing or invalid credentials return HTTP 401 with `WWW-Authenticate: Bearer`; missing auth configuration or unavailable JWKS returns HTTP 503. The profile endpoint `/api/v1/auth/me` is not part of the JWT verification dependency story.
