# API Documentation

API version prefix: `/api/v1`

Endpoint groups:

- Authentication: `/auth`
- User profiles: `/users`
- Classes: `/classes`
- Students: `/students`
- Groups: `/groups`
- Questions: `/questions`
- Challenges: `/challenges`
- Reports: `/reports`
- Telegram webhook: `/webhooks/telegram`

The live FastAPI OpenAPI document describes implemented endpoints. The endpoint contracts below summarize supported authentication and behavior.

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

## Academic classes

Class routes require an active profile with a stored Admin or Teacher role to read. Creation, updates, and deactivation require Admin. Responses contain only the class UUID, grade level, optional description, lifecycle status, and audit timestamps.

### `GET /api/v1/classes` and `GET /api/v1/classes/{id}`

Return all grade catalog rows ordered by grade level, or one row. Missing IDs return `404`.

### `POST /api/v1/classes`

Admin creates a grade from 1 through 12. Description is optional; status defaults to `active` and may be `inactive`. Unexpected fields are rejected. Duplicate grade levels return `409`.

```json
{"grade_level":6,"description":"Middle grade","status":"active"}
```

### `PATCH /api/v1/classes/{id}`

Admin may change grade level, description, or status. A grade must remain in range 1–12. Deactivation returns `409` while an active student references the class. Class deactivation locks its class row while checking the roster; student creation, reassignment, and reactivation use the same transaction-scoped class locks. Duplicate grade values also return `409`.

## Student roster

All student routes require an active profile with a stored Admin or Teacher role. Teachers and Admins manage the shared roster. Only Admin may set or clear `user_profile_id`; all other clients receive `403`. Responses include only student ID, display name, class ID, optional linked profile ID, status, and audit timestamps.

### `GET /api/v1/students` and `GET /api/v1/students/{id}`

List or retrieve roster rows. The list accepts optional `academic_class_id` and `status=active|inactive` filters. Missing IDs return `404`.

### `POST /api/v1/students`

Create a student in an existing active class. Display names are trimmed and must contain 1–120 characters. A profile association is optional and may be supplied only by Admin. Invalid or inactive classes and missing profiles return `422`; duplicate profile links return `409`.

```json
{"display_name":"A Student","academic_class_id":"00000000-0000-0000-0000-000000000000"}
```

### `PATCH /api/v1/students/{id}`

Update display name, class assignment, status, or (Admin only) profile association. Class reassignment and reactivation require an existing active class. Set status to `inactive` to deactivate a student; there is no hard-delete endpoint. Unexpected fields and invalid names or statuses return `422`.

Database failures use sanitized `503` responses. Authorization is resolved from stored roles; request fields and JWT role claims do not grant access.

## Learning groups and memberships

All group endpoints require an active application profile and a stored Admin or Teacher role. Admins can manage every group. Teachers can list and manage only groups owned by their verified application profile; another teacher's group is returned as `404`. Group ownership is assigned from the profile resolved through the verified JWT and cannot be supplied or changed by the client. Responses omit owner identity and unrelated student profile data.

### `GET /api/v1/groups` and `GET /api/v1/groups/{group_id}`

List groups visible to the caller or retrieve one authorized group. Admins see all groups; Teachers see only their own. Group responses contain `id`, `name`, optional `academic_class_id`, `status`, and audit timestamps.

### `POST /api/v1/groups`

Create a group. An omitted or null `academic_class_id` creates a mixed-grade group; a class ID creates a class-specific group. Active class-specific groups require an existing active class. Names are trimmed and must contain 1–120 characters. Status defaults to `active`.

```json
{"name":"Grade 4 Maths","academic_class_id":"00000000-0000-0000-0000-000000000000"}
```

### `PATCH /api/v1/groups/{group_id}`

Update the name, optional class context, or status. Deactivation returns `409` while active memberships exist. A class change returns `409` if it would make an active membership incompatible. Active class-specific groups require an active class. Ownership, roles, and audit fields are rejected as unexpected input. There is no hard-delete operation.

### `GET /api/v1/groups/{group_id}/members`

Return active members for an authorized group. Each response contains only membership ID, student ID, display name, academic class ID, student status, and join time.

### `POST /api/v1/groups/{group_id}/members`

Add one active student using `{"student_id":"..."}`. The group and student must be active. A class-specific group accepts only students assigned to that class. Duplicate active memberships return `409`; incompatible or inactive student/class selections return `422`.

### `DELETE /api/v1/groups/{group_id}/members/{student_id}`

Leave the active membership. The API marks the existing row inactive and records `deactivated_at`; it does not delete history. Rejoining creates a new membership row. Missing active membership returns `404`.

All routes use explicit response schemas and sanitized database errors (`503`). Group, student, and class lifecycle operations use PostgreSQL row locks to serialize eligibility checks. Student deactivation or reassignment is rejected when it would invalidate active memberships, and a class cannot be deactivated while an active group uses it.

## `PATCH /api/v1/users/me`

Updates only the authenticated caller's display name:

```json
{"display_name":"A Teacher"}
```

Names are trimmed and must contain 1–120 characters after trimming. Additional properties such as `user_id`, `account_status`, or `roles` are rejected with `422 Unprocessable Entity`. The response has the same allowlisted profile shape as `GET /api/v1/users/me`.
