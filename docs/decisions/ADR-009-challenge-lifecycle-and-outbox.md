# ADR-009: Challenge Lifecycle, Eligibility Snapshot, and Transactional Outbox

- Status: Proposed for DC-52 review; no schema or runtime behavior is implemented.
- Date: 2026-12-20
- Depends on: [ADR-002](ADR-002-messaging-abstraction.md), [ADR-005](ADR-005-core-domain-data-model.md), DC-50 question persistence.

## Context

The product requires one manually published question per group per day, a publication-time eligible-student count, answer polling, threshold/final explanation events, and provider-independent reliable message preparation. Existing groups may be grade-specific or mixed-grade. Each approved question has exactly one `academic_class_id`; the data model therefore needs explicit compatibility and historical eligibility rules. External delivery must not share state with the challenge lifecycle, and correct answers must remain private.

## Proposed decision

Design (but do not yet implement) three API-owned PostgreSQL tables: `challenges`, `challenge_participants`, and `message_outbox`. Details, named constraints, indexes, and the full ERD are in [Database Design](../04-Database-Design.md) and [Database ERD](../05-Database-ERD.md).

### Challenge identity and lifecycle

- One challenge references one group, one published immutable question, one verified creator, one local `challenge_date`, and an explicit IANA `time_zone`.
- A unique `(learning_group_id, challenge_date)` constraint enforces one challenge per declared group/date.
- Lifecycle is `draft → published → closed`, with `draft → cancelled`; closed and cancelled are terminal. There is no scheduled lifecycle state.
- `published_at` is the actual manual publication instant. `closes_at` is a required UTC instant after publication. `closed_at` is set during close and cannot precede publication.
- Local date is not recomputed from UTC. Services validate IANA zones and reject ambiguous/nonexistent local times unless input includes a UTC offset.
- Published challenge content and references are immutable except the close transition. The question FK is restrictive and points to published content that DC-50 keeps immutable after archival.

### Eligible participant snapshot

- Publication inserts one immutable participant row per eligible student in the same transaction that publishes the challenge.
- Composite PK `(challenge_id, student_id)` gives the eligibility boundary for future response FKs.
- Snapshot only the minimum historical data needed: student ID, display-name snapshot, numeric grade snapshot, and snapshot time. Eligibility/count uses snapshot rows, not later live membership state.
- Student and challenge FKs are restrictive; snapshots are not cascaded away. Future response/scoring records must use the snapshot key and preserve answer-key isolation.

### Outbox and transaction boundary

- Challenge publication/close and outbox insertion commit atomically with challenge state and participant snapshots. Threshold event creation belongs to the later response transaction.
- Outbox has its own `pending/processing/sent/failed` state, retry time and attempt count. It never changes challenge state.
- Deterministic unique idempotency keys and a unique `(challenge_id, event_type)` constraint deduplicate one-shot publish, threshold and close events.
- A future worker claims due rows transactionally (`FOR UPDATE SKIP LOCKED`), commits before external I/O, and records delivery separately. Delivery is at-least-once; exactly-once network delivery is not promised.
- Payloads and identifiers are provider-neutral. Telegram IDs, credentials, and answer correctness do not belong in the outbox.

### Authorization and compatibility

- Require verified Supabase identity, active application profile, and database-stored Admin/Teacher role. Admins may manage all groups; Teachers may manage only groups they own. Creator identity is server-derived.
- At publication, require active group, currently published question, active applicable subject/topic/class, and compatible group/question grade.
- RLS is enabled with direct `PUBLIC`, `anon`, and `authenticated` privileges revoked and no browser policies. Trusted API services enforce role and ownership checks.
- No student route exposes `is_correct`; students cannot create or mutate challenges, snapshots, or outbox records.

## Mixed-grade group decision required

`learning_groups.academic_class_id IS NULL` represents mixed grades, while every question has one required academic class. Existing requirements do not state whether one question must serve all group members.

**Recommended for approval:** a mixed-group challenge is scoped to the selected question's grade. At publish, snapshot only active members whose current grade matches that question. Reject an empty snapshot and present the eligible grade/count to the teacher. This preserves the one-question and grade-compatibility rules without changing the question model.

Alternative: if every member must participate, the product must approve grade-neutral questions or a multi-question/per-grade challenge contract. Current tables cannot guarantee that one grade-specific question is appropriate for all mixed-grade members.

## Other open product choices

- Confirm the product timezone/default. The proposed table requires an explicit zone per challenge and avoids hard-coding a default in persistence.
- Confirm whether teachers may manually close a challenge before `closes_at`. The proposal permits manual close any time after publication; automatic scheduling remains excluded by functional requirements.
- Confirm whether archived questions may still be used for new publication. The proposal requires question status `published` at challenge publication; archival after publication does not invalidate the challenge's immutable reference.

## Consequences

- Challenge publication is one atomic DB operation, while message delivery occurs after commit.
- Snapshot counts and grade/display history remain stable after roster changes.
- The proposed mixed-grade policy may exclude some active group members; this must be visible and approved before implementing DC-53.
- The design requires no edits to existing question or group migrations. Future FK/check/trigger details belong in reviewed migrations only after approval.
- This ADR creates no tables, APIs, services, worker, scheduler, Telegram integration, scoring, or frontend behavior.
