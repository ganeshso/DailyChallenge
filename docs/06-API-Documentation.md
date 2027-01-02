# API Documentation

## DC-86 publication schedule APIs

[Accepted ADR-014](decisions/ADR-014-scheduling-and-automation.md) is implemented for staff scheduling and due publication. Admins manage any group; Teachers manage only owned groups using the verified active profile and stored role. Scheduling requires an existing draft and an explicitly published compatible question. It never creates or approves questions.

| Method and path                                                       | Operation                                                                                                                                                  |
| --------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `POST /api/v1/challenges/{challenge_id}/publication-schedule`         | Create and approve a schedule. Defaults to 17:00 Asia/Kolkata and a 15-minute grace. `authorize_automation` is an explicit human grant and defaults false. |
| `GET /api/v1/challenges/{challenge_id}/publication-schedule`          | Read the schedule for an authorized challenge group.                                                                                                       |
| `PATCH /api/v1/challenges/{challenge_id}/publication-schedule`        | Change local time, timezone or grace; increments version, revokes the old grant and requires reapproval.                                                   |
| `POST .../reapprove`                                                  | Approve the current schedule/resource version; automation authorization must be requested again explicitly.                                                |
| `POST .../pause`, `.../resume`, `.../cancel`, `.../revoke-automation` | Apply the corresponding authorized lifecycle operation. Cancellation retains the draft.                                                                    |

The internal `scheduling.publish_due_schedules` entry point scans at most 100 candidates and publishes at most 10. It has no HTTP route and does not accept an actor identity. It reuses existing publication snapshot/outbox logic and requires mapping preflight. Manual publication remains supported. DC-87 calls this entry point from the disabled-by-default one-shot runner; no HTTP route, FastAPI startup task, recurring loop or scheduler installation is added.

The accepted design distinguishes manual-only challenges from challenges carrying an explicit, version-bound human grant for automation. Existing manual settlement remains available for both. Automatic settlement must revalidate the grant, initiator/ownership and complete eligible response evidence through a trusted internal authorization path; no route, JWT impersonation or automated settlement implementation is added here.

## DC-77 API impact

DC-83, DC-79, and DC-80 add no route. The existing one-shot inbound command processes validated receipts, due response finalizations, expired/early-complete closures, authenticated poll-state reconciliation, and eligible explanation handoff staging. Frozen responses and correctness remain private server-side evidence; no student or webhook response reveals them. Provider delivery remains a separate DC-81 operator action, not a public API.

The existing challenge API paragraph below describes legacy behavior. DC-78 new-policy challenges keep the local publication-date gate but derive their immutable UTC deadline from actual publication time and frozen poll duration, so the poll may close after local midnight.

For `participation-v1` settlement, the existing staff settle route remains the entry point but readiness changes: require one immutable finalization per publication-snapshot participant and complete DC-73-relevant receipt evidence, then validate the complete append-only history against inbox tombstones and rederive its first-answer anchor, effective deadline, unique terminal sequence, and outcome before writing ledger references. Cleared payloads do not remove the history verification requirement. Provider close-message delivery and provider closure reconciliation do not block points or badges. The complete group explanation handoff is separate and waits for authoritative closure evidence for the original poll. `legacy-current-v1` challenges keep the existing settle contract and current-response/history checks. No route or response schema changes are implemented by DC-83.

Future staff settings retain 240/5/60 and add 60-minute participation evaluation and private explanation delays plus 100% early-completion threshold; all six freeze at publication. No student-facing correctness or explanation response is added.

## Telegram group mappings (DC-60)

- `GET /api/v1/groups/{group_id}/telegram-mapping`: Admins may read any mapping; Teachers may read only an owned group's mapping. Missing groups/mappings follow the group API's 404 behavior.
- `PUT /api/v1/groups/{group_id}/telegram-mapping`: Admin only. Body is exactly `{ "telegram_chat_id": <signed int64> }`; the server verifies bot identity, group type, membership and poll permission before storing or reactivating the mapping.
- `DELETE /api/v1/groups/{group_id}/telegram-mapping`: Admin only; soft-deactivates while preserving the row and historical references.

Mapping writes return 409 for stale concurrent state, duplicate destinations or unresolved publication work. Telegram verification failures return sanitized 422 responses. This API does not publish or close polls.

API version prefix: `/api/v1`

Endpoint groups:

- Authentication: `/auth`
- User profiles: `/users`
- Classes: `/classes`
- Students: `/students`
- Groups: `/groups`
- Subjects and topics: `/subjects`, `/topics`
- Questions: `/questions`
- Challenges: `/challenges`
- Reports: `/reports`
- Telegram webhook: `/webhooks/telegram`

## Student Telegram identity linking (DC-66 implemented)

The following routes require a verified Supabase identity with an active profile and stored Admin role:

- `POST /api/v1/admin/students/{student_id}/telegram-identity-link`: issues a one-time, 15-minute private-bot link credential. The response returns the deep link once with `Cache-Control: no-store`; credential values must never be logged. The server uses the configured bot username, bot ID, and HMAC pepper. The Admin independently verifies the intended student and privately delivers the link. A private `/start` proof is consumed by the `telegram_inbound_dispatch` one-shot command, and only a pending request with an in-window durable receipt can create an identity. Enforce at most five attempts per request and five attempts per provider user per 15 minutes.
- `DELETE /api/v1/admin/students/{student_id}/external-identities/{identity_id}`: idempotently revokes a Telegram external identity and all pending link requests for the student and bot account. Identity history is retained.

## Telegram inbound webhook (DC-65 implemented)

`POST /api/v1/webhooks/telegram` is implemented; it uses HTTPS and no Supabase Bearer token. It requires a dedicated secret header, accepts bounded normalized `poll_answer` and private `/start` proof updates, and returns empty `200` only after the unique inbox row commits. Authenticated unsupported update kinds and malformed supported events are acknowledged with `200` without insertion. Database receipt failure returns retryable `503`. Requests are limited to 16 KiB; a bounded process-local source limiter defaults to 60 requests per peer per 60 seconds and ignores forwarding headers. Secret overlap is at most 24 hours; compromised secrets must be invalidated immediately. The route returns no identity, vote selection, correctness, explanation, or processing details. DC-68 atomically persists current response/history/inbox completion; DC-83 adds stale-sequence history and finalizes due participation-v1 responses from immutable receipts. Correctness remains server-side. No response API is exposed.

No response/student polling API is implemented. Exact staff visibility of response details is a future decision. The one-shot command processes private identity starts and eligible poll answers, then finalizes due participation-v1 participants only after relevant receipts and ambiguity gates are clear. An unresolved association, identity proof, or sequence boundary prevents finalization. No scheduler or exact five-minute dispatch SLA is provided. See [ADR-011](decisions/ADR-011-secure-inbound-responses-and-student-identity-linking.md) and accepted ADR-013.

DC-69 adds end-to-end validation without adding an API route or changing response visibility. The authenticated Admin link endpoint, secret-authenticated webhook, durable inbox, manual processor, and private server-side correctness evaluation remain the existing interfaces. Webhook responses contain no student identity, selected option, correctness, or processing result; no student response endpoint exposes the answer key.

## Challenge management (DC-54)

DC-78 creates staff-managed `participation-v1` drafts with six bounded settings: poll duration (240 min, 1 to 600), answer revision (5 min, 1 to 60), participation threshold (60%, 1 to 100), participation evaluation delay (60 min, 1 to 600), private explanation delay (60 min, 1 to 600), and early completion threshold (100%, 1 to 100). Draft create and patch operations require the existing Admin or owning Teacher authorization. Publication freezes all six values with participant and ceiling-rounded count snapshots. New-policy deadlines are calculated from actual publication time and may cross local midnight. Legacy challenges retain stored-deadline behavior. Finalization and follow-up messaging/early closure behavior are out of scope.

The authenticated Admin and Teacher endpoints support challenge listing, draft creation, detail retrieval, draft updates, publication, and closure under `/api/v1/challenges`. Teachers see and manage challenges only for groups they own; Admins can manage all groups. Creation and updates validate active groups, currently published questions, active catalog references, class compatibility, IANA timezone and close-time validity. Legacy challenges require `challenge_date` and `closes_at` on the same calendar day in the declared timezone. New-policy publication is allowed only on the local challenge date; its frozen deadline may cross midnight. A timezone-only draft update keeps the existing absolute deadline instant and is rejected if the deadline would fall on a different local date after the timezone change. The creator is always taken from the authenticated profile. Responses contain challenge metadata and question IDs, but no question text, options, or answer keys.

Draft PATCH operations validate against an initial read, acquire context locks in the documented order, then lock the challenge row last. They compare group, question, date, timezone, deadline, policy version, and all settings with the initial values after locking. If another update changed any of those fields, the request returns `409` and must be retried against the current representation.

Publication revalidates the group, question, local challenge date, deadline, and complete eligible roster under the established lock order. It inserts the immutable participant snapshot, freezes settings/counts and the publication-derived deadline, changes the challenge to `published`, and writes one `challenge_published` outbox event in a single transaction. The provider-neutral poll payload contains revision-window instructions and that exact deadline. For `participation-v1`, settlement now requires immutable finalization for every snapshot participant and scores the frozen history reference. Legacy settlement continues to use the legacy current-response/history validation path. Empty eligibility returns `422`; any persistence failure rolls back all three publication components. Repeating publication returns the existing published challenge without rebuilding the snapshot or event and does not revalidate the current roster, question status, or publication deadline. The response confirms database publication; it does not confirm provider delivery. First-time closure changes the lifecycle state and inserts one `challenge_closed` event atomically. Repeating closure returns the existing closed challenge without changing its timestamp or adding another event. Outbox delivery is explicit and manual through the injected messaging provider; delivery failures do not change challenge lifecycle state.

## Scoring and rewards API (DC-73 through DC-75 implemented; DC-76 end-to-end validated)

The accepted contracts below are defined in [ADR-012](decisions/ADR-012-scoring-and-rewards-architecture.md). DC-73 registers the settlement route and response schema; DC-75 registers the leaderboard and progress read routes. Settlement, ledger, badge persistence, and staff read APIs are implemented. No student-facing badge or leaderboard API is provided.

All operations require a verified Supabase JWT subject, active application profile, and stored Admin or Teacher role. Admins may access any group. Teachers may settle and read only owned groups. The server derives the actor and all scoring evidence; no request accepts an acting profile, role, correctness, points, totals, or badge count.

### `POST /api/v1/challenges/{challenge_id}/settle` (implemented by DC-73)

Manual, empty-body operation. It succeeds only after database closure and a fail-closed readiness proof that the original successful poll association and publication participant snapshot are intact and every potentially relevant strictly pre-cutoff inbound event is processed or reviewed. For `participation-v1`, all participants must have an immutable terminal finalization and scoring uses its exact response-history reference. For legacy policy, correctness is derived from the final accepted current response. The relevance window is `published_at <= received_at < effective_cutoff`, where `effective_cutoff = min(closes_at, closed_at)`; a timely response may finish processing after closure. It does not wait for Telegram close-message delivery.

First success returns `201 Created`; an idempotent retry returns `200 OK` with the existing settlement and policy version. Example:

The implementation maps the persisted settlement primary key explicitly to `settlement_id`. Ownership authorization precedes lifecycle-specific errors, and HTTP regressions cover first settlement, idempotent retry, unauthorized Teacher access, invalid lifecycle, and sanitized not-ready responses.

```json
{
  "settlement_id": "00000000-0000-0000-0000-000000000000",
  "challenge_id": "00000000-0000-0000-0000-000000000000",
  "policy_version": "scoring-v1",
  "participant_count": 24,
  "answered_count": 18,
  "correct_count": 13,
  "settled_at": "2026-12-28T12:00:00Z"
}
```

Return sanitized `409 settlement_not_ready` when evidence is pending, processing, quarantined, ambiguous, or indeterminate; `409 challenge_not_settleable` for a challenge that is not closed; `404` for a missing challenge; `403` for missing role/ownership; and sanitized `503` on database failure. Do not disclose which student, poll, provider, identity, inbox row, or error caused a readiness hold.

### `GET /api/v1/groups/{group_id}/leaderboard` (implemented by DC-75)

Staff-only all-time settled group results. DC-75 returns the full population without pagination; there is no month filter, global leaderboard, or student/public access. Return the group ID, read `as_of`, and entries containing authorized `student_id`, the most recent participant display-name snapshot, `total_points`, competition `rank`, and badge counts by approved code. The population is the distinct union of participants in settled challenge snapshots, so students with zero points remain visible even if current membership changed. Empty settlement history returns an empty `entries` array. Rank uses points only; case-insensitive display label and student UUID order entries within a shared rank without changing it. The service checks that every committed settlement has its full immutable participant ledger before returning results. Totals, display labels, badge counts, and that completeness check are evaluated in one PostgreSQL statement snapshot.

Example response:

```json
{
  "learning_group_id": "00000000-0000-0000-0000-000000000000",
  "as_of": "2026-12-28T12:00:00Z",
  "entries": [
    {
      "rank": 1,
      "student_id": "00000000-0000-0000-0000-000000000001",
      "display_name": "Asha",
      "total_points": 20,
      "badge_counts": { "daily_star": 2, "maths_explorer": 0 }
    },
    {
      "rank": 2,
      "student_id": "00000000-0000-0000-0000-000000000002",
      "display_name": "Bina",
      "total_points": 10,
      "badge_counts": { "daily_star": 1, "maths_explorer": 0 }
    },
    {
      "rank": 2,
      "student_id": "00000000-0000-0000-0000-000000000003",
      "display_name": "Charu",
      "total_points": 10,
      "badge_counts": { "daily_star": 1, "maths_explorer": 0 }
    },
    {
      "rank": 4,
      "student_id": "00000000-0000-0000-0000-000000000004",
      "display_name": "Dev",
      "total_points": 0,
      "badge_counts": { "daily_star": 0, "maths_explorer": 0 }
    }
  ]
}
```

### `GET /api/v1/groups/{group_id}/students/{student_id}/progress` (implemented by DC-75)

Staff-only all-time summary for a student eligible in at least one settled challenge snapshot in the group. Return the group/student IDs, latest authorized display-name snapshot, settled-challenge count, answered, correct, incorrect, retracted, no-response, unanswered, answer rate, correctness rate, total points, and scoped badge counts. `no_response_count` means no accepted current response, including missing, invalid, or ineligible updates. `answered = correct + incorrect`; `unanswered = retracted + no-response`, so retracted is an explicitly documented subset. Answer rate is answered / settled participant challenges and is `null` when the denominator is zero; correctness rate is correct / answered and is `null` when no answers exist. Percentages are rounded to one decimal place. The aggregates, participant label, badge counts, and ledger-completeness check use one PostgreSQL statement snapshot. Do not return selected options, provider identifiers, or answer-key data. A student outside the group's settled snapshot population receives a sanitized `404`.

Example response for two settled participant challenges with one correct answer and one withdrawal:

```json
{
  "learning_group_id": "00000000-0000-0000-0000-000000000000",
  "student_id": "00000000-0000-0000-0000-000000000001",
  "display_name": "Asha",
  "settled_challenges_count": 2,
  "answered_count": 1,
  "correct_count": 1,
  "incorrect_count": 0,
  "retracted_count": 1,
  "no_response_count": 0,
  "unanswered_count": 1,
  "answer_rate": 50.0,
  "correctness_rate": 100.0,
  "total_points": 10,
  "badge_counts": { "daily_star": 1, "maths_explorer": 0 }
}
```

### DC-76 automated end-to-end validation

The guarded PostgreSQL regression `test_scoring_rewards_settlement_and_staff_reads_end_to_end` composes the existing DC-68 response processor, DC-73 settlement route, DC-74 award evaluation, and DC-75 leaderboard/progress routes. It covers correct, incorrect, changed-to-correct, withdrawn, and no-accepted-answer outcomes; checks that open and unresolved closed challenges create no settlement, ledger, or award evidence; then processes a timely pre-close receipt after closure and settles successfully. It verifies exact participant ledger evidence, the five-correct Maths Explorer milestone, group-scoped Daily Stars, zero-score ranking, all-time progress denominators, authorized Admin/owner-Teacher reads, and sanitized response fields. Existing focused regressions remain authoritative for cross-owner denial, sticky sequence markers, receipt boundaries, transaction concurrency, and atomic rollback. No new API contract or schema object was added.

Leaderboard pagination remains unimplemented and outside this POC requirement. Automated local validation does not validate live Telegram delivery. Live inbound Telegram validation has not been performed; DC-70 remains the mandatory pre-pilot gate.

The live FastAPI OpenAPI document describes implemented endpoints. The endpoint contracts below summarize supported authentication and behavior.

## Authentication dependency

Protected endpoints use `app.modules.auth.dependencies.get_current_user`. It accepts a Supabase-issued Bearer access token and delegates JWT/JWKS verification to framework-independent primitives in `app.core.security`. The dependency returns an identity based on the validated `sub` claim only.

### DC-91 web authentication flow

The web app signs in and out through Supabase Auth. After any initial session, sign-in, account switch, or token refresh, it calls `GET /api/v1/users/me` with the access token and waits for an active profile with a stored `admin` or `teacher` role before rendering staff content. The browser does not trust role claims or query API-owned tables. Existing API responses remain authoritative: invalid/missing tokens return `401`, missing/inactive profiles and insufficient roles return `403`, and unavailable auth/database configuration returns sanitized `503`. No authentication route or profile contract changed in DC-91. Browser requests use same-origin `/api/v1` and the Next.js rewrite to the configured server-only API origin; all profile requests are `no-store` and are not shared between users.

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

| Status                    | Meaning                                                                                     | Example                                                                                                                                  |
| ------------------------- | ------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| `401 Unauthorized`        | Missing, malformed, invalid, or expired Bearer token. Includes `WWW-Authenticate: Bearer`.  | Missing: `{"detail":"Not authenticated."}`; invalid/expired: `{"detail":"Invalid authentication credentials."}`                          |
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
{ "grade_level": 6, "description": "Middle grade", "status": "active" }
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
{
  "display_name": "A Student",
  "academic_class_id": "00000000-0000-0000-0000-000000000000"
}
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
{
  "name": "Grade 4 Maths",
  "academic_class_id": "00000000-0000-0000-0000-000000000000"
}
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
{ "display_name": "A Teacher" }
```

Names are trimmed and must contain 1–120 characters after trimming. Additional properties such as `user_id`, `account_status`, or `roles` are rejected with `422 Unprocessable Entity`. The response has the same allowlisted profile shape as `GET /api/v1/users/me`.

## Subjects and topics

All subject and topic endpoints require a verified Supabase access token, an active application profile, and a stored Admin or Teacher role. Reads are available to both roles. Admins may create, update, and deactivate subjects. Admins and Teachers may create and update topics and manage their academic-class associations. JWT role claims and client-supplied identity, role, ownership, or audit fields are not trusted; request schemas reject unexpected fields.

### `GET /api/v1/subjects` and `GET /api/v1/subjects/{subject_id}`

List subjects in case-insensitive name order or retrieve one subject. Responses contain `id`, `name`, `description`, `status`, `created_at`, and `updated_at`.

### `POST /api/v1/subjects` and `PATCH /api/v1/subjects/{subject_id}`

Admin creates or updates a subject. Names are trimmed, nonblank, and limited to 100 characters. Names are unique case-insensitively. Status is `active` or `inactive`; deactivation returns `409` while active topics exist. Subjects are never hard-deleted.

```json
{ "name": "Mathematics", "description": null, "status": "active" }
```

### `GET /api/v1/topics` and `GET /api/v1/topics/{topic_id}`

List or retrieve topics. The list accepts optional `subject_id`, `academic_class_id`, and `status=active|inactive` filters. Results use deterministic subject, display-order, name, and ID ordering. A class filter returns topics associated with that existing active class. Responses contain `id`, `subject_id`, `name`, `description`, `display_order`, `status`, `academic_class_ids`, `created_at`, and `updated_at`.

### `POST /api/v1/topics` and `PATCH /api/v1/topics/{topic_id}`

Admin and Teacher may create or update topics. Names are trimmed, nonblank, at most 100 characters, and unique case-insensitively within a subject. `display_order` is a non-negative integer. Active topics require an active subject. New class associations must reference existing active classes; an existing association to a class that later becomes inactive is retained. `academic_class_ids` is optional on create and defaults to an empty list. On PATCH, omission leaves associations unchanged; supplying a list replaces them atomically, including `[]` to remove all. Duplicate IDs are rejected. Inactive subjects cannot receive active topics, and inactive topics cannot be reactivated under an inactive subject. Topics and their historical associations are not hard-deleted.

Topic selection for new class-specific question content must use active topics with an applicable active class. A topic with no class associations is not eligible for class-specific content; DC-51 enforces this on create, classification change, review submission, and publication.

Missing resources return `404`, duplicate subject/topic names and lifecycle conflicts return `409`, invalid names or associations return `422`, and sanitized database failures return `503`. Authentication failures return `401`; missing or inactive profiles and insufficient roles return `403` as defined by the shared authorization dependencies.

## Teacher question bank

All question-bank routes require a verified Supabase token, an active application profile, and a database-stored Admin or Teacher role. Both roles can list and retrieve the shared question bank, including correctness and explanation fields. Admins can create and edit any draft or in-review question and archive any published question. Teachers can create questions, edit and submit their own drafts, review/return/publish any in-review question (including their own), and archive only their own published questions. There is no second-reviewer requirement.

### `GET /api/v1/questions` and `GET /api/v1/questions/{question_id}`

List in deterministic creation-time/UUID order or retrieve one question. The list accepts optional `topic_id`, `academic_class_id`, `difficulty=easy|medium|hard`, and `status=draft|in_review|published|archived` filters. Staff responses explicitly contain question ID, topic/class IDs, text, difficulty, explanation, status, author profile ID, timestamps, and ordered options with `id`, `option_text`, `display_order`, and `is_correct`.

### `POST /api/v1/questions`

Create a draft and its initial options atomically. The server sets `created_by_user_profile_id` from the verified active profile. The request accepts `topic_id`, `academic_class_id`, `question_text`, `difficulty`, optional `explanation`, and optional `options`. Each option accepts `option_text`, positive-smallint `display_order`, and `is_correct`.

```json
{
  "topic_id": "00000000-0000-0000-0000-000000000000",
  "academic_class_id": "00000000-0000-0000-0000-000000000000",
  "question_text": "Which number is even?",
  "difficulty": "easy",
  "explanation": "An even number is divisible by two.",
  "options": [
    { "option_text": "2", "display_order": 1, "is_correct": true },
    { "option_text": "3", "display_order": 2, "is_correct": false }
  ]
}
```

Question and option text are trimmed and must be nonblank. Display orders must be unique and between 1 and 32767. Drafts may have no options or an incomplete option set. Subject, topic, and class must be active, and the topic must be associated with the selected class.

### `PATCH /api/v1/questions/{question_id}`

Edit content only while the question is draft or in review. Omitted fields remain unchanged. Omitted `options` leaves choices unchanged; a supplied list atomically replaces all options. Classification changes require active eligible subject/topic/class records. The body cannot include status, author, identity, roles, or audit fields; use the status route for lifecycle changes. Empty updates return `422`.

### `PATCH /api/v1/questions/{question_id}/status`

Accepts `{"status":"in_review"}`, `{"status":"draft"}`, `{"status":"published"}`, or `{"status":"archived"}` only when it is a permitted next transition: draft to in-review; in-review to draft or published; published to archived. Entering in-review or publishing requires an active applicable catalog and at least two options with exactly one correct option. Return-to-draft and archival do not revalidate historical catalog activity. Published content/options are immutable, archived records are terminal, and published questions cannot be hard-deleted. Corrections require a new draft.

Question and catalog rows are locked in the established subject, topic, class, then question order. Option replacement locks the parent question, deletes old options before inserting replacements, and commits as one transaction. Database triggers and deferred constraints remain the final integrity boundary. Invalid input/associations return `422`, ownership and role denials return `403`, lifecycle/data conflicts return `409`, missing records return `404`, and sanitized database failures return `503`.

There is no student question-bank endpoint. The reusable student-safe schema contract contains only question ID/text and option ID/text/order; it excludes explanations, correctness flags, and answer-key metadata. It is tested independently for schema and serialized payload isolation.
