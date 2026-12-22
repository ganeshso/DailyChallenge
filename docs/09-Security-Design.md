# Security Design

## Question bank and answer-key integrity

Questions and answer options are API-owned tables with RLS enabled and direct `PUBLIC`, `anon`, and `authenticated` privileges revoked. Question author, topic, and academic-class references use restrictive foreign keys. Published question content and IDs are immutable; archival preserves the historical question and its valid answer set. The option trigger locks the parent question and rejects insert, update, or delete after publication or archival. A partial unique index permits at most one correct answer; deferred constraints require at least two options and exactly one correct option before an in-review, published, or archived question transaction commits. Student response schemas must omit correctness and explanation fields; authorized staff schemas use explicit allowlists.

DC-51 implements the staff-only question-bank routes with the active profile and stored Admin/Teacher roles. Authors are set from the verified profile, never request data. Teachers can edit only their own drafts/in-review content and archive only their own published questions; either staff role may review and publish any in-review question. Question and option responses are explicit allowlists. Reusable student-safe schemas contain no correctness, explanation, or other answer-key field, and no student question route is exposed. Catalog eligibility checks lock subject, topic, and class before the question row; option replacement is atomic and preserves the database's deferred answer-set validation.

- Keep all secrets in local environment variables or a managed secret store; never commit them.
- Validate Supabase Auth JWTs in the API.
- Enforce role-based and resource-level authorization in backend services.
- Treat students as minors: collect only necessary data and avoid exposing student information publicly.
- Never return correct-answer flags to student-facing endpoints.
- Validate webhook authenticity and deduplicate incoming updates.
- Apply rate limits to authentication-sensitive and webhook-facing endpoints.
- Avoid logging tokens, passwords, or unnecessary student personal data.

## Application profiles

Pass only the identity from `get_current_user` to `get_user_profile` with the request session. A malformed UUID fails before SQL. A missing row returns `None`. Lookup includes suspended and deactivated profiles, but the active-profile dependency denies access to either. Staff role checks use stored assignments. No student link, JWT claim or request field confers privileges.

Both tables enable RLS without client policies and revoke public and browser grants. FastAPI must use a trusted server-side database principal with explicit read access and owner/BYPASSRLS behavior that has been reviewed. Do not disable RLS to make application queries work. The actual configured role and effective access remain a live database verification requirement. Backend Setup contains read-only diagnostic SQL; never print the connection URL or credentials.

The repository rejects a malformed verified subject before issuing SQL. The users service maps that `ValueError` to a controlled 401 response at the boundary; the repository remains independent of HTTP exceptions.

Alembic schema filtering is an ownership boundary, not an access control mechanism. Only registered application tables in `public` are compared; Supabase-managed schemas and unregistered public objects are excluded. External Auth FKs remain explicit. Database permissions and RLS must still be verified independently.

The local Supabase integration instance uses dedicated ports and is independent of the configured development database. Do not copy local keys into shared logs or commit local environment/signing files. Integration tests require an explicit test-only connection setting, validate loopback and the dedicated database port, pin the PostgreSQL cluster system identifier, and never fall back to `DAILY_CHALLENGE_DATABASE_URL`. Migration lifecycle tests require a separate destructive opt-in. Docker's unauthenticated TCP endpoint must remain disabled.

The integration URL guard is defense in depth, not authentication. Obtain the expected PostgreSQL system identifier from the verified `supabase_db_DailyChallenge` Docker container only after checking project labels, working directory and persistent volume. Physical connections recheck that identity. PostgreSQL privilege checks must distinguish table and column ACLs, schema privileges, effective role membership, and trigger-function defaults; trigger functions are not assumed to need a PUBLIC EXECUTE revocation when PostgreSQL cannot invoke them as ordinary functions. Permission-denial tests accept SQLSTATE `42501` only.

## Supabase access-token verification

Protected FastAPI routes use the reusable `get_current_user` dependency from `app.modules.auth.dependencies`. It delegates framework-independent JWT and JWKS verification to `app.core.security`, accepts only Bearer access tokens signed with ES256, and verifies the signature against the project's HTTPS JWKS endpoint. The issuer and JWKS endpoint are derived from `DAILY_CHALLENGE_SUPABASE_URL`; the expected audience is configured with `DAILY_CHALLENGE_SUPABASE_JWT_AUDIENCE` (default: `authenticated`). Tokens must include valid `exp`, `iss`, `aud`, and `sub` claims.

The dependency exposes only a user identity derived from the verified `sub`. It does not accept client-supplied identity, infer application roles, or interpret Supabase's PostgreSQL `role` claim as an application authorization role. The users module resolves an active application profile and reads Admin/Teacher assignments from `user_profile_roles`; reusable role dependencies reject callers without a stored matching grant. Missing, suspended, or deactivated profiles receive 403. Malformed verified UUID subjects receive 401. Database failures return a sanitized 503. The profile PATCH schema allows only a normalized display name and rejects identity, status, and role fields. Token values, claims, and internal verification errors are not logged or returned to callers.

## Class and student management

The class and shared student roster endpoints require an active application profile and stored Admin or Teacher role. Teachers can retrieve classes and manage student records; only Admin can create, edit, or deactivate classes and link or unlink a student's login profile. Student requests cannot set roles, account state, or other unrecognized fields. Responses use explicit allowlisted schemas and never include Auth credentials or unrelated profile attributes. Class deactivation is rejected while active students reference the class, and new, reassigned, or reactivated students require an active class. Lifecycle checks lock the affected class rows through the write transaction so concurrent roster and class-status changes cannot bypass these rules. RLS remains enabled with browser-role access revoked; these operations use the trusted request-scoped API session.

## Learning groups and memberships

Group routes require an active application profile and stored Admin or Teacher role. Admins may manage all groups; Teachers may manage only groups whose `owner_user_profile_id` matches their verified profile ID. Ownership is set by the API and cannot be transferred or overridden through request fields. Unauthorized group details and member lists return `404` to avoid exposing another teacher's resources. Group and membership responses use explicit allowlists and omit unrelated profile data.

Only active students can join active groups. Active class-specific groups require an active class, and members must belong to that class; a null class context denotes a mixed-grade group. Membership removal is a soft deactivation that preserves history, and rejoining creates a new row. Group deactivation, class deactivation, student deactivation, and student reassignment are rejected when they would invalidate active memberships. Group, student, and class rows are locked through the relevant service transactions so concurrent lifecycle requests cannot bypass eligibility or ownership checks. RLS remains enabled with browser-role privileges revoked; only the trusted API database session accesses these tables.

## Subject and topic catalogs

Revision `0005_subjects_and_topics` enables RLS and revokes `PUBLIC`, `anon`, and `authenticated` table privileges on subjects, topics, and topic-grade associations. Catalog APIs require an active application profile and stored Admin/Teacher assignment. Both roles may read subjects and topics and manage topic-class associations; only Admin may create, edit, or deactivate subjects. Teacher and Admin topic writes derive identity from the verified profile dependency and cannot accept client role, identity, or audit fields. The API validates active subject/class eligibility inside row-locked transactions; new links require active classes, while links remain recorded if their class later becomes inactive. Browser clients have no direct table access. DC-39 must enforce active topic and applicable active class eligibility for new question content.

PyJWT's JWKS client caches keys for five minutes and refreshes the key set when a token references a newly rotated `kid`. JWKS requests use a five-second timeout. See [Backend Setup](13-Backend-Setup.md) for local configuration and isolated testing guidance.

## Challenge domain and participant snapshots

`challenges` (DC-53) and `challenge_participants` (DC-55) are API-owned with RLS enabled, no browser policies, and direct `PUBLIC`, `anon`, and `authenticated` privileges revoked. `message_outbox` remains deferred. Challenge mutations require a verified Supabase identity, active application profile, and stored Admin/Teacher assignment; Admin can manage all groups and Teacher only owned groups. Creator identity is derived from the verified profile. Student membership does not grant write access.

Publication must atomically validate the active group and currently published compatible question, revalidate question status, snapshot only eligible minimal student fields, change challenge lifecycle state, and enqueue a provider-neutral message event. For mixed-grade groups, only active students matching the question's class are eligible; grade-specific group class must match the question class. DC-55 locks eligible students by UUID before group/catalog/question/challenge locks and rechecks the roster before staging rows. Deferred database constraints require at least one snapshot row for publication and reject rows committed while the parent remains draft. Snapshot rows are immutable and retained by restrictive FKs. The snapshot controls future response eligibility but does not guarantee provider-level poll visibility restrictions. DC-54 publication remains fail-closed until the outbox transaction component is available. Authorized staff may close early; the first close records actual `closed_at`, preserves the configured deadline/snapshot, and repeated close is idempotent. Outbox payloads must omit credentials, provider IDs, answer correctness, and other unnecessary student data; outbox delivery status is separate from challenge state. Student response projections must omit `question_options.is_correct` and must not expose raw outbox content.

The POC application timezone default is `Asia/Kolkata`; every challenge stores an explicit IANA timezone. Publication and closure are timezone-aware instants. The database must not apply a timezone default or hard-coded IST offset. Only currently published questions may be selected; archival after challenge publication does not invalidate historical references.

## Integration database safety

Ordinary PostgreSQL integration tests are opt-in through the PowerShell runner and require the dedicated .env.integration target, exact loopback address/port, role/database, and independently pinned PostgreSQL system identifier. The runner scopes integration variables to test execution and sets destructive opt-in to 0; pytest also requires --run-integration. Migration lifecycle tests are unconditionally skipped and deferred until preflight, recovery, and lock-loss safeguards are complete. No integration path falls back to DAILY_CHALLENGE_DATABASE_URL. Test fixtures use rollback-only transactions; tests that commit create a unique synthetic Auth identity and remove only that identity in finally cleanup.

## Daily challenge persistence

DC-53 implements the API-owned `challenges` table with RLS enabled, no browser policies, and direct `PUBLIC`, `anon`, and `authenticated` privileges revoked. Group, question, and creator profile references are restrictive. Database checks and `trg_challenges_lifecycle_guard` enforce lifecycle timestamps, valid transitions, immutable creator identity, published content/deadline immutability, and terminal closed/cancelled states. Drafts can be cancelled; published challenges can be closed early. The challenge keeps its historical question reference if that question is later archived.

Every challenge stores an explicit timezone identifier; Asia/Kolkata is the POC application default. DC-54 adds authenticated Admin/Teacher management with teacher ownership enforced in database queries and resource checks. The API validates active groups, published questions, active catalog references, class compatibility, timezone and close-time values, and derives creator identity from the verified profile. Explicit response schemas omit question content and answer-key fields. Publication preflight checks eligible active students, then fails closed without a state change until participant snapshots and transactional outbox insertion can be performed atomically. New closure also fails closed until the outbox is available; repeated closure is idempotent. No browser policies or student-facing challenge API are introduced.
