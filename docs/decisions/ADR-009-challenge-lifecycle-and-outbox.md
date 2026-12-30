# ADR-009: Challenge Lifecycle, Eligibility Snapshot, and Transactional Outbox

- Status: Accepted; challenge, participant snapshot, and outbox persistence plus atomic publication/closure transactions implemented by DC-57.
- Date: 2026-12-21
- Depends on: [ADR-002](ADR-002-messaging-abstraction.md), [ADR-005](ADR-005-core-domain-data-model.md), DC-50 question persistence.

## Context

The product requires one manually published question per group per local day, a publication-time eligible-student count, answer polling, threshold/final explanation events, and provider-independent message preparation. Existing groups can be grade-specific or mixed-grade. Every approved question has one required `academic_class_id`. External message delivery must not share state with challenge lifecycle, and answer correctness must remain private.

## Decision

Approve the DC-52 design of three API-owned PostgreSQL tables: `challenges`, `challenge_participants`, and `message_outbox`. Their columns, named constraints/indexes, lifecycle validation, and ERD are documented in [Database Design](../04-Database-Design.md) and [Database ERD](../05-Database-ERD.md). DC-53 implements the `challenges` SQLAlchemy model and migration `0007_challenges`. DC-55 implements the `challenge_participants` model and migration `0008_challenge_participants`, together with an internal transaction-owned snapshot staging helper and locked roster revalidation. DC-57 implements `message_outbox` in revision `0009_message_outbox`, atomically stages snapshot/publication/event and closure/event changes, and adds a manual dispatcher whose provider I/O occurs after commit.

### Challenge identity, dates, and lifecycle

- One challenge references one group, one published immutable question, one verified creator, one local `challenge_date`, and an explicit IANA `time_zone`.
- `uq_challenges_group_date` enforces one challenge per group per local calendar date, irrespective of grade.
- `Asia/Kolkata` is the application default timezone for the POC. The application writes an explicit IANA timezone on each challenge. The database has no timezone default; offsets are not hard-coded.
- `challenge_date` is interpreted in that stored timezone and is not recomputed from UTC. `published_at` and `closed_at` are timezone-aware instants. `published_at` is the actual manual publish instant. `closes_at` is the configured deadline and must be after publication. `closed_at` records the actual close instant and cannot precede publication.
- Lifecycle is `draft → published → closed`, with `draft → cancelled`. Closed and cancelled are terminal. There is no scheduled challenge lifecycle state; DC-86 stores publication schedules in a separate schedule table and consumes the schedule in the existing draft-to-published transaction.
- Authorized staff may close a published challenge before `closes_at`. DC-54 implements repeat-close idempotency at the service boundary: a repeated request returns the existing closed challenge without issuing an update, preserving status, `closed_at`, deadline, and participant snapshot and avoiding a second close event. The database trigger rejects updates to terminal rows.
- The challenge date is the local calendar day in `time_zone`. `closes_at` must fall on that same local day, and manual publication is allowed only on that local day. A timezone-only draft update preserves the existing absolute `closes_at` instant and is accepted only if that instant still falls on `challenge_date` in the new timezone.
- Lock rows in the shared order: eligible student rows by UUID, group rows by UUID, subject rows by UUID, topic rows, academic-class rows by UUID, question rows, challenge rows, then membership rows where needed. Operations that do not touch an earlier resource use the corresponding subsequence. Challenge mutations acquire challenge locks last; group membership changes retain the student-before-group order.
- Published challenge content and references are immutable except for the close transition and database-maintained `updated_at`.

### Question and group compatibility

- Only a question whose current status is `published` may be selected for a new challenge. Revalidate that status transactionally at challenge publication.
- A grade-specific group's `academic_class_id` must equal the question's `academic_class_id`.
- A mixed-grade group has `academic_class_id IS NULL`. Its challenge still contains one grade-specific question, and only active students whose current academic class matches that question are eligible.
- Before publication, show the eligible grade and current eligible student count. Recalculate the set under the publication transaction and reject publication if no eligible students remain.
- Eligibility snapshots control who may submit a future response. They do not guarantee that a future group messaging provider can restrict poll visibility to those students.
- If a question is archived after challenge publication, the restrictive FK and immutable question history preserve the challenge's reference. Archival does not invalidate the historical challenge.

### Participant snapshot

- DC-55's service stages one immutable participant row per eligible student in the caller's transaction after comparing the candidate IDs to the complete eligible roster under the established locks. Database constraints enforce only that publication has at least one participant, participant inserts are attached to a published challenge at commit, and participant rows cannot be updated or deleted; the database does not verify roster completeness. The helper takes the challenge row lock last. Its INSERT trigger locks that same parent row again within the transaction, which is compatible with the global order. DC-57 combines snapshot staging, lifecycle update, and outbox insertion in a single publication transaction.
- Composite PK `(challenge_id, student_id)` is the eligibility boundary for future response FKs.
- Store only student ID, display-name snapshot, numeric grade snapshot, and snapshot time. Count snapshot rows rather than persisting a redundant eligible count.
- Product decision for future response processing: participation uses distinct snapshot students with a valid current response, not raw vote events; the configurable group-explanation threshold defaults to 60%, and the required count rounds upward with `ceil(snapshot_count * configured_threshold)`. Threshold configuration and evaluation remain unimplemented; the final explanation at poll closure remains required regardless of threshold.
- Restrictive FKs retain snapshots. Roster membership, display-name, or class changes do not rewrite past eligibility.

### Timezone and DST behavior

- Application default is `Asia/Kolkata`; every challenge persists an explicit IANA timezone value.
- Store publication and actual closure as timezone-aware database instants. Do not set a database timezone default or hard-code an IST offset.
- Services validate IANA identifiers and convert local user input to an instant. Reject nonexistent/ambiguous DST local times unless input supplies an explicit UTC offset.
- Keep the selected local `challenge_date` stable even if application defaults change later.

### Transactional outbox and idempotency

- Challenge publication, complete participant snapshot insertion, and the unique `challenge_published` outbox event commit atomically. Challenge closure and its unique `challenge_closed` event commit atomically. Threshold event creation belongs to the later response transaction.
- Outbox state is independent: `pending`, `processing`, `sent`, or `failed`. Delivery failure never reopens, cancels, or otherwise changes challenge state.
- Deterministic unique idempotency keys and unique `(challenge_id, event_type)` rows deduplicate one-shot publish, threshold, and close events. Manual close is itself idempotent.
- The manually invoked dispatcher claims due rows in a short transaction using `FOR UPDATE SKIP LOCKED`, commits before provider I/O, and records success/retry in a separate transaction. Temporary and rate-limited errors return to pending; permanent, configuration, and unknown outcomes become failed. Delivery is at-least-once where safely retryable; external exactly-once delivery is not promised.
- A successful `challenge_published` delivery stores its opaque poll reference in nullable `message_outbox.provider_reference`. A close event is claimable only after the publication event is sent with a reference. This column is the minimal durable delivery metadata needed to implement the approved close operation; no provider-specific chat/message IDs are stored.
- Processing rows left after interruption are not reclaimed automatically because the provider may have accepted delivery before the process stopped. Operators must reconcile delivery before changing those rows. Unknown delivery outcomes are not automatically retried.
- Provider references must be nonblank when present, and sent publication events require a nonblank reference. Invalid persisted payloads fail before provider I/O. Unexpected provider exceptions or database failure after a provider success leave the event in processing for operator reconciliation; these states are never automatically requeued.
- Payloads are provider-neutral and contain no Telegram IDs, credentials, answer correctness, or unnecessary student data. Adapters resolve logical recipients and provider identifiers.

### Authorization and security

- Require verified Supabase identity, active application profile, and database-stored Admin/Teacher role. Admins may manage all groups; Teachers may manage only groups they own. Derive creator ID from the verified profile.
- Enable RLS on all challenge-domain tables, with no browser policies and direct `PUBLIC`, `anon`, and `authenticated` privileges revoked. Trusted API services enforce role/resource authorization.
- Students cannot mutate challenges, snapshots, or outbox rows. Student response projections must omit `question_options.is_correct`; no raw outbox payload is exposed to students.

## Consequences

- Challenge publication and first-time closure now use the approved atomic database transactions. The API response confirms the lifecycle transaction, not provider delivery. External message delivery occurs after commit and is tracked independently.
- The eligible snapshot remains authoritative for response eligibility, while provider poll visibility may be broader for group delivery.
- Challenge persistence is implemented by DC-53, participant snapshot persistence by DC-55, and outbox persistence/atomic publication handoff by DC-57. This ADR does not implement schedulers, Telegram integration, scoring, or frontend behavior. Threshold event generation remains future response work.
- Response, scoring-ledger, provider identity mapping, Telegram updates, and delivery-child designs remain future work.

## DC-77 supersession note (proposed)

The response-lifecycle and explanation policies in this ADR are superseded for future lifecycle-policy challenges by the newer approved product decisions in **Accepted ADR-013**. Participation is based on distinct immutable finalized `answered` outcomes, not mutable current response state. Threshold attainment after the evaluation delay while still open creates a non-revealing encouragement intent; complete group explanation is required after confirmed original-poll closure regardless of threshold. The former same-local-day `closes_at` constraint is proposed to be replaced for new challenges by an independently configured duration from actual publication, which may cross midnight. Existing published/closed challenges retain legacy behavior. ADR-009 remains accepted for challenge identity, eligibility snapshots, authorization, lock order, and provider-neutral outbox foundations. This note authorizes no implementation or migration.

The existing outbox has one `(challenge_id, event_type)` unique constraint and a three-value event-type check. ADR-013 proposes preserving the global idempotency key and legacy event rows, replacing that constraint with partial group uniqueness plus per-student uniqueness for private explanation intents, and widening the event check. DC-83 also needs to retain validated stale response evidence before the existing inbox payload is cleared. These are future additive migration responsibilities; DC-77 adds no schema.

Under accepted ADR-013, encouragement waits for the frozen evaluation delay, early completion (default 100%) closes the poll, and private intents include delayed incorrect explanation and settled correct congratulations. Reuse the existing closure/outbox; no retroactive changes.
