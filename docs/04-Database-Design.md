# Database Design

## DC-86 implemented challenge publication schedules

[Accepted ADR-014](decisions/ADR-014-scheduling-and-automation.md) is partially implemented by DC-86. `challenge_publication_schedules` has one row per challenge, separate from `challenges.status` and outbox delivery. Revision `0026_publication_schedules` stores UTC due time, local wall time and IANA timezone, grace, schedule and approved versions, a JSONB resource snapshot, human approval and optional automation-authorization provenance, terminal state, bounded-pass fairness timestamp and audit timestamps. Revision `0028_versioned_automation_grants` binds each automation grant to the approved schedule version; `0029_grant_version_bound` constrains that retained version to the schedule history. Scheduled publication rechecks the active grant, approver and grantor status/roles under locks. `challenge_schedule_authorization_events` append-only records schedule approvals, grants and revocations. Both tables enable RLS and revoke browser-role grants. Checks constrain states, grace, versions, snapshot shape and grant provenance. `uq_challenges_group_date` remains authoritative. Each due pass examines at most 100 candidates and publishes at most 10; held candidates update fairness progress but do not consume the successful-publication limit.

Scheduled publication rechecks schedule version/status, approval snapshot, due time, challenge local date, active approver role/ownership, question/catalog eligibility, current complete roster and exact active Admin-confirmed Telegram mapping. Mapping permission preflight runs outside the domain transaction; the captured mapping row is locked and compared after the group lock. Challenge publication, participant snapshot, publication outbox event and schedule consumption commit together through the existing publication service. Manual publication remains available and consumes a current schedule approval when possible; stale or cancelled schedule grants are not preserved. The internal bounded pass scans at most 100 due schedules and publishes at most 10 per invocation.

## DC-87 automation stage cursors

Revision `0030_automation_stage_cursors` adds `automation_stage_cursors`, keyed by internal stage name, with a nullable last candidate UUID string and update timestamp. The disabled-by-default one-shot runner advances durable keyset cursors before processing bounded pages of inbox rows, publication associations, participant rows and closure candidates. Cursor progress is independent of lifecycle mutations, so blocked or retained candidates do not permanently pin the page. RLS is enabled and direct browser-role grants are revoked; the separately provisioned runner principal is responsible for access.

## DC-84 implemented private-message intents

Revision `0025_private_message_outbox` adds nullable `student_id` and `finalization_id` references to `message_outbox`, admits `private_incorrect_explanation` and `private_correct_congratulations`, and replaces challenge-wide uniqueness with partial group `(challenge_id,event_type)` and private `(challenge_id,student_id,event_type)` unique indexes. Private rows retain the original poll association and logical student plus allowlisted text/history/identity references; composite participant and finalization foreign keys prevent cross-challenge or cross-student binding. Incorrect events require immutable answered finalization; congratulations require a successful correct point ledger and may reference legacy history without a participation-v1 finalization. Identity routing is revalidated against response history and the active identity at claim.

## DC-80 implemented closure reconciliation and final explanation handoff

Revision `0023_group_explanation_handoff` adds the original challenge identity to provider poll associations, admits minimized `poll_state` inbox events, and stores append-only `provider_poll_closure_evidence`. Evidence references either the exact processing `challenge_closed` intent and successful `stopPoll` result, or a deduplicated authenticated poll update matched to the original association, provider account, and poll ID. A database close or elapsed cutoff alone creates no provider evidence. `message_outbox` permits one `final_group_explanation` event per challenge, pins it to the original association, and constrains its minimized payload. A database trigger rejects staging unless closure, original publication, provider evidence, complete finalization rows, and the published/archived question explanation all agree. The handoff remains pending for DC-81 delivery.

Revision `0024_poll_assoc_guard` extends the inbound poll-association guard to permit validated `poll_state` updates to bind to the same sent publication and original poll identity as `poll_answer` updates. This lets authenticated provider closure confirmation reach the DC-80 evidence processor without weakening association immutability or account/routing checks.

The manual inbound processing path closes due or early-complete participation-v1 challenges, creates the original-poll close intent, suppresses pending encouragement, and reevaluates the final explanation gate whenever finalization or provider closure arrives. These operations are transactional and idempotent; no scheduler or provider call is introduced.

## DC-79 implemented finalized participation encouragement

Revision `0022_participation_encouragement` adds `participation_threshold_reached` to the outbox event constraint. The existing global idempotency key and one-event-per-challenge/event uniqueness remain sufficient for this group-level event. The DC-83 manual finalizer counts distinct `answered` finalizations joined to the immutable `challenge_participants` snapshot; correctness and raw provider votes are not inputs. It uses the publication-frozen required count and early-completion count. At or after the frozen evaluation delay, if the challenge remains open, participation meets the required count, and early completion has not been reached, the same transaction stages one deterministic provider-neutral event. Its payload contains only challenge/group identifiers and generic encouragement text. The generic dispatcher does not claim this event; DC-81 owns delivery. Database closure changes an unsent pending event to failed with a suppression reason while preserving its attempt count and row as audit evidence. No scheduler or provider call is added.

## DC-83 implemented response finalization

Revision `0021_response_finalization` adds minimized acceptance disposition to response history and one immutable terminal finalization per ready `participation-v1` participant. Stale validated receipts are appended before inbox payload cleanup without changing current response state. Finalization applies DC-73 evidence relevance: original-poll and unidentifiable candidate receipts can block, known different polls do not, and sticky account sequence ambiguity and earlier matching identity proof remain safeguards. Cleared payloads are reconciled through their retained association and immutable response history; an accepted/stale inbox tombstone without matching history blocks finalization. Settlement revalidates every immutable history row and its inbox/identity/association evidence, then independently recomputes the first-answer anchor, effective deadline, unique max sequence, and outcome before scoring. It never updates finalization rows. Legacy published challenges are not backfilled and keep existing scoring semantics. The remaining accepted lifecycle schema is described in [ADR-013](decisions/ADR-013-participation-answer-finalization-and-explanations.md).

Database sections below that describe participation from mutable current responses document the existing legacy policy. ADR-013 supersedes those assumptions for `participation-v1`. DC-78 implements settings and cross-midnight deadlines; DC-83 implements finalization and settlement from frozen evidence; DC-79 implements finalized participation and encouragement staging; DC-80 implements closure evidence and final explanation staging. Provider delivery remains later work.

### DC-78 implemented settings and snapshot

Revision `0020_challenge_settings` adds `lifecycle_policy_version`, six nullable small-integer policy values, and three nullable publication count values to `challenges`. New API drafts use `participation-v1` defaults: poll duration 240 minutes (1 to 600), answer revision 5 minutes (1 to 60), participation threshold 60 percent (1 to 100), participation evaluation delay 60 minutes (1 to 600), private explanation delay 60 minutes (1 to 600), and early completion threshold 100 percent (1 to 100). Existing rows remain `legacy-current-v1` with null settings and unchanged deadline behavior.

Publication freezes the settings and eligible participant count, computes both required counts using integer ceiling `(participant_count * percent + 99) // 100`, and sets `closes_at` to second-precision `published_at + poll_duration_minutes`. The local challenge date still gates publication, but the deadline may cross midnight. Check constraints and a deferred publication trigger validate the snapshot; the lifecycle trigger prevents edits to settings and counts after publication. DC-83 records fully validated stale sequences in response history without changing the current response. Settlement for `participation-v1` requires a terminal finalization for every publication-snapshot participant and uses those immutable rows; legacy settlement remains unchanged.

### Proposed additive migration design

Revision `0020_challenge_settings` implements the six policy columns, `participation-v1`, immutable publication count snapshots, and `closes_at = published_at + poll_duration_minutes`. Revision `0021_response_finalization` implements the response-history and terminal-finalization portions below. Existing rows remain `legacy-current-v1` with null settings. Other messaging and provider-closure additions remain future work.

The remaining accepted design below is unimplemented. Future reviewed Alembic revisions should preserve existing rows and constraints while adding the following:

- DC-78 implements `challenges.lifecycle_policy_version` and the six named nullable columns in revision `0020_challenge_settings`; existing rows retain legacy policy with null settings. Defaults, bounds, exact upward-rounded publication counts, deadline derivation, and immutability are specified in the DC-78 section above. DC-83 implements response finalization below; notification and provider-closure evidence remain future work.
- `challenge_response_history.acceptance_disposition text NOT NULL DEFAULT 'applied_current'` accepts `applied_current` or `stale_sequence`. Keep unique `inbound_update_id`. Drop `uq_challenge_response_history_sequence` and replace it with a partial unique index on `(challenge_id, student_id, sequence_epoch, provider_sequence) WHERE acceptance_disposition='applied_current'`. Add unique `(id, challenge_id, student_id)` for exact finalization references. DC-83 writes a minimal history row for a fully validated stale response in the same transaction that marks its inbox record processed and clears the payload. It does not update current response state. This is the minimal evidence-preserving compatibility change; no student IDs or selected options are added back to terminal inbox payloads.
- `challenge_response_finalizations` has `id` PK; unique `(challenge_id, student_id)` and `(id, challenge_id, student_id)`; restrictive participant FK; nullable `first_valid_received_at`, `revision_deadline_at`, and `final_response_history_id`; nonnull terminal `outcome`, `finalized_at`, and lifecycle-policy version. Checks permit only `answered`, `withdrawn`, `unanswered`; answered/withdrawn require a first answer timestamp, deadline, and same-participant final history, while unanswered requires null history and null first-answer/deadline fields. A trigger verifies `answered` points to answer history and `withdrawn` to a retraction, and prevents update/delete. Service validation proves the history is the sequence maximum within strict deadlines after complete relevant evidence.
- Add unique candidate keys `(id, challenge_id)` to `provider_poll_associations` and `(id, challenge_id, student_id)` to `challenge_response_history`, alongside the finalization key above. These support restrictive composite foreign keys that prove a referenced association/history/finalization belongs to the same challenge and participant; a plain UUID FK is insufficient for this invariant.
- `message_outbox` adds nullable `student_id`, `finalization_id`, and `provider_poll_association_id`, restrictive same-challenge composite FKs, and a recipient-shape check. Expand `ck_message_outbox_event_type` with `participation_threshold_reached`, `private_incorrect_explanation`, `private_correct_congratulations`, and `final_group_explanation`, retaining all legacy values. Keep global `uq_message_outbox_idempotency_key`. Drop `uq_message_outbox_challenge_event`; add partial unique group index `(challenge_id, event_type) WHERE student_id IS NULL` and partial unique private index `(challenge_id, student_id, event_type) WHERE student_id IS NOT NULL`. Group intents require no student/finalization; both private kinds require both. New group explanation intents reference the original poll association. Private intents reference the exact applicable frozen finalization (incorrect after delay/100%, correct only after settlement), whose final history identifies the original verified identity. Keep existing rows valid during expansion: migrate/backfill event shape and association references as needed, add and validate checks/FKs after data is compatible, then create partial indexes and remove the old unique constraint in one reviewed additive Alembic sequence. Do not reinterpret or delete historical outbox evidence.
- `provider_poll_closure_evidence` is an immutable API-owned table keyed by UUID, with restrictive FK to `provider_poll_associations`, evidence source (`stop_poll_result` or `poll_state_update`), exactly one source reference (`challenge_closed` outbox row or inbound update), and server `observed_at`. Partial unique indexes on nonnull source references deduplicate evidence. It records only provider confirmation, never a claimed exact close instant absent from provider data. Add an `inbound event_kind` for normalized poll-state confirmation to the existing authenticated inbox; student-response projections do not expose it.
- Add immutable `lifecycle_policy_version_snapshot` to `challenge_score_settlements`, preserving legacy snapshot values on existing settlements. Add nullable `point_transactions.finalization_id` and restrictive composite FK to `(id, challenge_id, student_id)` in finalizations. The new-policy settlement transaction requires it nonnull for every participant; legacy rows remain null. Existing `final_response_id`, `final_response_history_id`, outcome, and points columns continue to hold exact ledger evidence. All added API-owned tables enable RLS, have no browser policies, revoke browser-role grants, and use restrictive historical FKs.

For `participation-v1`, the service computes first-valid receipt as the minimum `received_at` across validated answer history and final outcome as the maximum confirmed sequence tuple within both strict deadlines; stale-sequence evidence participates in that calculation. Finalization and settlement apply DC-73 relevance to original-poll, ambiguous, identity-proof, and sequence evidence. Settlement cross-checks the complete immutable history against processed inbox tombstones, verified identity validity at receipt, and the original published association, then recomputes anchor, deadline, terminal sequence, and outcome. It requires one immutable finalization per snapshot participant and copies final response/history references from it. It does not read mutable current response to decide the result or rewrite finalization records. `legacy-current-v1` retains current settlement rules and produces no retroactive explanation intents.

## Scope and status

DC-78 adds lifecycle settings and frozen publication counts in revision `0020_challenge_settings`. DC-83 adds immutable final response evidence and frozen settlement in revision `0021_response_finalization`. Explanation lifecycle and provider-closure evidence remain proposed follow-up work.

This document distinguishes implemented core tables from proposed designs. DC-34 covered the original design only. DC-42 implements profiles and separate role assignments; DC-44 implements academic classes and students in revision `0003_students_and_classes`; DC-46 implements learning groups and memberships in revision `0004_groups_and_memberships`; DC-48 implements subjects, topics, and grade applicability in revision `0005_subjects_and_topics`; DC-50 implements questions and options in revision `0006_questions_and_options`; DC-53 implements `challenges` in revision `0007_challenges`; DC-55 implements `challenge_participants` in revision `0008_challenge_participants`; DC-57 implements `message_outbox` in revision `0009_message_outbox`, with reference integrity strengthened by revision `0010_outbox_refs`. Future database changes require reviewed Alembic migrations based on the shared SQLAlchemy 2.x `app.db.Base` and explicit `app.db.model_registry` convention. The original empty baseline remains unchanged.

The entity relationship diagram is in [Database ERD](05-Database-ERD.md). Table names below use `snake_case` and are intended for the `public` schema, except for the Supabase-managed `auth.users` reference.

DC-65 adds `messaging_inbound_updates` in revision `0012_messaging_inbound_updates`. DC-66 adds `student_external_identities` and `student_identity_link_requests` in revision `0013_student_identity_linking`, with lifecycle guards in `0014_identity_lifecycle`. DC-67 adds `provider_poll_associations` in revision `0015_provider_poll_associations`. DC-68 implements `challenge_responses` and append-only `challenge_response_history` in revision `0016_challenge_responses_history`. DC-83 extends history with `acceptance_disposition` and adds append-only `challenge_response_finalizations` in revision `0021_response_finalization`.

DC-71 records the accepted [ADR-012](decisions/ADR-012-scoring-and-rewards-architecture.md) design below. DC-72 implements the settlement and points-ledger tables in revision `0017_scoring_ledger`. DC-73 adds the immutable internal association reference on poll inbox rows in revision `0018_inbound_poll_association` and implements concurrency-safe earlier-identity-proof processing and settlement. DC-74 implements immutable badge definitions and awards in revision `0019_badges`, with settlement-integrated, group-locked eligibility evaluation. Both private-proof and poll-answer processors take the existing per-account coordination lock before inbox row locks. DC-75 adds read-only leaderboard and progress APIs without new tables; each API response and its ledger-completeness check derives from one PostgreSQL statement snapshot.

## Shared conventions

- **Primary keys:** Use PostgreSQL `uuid` primary keys generated by `gen_random_uuid()` on the database. SQLAlchemy 2.x models should use `Uuid(as_uuid=True)` and a server default, so both ORM and direct trusted inserts receive the same behavior. `UserProfile.id` is the exception in origin: it is supplied by Supabase Auth and is also the profile primary key. PostgreSQL documents `gen_random_uuid()` as UUIDv4 generation; see [UUID Functions](https://www.postgresql.org/docs/current/functions-uuid.html).
- **Foreign keys:** UUID identifiers are immutable; all application foreign keys use `ON UPDATE RESTRICT`. Delete behavior is specified per relationship below. PostgreSQL's default `NO ACTION` is not relied on implicitly.
- **Timestamps:** All timestamps are `timestamptz` (timezone-aware). `created_at` and `updated_at` are `NOT NULL DEFAULT now()`. A shared PostgreSQL `BEFORE UPDATE` trigger should set `updated_at = now()` so writes from any trusted client remain consistent. Creation timestamps are immutable. Membership `joined_at` and `deactivated_at` record lifecycle events in addition to audit timestamps.
- **Status fields:** Use `text` plus named `CHECK` constraints rather than PostgreSQL enum types. This keeps future status additions migration-managed without introducing enum lifecycle friction. Values are lowercase and documented per table.
- **Names:** Name and display-name inputs are trimmed by application validation and checked as nonblank in PostgreSQL. Case-insensitive catalog uniqueness uses a unique index on `lower(name)`; this avoids a new extension or dependency.
- **Deletion:** Deactivate or archive records that carry educational history. Hard-delete only transient/unpublished content where its children are owned data and no history references it. `RESTRICT` protects referenced history and forces explicit reassignment or archival.
- **Schema ownership:** These tables belong to the API. Student clients must not access tables directly. The API uses authenticated service logic and narrowly defined response schemas; any future Supabase RLS policy is defense in depth, not a replacement for API authorization.
- **Alembic ownership:** Application tables use SQLAlchemy's default-schema representation (`schema=None`) for the configured PostgreSQL `public` schema. Alembic autogeneration includes only registered application tables in the default/public schema; Supabase-managed schemas and unregistered public objects are excluded. External FKs such as `auth.users` remain explicit references and are not registered as application tables. See [ADR-007](decisions/ADR-007-alembic-schema-ownership.md).
- **Integration database isolation:** PostgreSQL integration tests use a dedicated local Supabase instance, a test-only URL and a pinned PostgreSQL system identifier. They never use the ordinary development URL as a fallback. Migration lifecycle tests require separate destructive opt-in; see [ADR-008](decisions/ADR-008-postgresql-integration-tests.md).

## Entity relationship summary (implemented and proposed DC-52 rows)

Rows involving `challenges`, `challenge_participants`, and `message_outbox` describe implemented tables.

| Relationship | Cardinality | Rule |
| --- | --- | --- |
| Supabase `auth.users` → `user_profiles` | 1 → 0..1 | A profile's `id` is the referenced Auth user ID. |
| `user_profiles` → `user_profile_roles` | 1 → 0..2 | One row per distinct application role. |
| `user_profiles` → `students` | 1 → 0..1 | Student account link is optional; a profile can link to at most one student. |
| `academic_classes` → `students` | 1 → many | Every student has one current grade-level catalog entry. |
| `user_profiles` → `learning_groups` | 1 → many | Each group has one owner/creator profile. |
| `academic_classes` → `learning_groups` | 1 → 0..many | A group may be unclassified or have one grade level. |
| `learning_groups` → `group_memberships` | 1 → many | Each membership belongs to one group. |
| `students` → `group_memberships` | 1 → many | Membership rows retain each student's group participation periods. |
| `subjects` → `topics` | 1 → many | Each topic belongs to one subject. |
| `topics` → `topic_academic_classes` | 1 → many | Each association links a topic to one applicable grade. |
| `academic_classes` → `topic_academic_classes` | 1 → many | Each association links a grade to one topic. |
| `topics` → `questions` | 1 → many | Each question belongs to one topic. |
| `user_profiles` → `questions` | 1 → 0..many | A human-authored question can record its author; system-seeded content may have no profile author. |
| `questions` → `question_options` | 1 → 0..many | Draft questions may have no options. In-review/published questions require at least two. |
| `learning_groups` → `challenges` | 1 → many | At most one challenge per group and declared local calendar date. |
| `questions` → `challenges` | 1 → many | A challenge references one immutable, published question; the FK preserves the reference after archival. |
| `user_profiles` → `challenges` | 1 → many | Creator/owner attribution is stored from the verified active profile. |
| `challenges` → `challenge_participants` | 1 → many | Publication snapshots each eligible student once; snapshots are retained. |
| `students` → `challenge_participants` | 1 → many | Student identity is retained by a restrictive FK and minimal display/grade snapshots. |
| **Implemented DC-57:** `challenges` → `message_outbox` | 1 → many | Lifecycle events enqueue provider-independent deliveries in the same transaction. |
| **Implemented DC-60:** `learning_groups` → `telegram_group_mappings` | 1 → 0..1 | An Admin-confirmed destination maps one internal group to one Telegram chat. |

## Table definitions

`PK` denotes a primary key, `FK` a foreign key, and `UQ` a unique constraint/index. Unless called out otherwise, columns have no additional default. All FKs use `ON UPDATE RESTRICT`.

### `user_profiles`

Application profile and authorization subject for one Supabase Auth account. It intentionally stores no password, email copy, token, or provider secret. `id` directly maps to `auth.users.id`, following Supabase's [user data management guidance](https://supabase.com/docs/guides/auth/managing-user-data).

| Column | PostgreSQL type | Nullable | Default | Constraint / reference |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | No | — | PK; FK → `auth.users(id)` `ON DELETE CASCADE` |
| `display_name` | `varchar(120)` | No | — | `btrim(display_name) <> ''` |
| `account_status` | `text` | No | `'active'` | Check: `active`, `suspended`, `deactivated` |
| `created_at` | `timestamptz` | No | `now()` | Creation audit timestamp |
| `updated_at` | `timestamptz` | No | `now()` | Set by shared update trigger |

The PK/FK allows at most one profile per Auth user without a duplicate `auth_user_id` column. Auth user deletion cascades to its profile and app-role assignments. Owned groups must first be transferred or retired because their owner FK is restrictive. Student links are cleared and human question authorship is subject to the question FK behavior below. For account deactivation, prefer setting `account_status='deactivated'` and disabling the Auth account over deleting it.

### `user_profile_roles` (DC-42)

Revision `0002_user_profiles` implements profiles and the [ADR-006](decisions/ADR-006-profile-role-assignments.md) assignment table. Both columns are required without defaults. The composite PK is `(profile_id, role)`. The UUID `profile_id` references `public.user_profiles(id)` with delete cascade and update restrict. A named check limits `role varchar(7)` to `admin` and `teacher`. The two tables' primary key indexes cover identity and assignment lookup. No secondary index is required. Both tables enable RLS and have no browser policies; `PUBLIC`, `anon`, and `authenticated` privileges are revoked. FastAPI requires a trusted server-side principal whose effective access is verified against the deployed ownership, grants, and RLS behavior.

### `students`

Revision `0003_students_and_classes` implements this table and seeds grade levels 3, 4, and 5 in `academic_classes`.

Minimally identified educational participant. Students can exist without a login. Do not add date of birth, personal email, phone number, address, gender, or student number without an explicit product/privacy requirement.

| Column | PostgreSQL type | Nullable | Default | Constraint / reference |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | No | `gen_random_uuid()` | PK |
| `user_profile_id` | `uuid` | Yes | — | UQ; FK → `user_profiles(id)` `ON DELETE SET NULL` |
| `display_name` | `varchar(120)` | No | — | `btrim(display_name) <> ''`; use a classroom-safe chosen name |
| `academic_class_id` | `uuid` | No | — | FK → `academic_classes(id)` `ON DELETE RESTRICT` |
| `status` | `text` | No | `'active'` | Check: `active`, `inactive` |
| `created_at` | `timestamptz` | No | `now()` | Creation audit timestamp |
| `updated_at` | `timestamptz` | No | `now()` | Set by shared update trigger |

The unique nullable `user_profile_id` allows a student without an individual account while preventing one profile from being linked to multiple student identities. Create the class roster index:

```sql
CREATE INDEX ix_students_academic_class_status
ON students (academic_class_id, status);
```

This supports roster filtering by academic class and active/inactive status. Deactivate rather than delete a student with membership or future response history.

DC-45 exposes the shared roster to Admin and Teacher roles. New students and class reassignments require an active class; only Admin may link or unlink a user profile. Class deactivation is refused while active students reference it.

### `academic_classes`

Revision `0003_students_and_classes` implements this canonical grade catalog. It seeds grades 3, 4, and 5; other grade levels from 1 through 12 can be added through a trusted server-side workflow.

Canonical grade-level catalog, not a school-year cohort or a classroom section. Display labels such as “Class 3” are derived from `grade_level`.

| Column | PostgreSQL type | Nullable | Default | Constraint / reference |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | No | `gen_random_uuid()` | PK |
| `grade_level` | `smallint` | No | — | UQ; check `grade_level BETWEEN 1 AND 12` |
| `description` | `text` | Yes | — | Optional catalog description |
| `status` | `text` | No | `'active'` | Check: `active`, `inactive` |
| `created_at` | `timestamptz` | No | `now()` | Creation audit timestamp |
| `updated_at` | `timestamptz` | No | `now()` | Set by shared update trigger |

The grade range supports the current Classes 3–5 focus and common later grades. Changing that range is a deliberate migration decision. No extra index is needed beyond the unique grade-level index.

### `learning_groups`

Teacher-managed challenge cohort. A group can be assigned a grade level, or left unclassified where the roster intentionally spans grades.

| Column | PostgreSQL type | Nullable | Default | Constraint / reference |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | No | `gen_random_uuid()` | PK |
| `name` | `varchar(120)` | No | — | Check `btrim(name) <> ''` |
| `owner_user_profile_id` | `uuid` | No | — | FK → `user_profiles(id)` `ON DELETE RESTRICT` |
| `academic_class_id` | `uuid` | Yes | — | FK → `academic_classes(id)` `ON DELETE RESTRICT` |
| `status` | `text` | No | `'active'` | Check: `active`, `inactive` |
| `created_at` | `timestamptz` | No | `now()` | Creation audit timestamp |
| `updated_at` | `timestamptz` | No | `now()` | Set by shared update trigger |

Index `(owner_user_profile_id, status)` for owner group lists; partial index on `academic_class_id WHERE academic_class_id IS NOT NULL` for grade filtering. Group names are not globally unique; separate teachers may use the same name. Owner role and resource authorization are checked by backend services, not by trusting client input or a JWT role claim. Ownership changes require an authorized service operation.

### `group_memberships`

One row represents one membership period for one student in one group. Rejoining after deactivation creates a new row so historical periods remain available. Never reactivate an old row.

| Column | PostgreSQL type | Nullable | Default | Constraint / reference |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | No | `gen_random_uuid()` | PK |
| `learning_group_id` | `uuid` | No | — | FK → `learning_groups(id)` `ON DELETE RESTRICT` |
| `student_id` | `uuid` | No | — | FK → `students(id)` `ON DELETE RESTRICT` |
| `status` | `text` | No | `'active'` | Check: `active`, `inactive` |
| `joined_at` | `timestamptz` | No | `now()` | Immutable start of this membership period |
| `deactivated_at` | `timestamptz` | Yes | — | End of period; set when deactivated |
| `created_at` | `timestamptz` | No | `now()` | Creation audit timestamp |
| `updated_at` | `timestamptz` | No | `now()` | Set by shared update trigger |

Check lifecycle consistency: active implies `deactivated_at IS NULL`; inactive implies it is not null; when present, `deactivated_at >= joined_at`. After activation, a row may transition only to inactive and is not reactivated; backend lifecycle logic enforces that transition. A partial unique index on `(learning_group_id, student_id) WHERE status='active'` prevents duplicate current memberships while allowing multiple inactive historical periods. The same index supports active group roster lookups; add `(student_id) WHERE status='active'` for a student's current groups. All membership mutations require server-side authorization for the group owner or an authorized administrator, plus eligibility validation; a foreign key alone does not authorize a membership change.

### `subjects`

Revision `0005_subjects_and_topics` implements subjects, topics, and their many-to-many grade applicability. DC-49 owns the HTTP catalog APIs.

Top-level academic subject catalog.

| Column | PostgreSQL type | Nullable | Default | Constraint / reference |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | No | `gen_random_uuid()` | PK |
| `name` | `varchar(100)` | No | — | Check nonblank; unique case-insensitively |
| `description` | `text` | Yes | — | Optional |
| `status` | `text` | No | `'active'` | Check: `active`, `inactive` |
| `created_at` | `timestamptz` | No | `now()` | Creation audit timestamp |
| `updated_at` | `timestamptz` | No | `now()` | Set by shared update trigger |

Use unique expression index `UNIQUE (lower(name))`; it also supports case-insensitive lookup. The initial catalog includes Mathematics. Deactivate rather than delete a subject with topics.

### `topics`

Ordered topic catalog within one subject.

| Column | PostgreSQL type | Nullable | Default | Constraint / reference |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | No | `gen_random_uuid()` | PK |
| `subject_id` | `uuid` | No | — | FK → `subjects(id)` `ON DELETE RESTRICT` |
| `name` | `varchar(100)` | No | — | Check nonblank; unique case-insensitively within subject |
| `description` | `text` | Yes | — | Optional |
| `display_order` | `integer` | No | `0` | Check `display_order >= 0` |
| `status` | `text` | No | `'active'` | Check: `active`, `inactive` |
| `created_at` | `timestamptz` | No | `now()` | Creation audit timestamp |
| `updated_at` | `timestamptz` | No | `now()` | Set by shared update trigger |

Unique expression index `(subject_id, lower(name))` prevents duplicate topic names within one subject. Index `(subject_id, status, display_order)` supports ordered active-topic lists. Deactivate topics with question history rather than deleting them. Initial Mathematics topics include Division, Fractions, Measurement, Time, and Money.

DC-49 subject writes are Admin-only; Admins and Teachers may manage topics. Active topics require an active subject. New class associations require active grades and are replaced atomically; an existing association remains recorded when a grade is later deactivated. For class-specific question creation, select only active topics associated with an active applicable grade (enforced by DC-39).

### `topic_academic_classes` (DC-48)

Associates catalog topics with canonical grade levels. It uses a composite primary key and restrictive foreign keys so the same association cannot be duplicated and referenced topics or grades cannot be deleted. `ix_topic_academic_classes_academic_class_id` supports grade-to-topic lookup. The migration associates each seeded Mathematics topic with existing active grades 3, 4, and 5; it resolves grades by `grade_level` and does not create or alter class records.

### `questions`

Revision `0006_questions_and_options` implements these tables. Each question stores one required, restrictive `academic_class_id` independently from topic applicability, retaining historical grade classification for future challenge references. `ix_questions_class_status_difficulty` supports grade-specific lookup alongside the approved topic/status/difficulty index. Published question UUIDs remain stable: corrections create a replacement and archive the original.

Teacher-reviewed question-bank entry. Question text and explanation are trusted content; `explanation` and answer-key data are not student response fields.

| Column | PostgreSQL type | Nullable | Default | Constraint / reference |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | No | `gen_random_uuid()` | PK |
| `topic_id` | `uuid` | No | — | FK → `topics(id)` `ON DELETE RESTRICT` |
| `academic_class_id` | `uuid` | No | none | FK academic_classes(id), ON DELETE RESTRICT; historical grade classification |
| `question_text` | `text` | No | — | Check `btrim(question_text) <> ''` |
| `difficulty` | `text` | No | — | Check: `easy`, `medium`, `hard` |
| `explanation` | `text` | Yes | — | Teacher/internal explanation; not returned to students by default |
| `status` | `text` | No | `'draft'` | Check: `draft`, `in_review`, `published`, `archived` |
| `created_by_user_profile_id` | `uuid` | Yes | — | FK → `user_profiles(id)` `ON DELETE RESTRICT`; null only for system-seeded content |
| `created_at` | `timestamptz` | No | `now()` | Creation audit timestamp |
| `updated_at` | `timestamptz` | No | `now()` | Set by shared update trigger |

`ix_questions_topic_status_difficulty` supports published-question selection and filtered bank management; `ix_questions_class_status_difficulty` supports grade-specific lookup. Database lifecycle triggers enforce `draft → in_review`, `in_review → draft/published`, and `published → archived`. In-review questions may return to draft. Published content is immutable; corrections create a replacement question and archive the old entry so future challenge history can continue to refer to the original. DC-51 staff services require active subject/topic/class applicability for creation, classification changes, review submission, and publication; archival and return-to-draft preserve history after catalog deactivation. Human author deletion is restricted while authored questions exist.

Enforce immutability at both layers. Backend question-bank services reject content edits after publication and return a clear validation error; only the `published → archived` status transition is allowed. For questions whose existing status is `published` or `archived`, the trigger rejects all status changes except `published → archived`. Archived questions are terminal. For `draft` and `in_review` questions, the documented review lifecycle transitions remain permitted. For an archived row, no business fields may change. The trigger may permit the database-maintained `updated_at` value to change during the allowed archive transition.

### `question_options`

At commit, deferred constraint triggers require in-review, published, and archived questions to retain at least two options and exactly one correct option. The trigger resolves the final persisted question state and permits valid question/option assembly within one transaction. The `BEFORE` option guard locks the parent before insert/update/delete, rejects mutation after publication or archival, and prevents changing the owning question. Draft deletion can cascade options; published and archived question deletion is rejected.

Multiple-choice answer options. `is_correct` is confidential answer-key data. It must only be selected by explicitly authorized teacher/admin response schemas and must never be serialized into student-facing schemas. Options of a published or archived question are immutable as well.

| Column | PostgreSQL type | Nullable | Default | Constraint / reference |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | No | `gen_random_uuid()` | PK |
| `question_id` | `uuid` | No | — | FK → `questions(id)` `ON DELETE CASCADE` |
| `option_text` | `text` | No | — | Check `btrim(option_text) <> ''` |
| `display_order` | `smallint` | No | — | Check `display_order >= 1`; unique per question |
| `is_correct` | `boolean` | No | `false` | Answer-key flag; one correct option maximum per question |
| `created_at` | `timestamptz` | No | `now()` | Creation audit timestamp |
| `updated_at` | `timestamptz` | No | `now()` | Set by shared update trigger |

Unique `(question_id, display_order)` provides stable ordering and its index supports option listing. `question_id` is immutable after option creation; replace an option by deleting and inserting within the authorized question-edit transaction. A database `BEFORE INSERT OR UPDATE OR DELETE` trigger on `question_options` locks the owning question and rejects any option mutation when the parent is published or archived. Backend services apply the same rule and return a clear validation error. A partial unique index on `(question_id) WHERE is_correct` guarantees **at most one** correct choice. A deferred constraint trigger validates at transaction commit that every question in `in_review` or `published` state has at least two options and exactly one `is_correct=true` option. Option writes and question status changes must lock the owning question row before mutation, then the deferred trigger validates the final committed option set; this serializes concurrent edits around the cross-row invariant. Trigger checks run when a question status changes and when options are inserted, updated, or deleted, so options can be assembled in one transaction. PostgreSQL `CHECK` constraints cannot safely enforce counts in other rows; use the deferred trigger for this cross-row invariant, not a cross-table `CHECK` or application-only validation. See [PostgreSQL constraint guidance](https://www.postgresql.org/docs/current/ddl-constraints.html).

## Lifecycle, relationships, and referential behavior

| Parent → child | FK column | `ON DELETE` | Rationale |
| --- | --- | --- | --- |
| Supabase `auth.users` → `user_profiles` | `user_profiles.id` | `CASCADE` | Profile is owned identity metadata; Auth remains the source of identity. |
| `user_profiles` → `students` | `students.user_profile_id` | `SET NULL` | Preserve the educational student record if its optional login is removed. |
| `academic_classes` → `students` | `students.academic_class_id` | `RESTRICT` | Deactivate a grade catalog row; do not orphan student classification. |
| `user_profiles` → `learning_groups` | `learning_groups.owner_user_profile_id` | `RESTRICT` | Transfer/retire owned groups before deleting the owner. |
| `academic_classes` → `learning_groups` | `learning_groups.academic_class_id` | `RESTRICT` | Preserve group classification; group class may be set null explicitly first. |
| `learning_groups` → `group_memberships` | `group_memberships.learning_group_id` | `RESTRICT` | Preserve historical membership periods. |
| `students` → `group_memberships` | `group_memberships.student_id` | `RESTRICT` | Preserve participation history. |
| `subjects` → `topics` | `topics.subject_id` | `RESTRICT` | Deactivate subject when topics exist. |
| `topics` → `questions` | `questions.topic_id` | `RESTRICT` | Preserve question categorization. |
| `user_profiles` → `questions` | `questions.created_by_user_profile_id` | `RESTRICT` | Retain human authorship; reassign authored questions before deleting a profile. |
| `questions` → `question_options` | `question_options.question_id` | `CASCADE` | Options are owned components of a question; published questions are archived, not deleted. |

All listed FKs also use `ON UPDATE RESTRICT`; application UUID keys are immutable. Deactivation is a business lifecycle operation, not a database delete. The API must perform ownership/role checks before changing group owners, memberships, question status, or answer options.

## Application authorization and privacy

- **Authentication mapping:** Supabase Auth owns credentials and the canonical account. `user_profiles.id` equals `auth.users.id`; the application profile holds only the display name, status, and audit times. No password, email duplicate, JWT, private key, or Supabase service key is stored in the domain profile.
- **Role separation:** These nine entities do not encode Admin/Teacher/Student authorization roles. DC-42 stores roles in a separate application-managed table. Do not trust client-submitted roles or interpret the JWT/PostgreSQL `role` claim as an application role. Backend services must resolve current authorization from trusted server-side data.
- **Teacher/Admin boundaries:** Only authorized teacher/admin services may create or review questions, inspect correctness, or manage groups. Group ownership is an ownership reference, not by itself proof that a request is authorized. Verify actor role and resource ownership for every operation.
- **Membership protection:** A membership is changed only through an authorized backend transaction that validates the actor, group, student eligibility, and current active-membership uniqueness. Student clients have no direct table writes.
- **Student minimization:** Store a display name and grade relationship only. The optional UserProfile link permits student participation without a login; avoid duplicating Auth attributes or collecting sensitive demographic data.
- **Answer-key isolation:** `question_options.is_correct` is internal. Student APIs use explicit allowlisted DTOs containing option ID, text, and display order only. Never return correctness flags, the explanation, or raw ORM rows to students. Teacher/admin access is separately authorized.
- **Supabase RLS:** If browser-facing access is introduced later, enable least-privilege RLS and review policies for all related tables. The intended initial model is API-mediated access; RLS does not replace API authorization.

## SQLAlchemy 2.x and Alembic implementation guidance

Future feature-owned models should import the shared `Base` from `app.db.base`; Alembic imports feature modules through `app.db.model_registry` so metadata is populated without reverse imports. Recommended SQLAlchemy mapping uses `Uuid(as_uuid=True)`, `DateTime(timezone=True)`, `server_default=text("gen_random_uuid()")` for generated IDs, and `server_default=func.now()` for timestamps. Represent case-insensitive and partial unique indexes with SQLAlchemy `Index(..., unique=True, postgresql_where=...)`/functional expressions. Implement `updated_at`, published-question and question-option immutability guards, and the published-question option invariant in reviewed Alembic migrations. Do not modify the empty baseline in place or apply this design directly to a database.

## DC-52 accepted challenge domain design, DC-53 challenge persistence, and DC-55 snapshots

The challenge domain design was accepted in DC-52. DC-53 implements `challenges`, DC-55 implements `challenge_participants`, and DC-57 implements `message_outbox`. The tables reuse the implemented `learning_groups`, `group_memberships`, `students`, `academic_classes`, `questions`, and `user_profiles` tables. The accepted decision and implementation status are recorded in [ADR-009](decisions/ADR-009-challenge-lifecycle-and-outbox.md) and shown in [Database ERD](05-Database-ERD.md).

### `challenges` (implemented by DC-53)

One manually managed daily challenge, with one question, one learning group, and one declared local calendar date.

| Column | PostgreSQL type | Nullable | Default | Constraint / reference |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | No | `gen_random_uuid()` | PK |
| `learning_group_id` | `uuid` | No | — | FK → `learning_groups(id)` `ON DELETE RESTRICT ON UPDATE RESTRICT` |
| `question_id` | `uuid` | No | — | FK → `questions(id)` `ON DELETE RESTRICT ON UPDATE RESTRICT` |
| `created_by_user_profile_id` | `uuid` | No | — | FK → `user_profiles(id)` `ON DELETE RESTRICT ON UPDATE RESTRICT` |
| `challenge_date` | `date` | No | — | Local calendar date in this row's `time_zone` |
| `time_zone` | `text` | No | — | Nonblank IANA timezone identifier, validated by the service |
| `status` | `text` | No | `'draft'` | Named check: `draft`, `published`, `closed`, `cancelled` |
| `closes_at` | `timestamptz` | No | — | Absolute UTC instant; must be after actual publication |
| `published_at` | `timestamptz` | Yes | — | Set once when a draft is manually published |
| `closed_at` | `timestamptz` | Yes | — | Set once when a published challenge is closed |
| `created_at` | `timestamptz` | No | `now()` | Immutable audit timestamp |
| `updated_at` | `timestamptz` | No | `now()` | Shared update trigger |

Named constraints: `uq_challenges_group_date` on `(learning_group_id, challenge_date)`; `fk_challenges_group`, `fk_challenges_question`, and `fk_challenges_creator`; `ck_challenges_status`; `ck_challenges_timezone_nonblank`; and `ck_challenges_lifecycle_timestamps`. The timestamp check requires `published_at` for `published` and `closed`, requires `closed_at` only for `closed`, and requires `closes_at > published_at` and `closed_at >= published_at` whenever those timestamps exist. Draft and cancelled rows have no publication/close timestamps. The lifecycle guard permits `draft → published|cancelled` and `published → closed`; closed and cancelled rows are terminal and cannot be updated or deleted. Trigger `trg_challenges_lifecycle_guard` enforces those transitions and immutable published fields. Repeat-close idempotency is a DC-54 service behavior: the service returns the existing closed challenge without issuing another update. Published challenge content and references are immutable except for the single close transition and database-maintained `updated_at`.

Indexes: the unique group/date index is also the main group history lookup. DC-53 adds `ix_challenges_status_closes_at` for operational open/overdue queries and `ix_challenges_question_id` for question reference lookups. The challenge lifecycle still has no scheduled status; DC-86 stores schedule state separately in `challenge_publication_schedules`. `published_at` is the actual publication instant, whether publication was manual or schedule-triggered, not a requested future send time.

The date is interpreted only in the stored IANA timezone; timestamps are stored as `timestamptz` instants. The POC application default is `Asia/Kolkata`, but every challenge stores an explicit IANA timezone. The database has no timezone default and code does not hard-code IST offsets. A trusted service validates the timezone with its standard timezone database and converts local input to an instant. Nonexistent or ambiguous DST local close times must be rejected unless the request supplies an explicit UTC offset. `challenge_date` is the teacher-selected local date and is not recomputed from UTC after creation. A timezone change therefore cannot silently move an existing challenge to another business date.

`question_id` is the immutable reference to approved content. DC-50 makes published question content/options immutable and keeps archived rows; only a currently `published` question can be selected for a new challenge, and status is revalidated transactionally at publication. Archiving a question after challenge publication does not invalidate the restrictive historical reference. Do not copy option correctness or explanation into participant rows. The future student-facing API must join the referenced question using a safe response projection and must never return `is_correct`.

### `challenge_participants` (implemented by DC-55, revision `0008_challenge_participants`)

Immutable eligibility snapshot created atomically with publication. Use composite PK `(challenge_id, student_id)` so an eligible student occurs once per challenge.

| Column | PostgreSQL type | Nullable | Default | Constraint / reference |
| --- | --- | --- | --- | --- |
| `challenge_id` | `uuid` | No | — | PK part; FK → `challenges(id)` `ON DELETE RESTRICT ON UPDATE RESTRICT` |
| `student_id` | `uuid` | No | — | PK part; FK → `students(id)` `ON DELETE RESTRICT ON UPDATE RESTRICT` |
| `display_name_snapshot` | `varchar(120)` | No | — | Nonblank minimal display snapshot |
| `grade_level_snapshot` | `smallint` | No | — | Check `BETWEEN 1 AND 12`; copied from the student's class at publication |
| `snapshot_at` | `timestamptz` | No | `now()` | Publication snapshot instant |

Named constraints: `pk_challenge_participants`, `fk_challenge_participants_challenge`, `fk_challenge_participants_student`, `ck_challenge_participants_name_nonblank`, and `ck_challenge_participants_grade_range`. Index `ix_challenge_participants_student_challenge` on `(student_id, challenge_id)` supports a student's challenge history. The insert guard permits inserts only while the parent is a draft; update and delete are rejected. Deferred database constraints require each inserted participant row to belong to a published challenge at commit and require at least one participant when a challenge transitions to published. These database checks enforce immutability and nonempty publication; they do not determine whether every eligible student was included. The service locks the eligible roster in the established order, compares the candidate IDs with the full current roster, then stages the rows in the caller's transaction. DC-57 stages the snapshot, lifecycle transition, and outbox event in one transaction. The helper acquires the challenge row lock last; the participant INSERT trigger reacquires that same row lock in the same transaction, so it does not add a lock after the challenge row. API routes do not expose direct snapshot mutation. Student display name, current class, or membership changes do not rewrite historical eligibility. Future responses should reference `(challenge_id, student_id)` so a non-snapshot student cannot submit.

The eligible count is the number of rows in this snapshot, not a live membership query. The approved POC participation rule is configurable with a 60% default; the required count is `ceil(snapshot_count * configured_threshold)`. Its numerator is distinct publication-time participants whose current response status is `answered`, not raw votes or updates. Changing an answer keeps a student counted once. A retraction changes the current status to `retracted` and removes that student from the numerator; participation can fall below a threshold previously reached. A threshold event already emitted on an upward crossing remains historical and is not undone by a later withdrawal. The final group explanation is required at poll closure regardless of threshold attainment. Threshold evaluation/events and explanation delivery remain implementation work for future stories beyond DC-69; DC-68 answer evaluation only derives correctness server-side.

### `message_outbox` (implemented by DC-57, revisions `0009_message_outbox` and `0010_outbox_refs`)

Provider-independent durable work records. Delivery progress is separate from `challenges.status`; a failed send never reopens or cancels a challenge.

| Column | PostgreSQL type | Nullable | Default | Constraint / reference |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | No | `gen_random_uuid()` | PK |
| `challenge_id` | `uuid` | No | — | FK → `challenges(id)` `ON DELETE RESTRICT ON UPDATE RESTRICT` |
| `event_type` | `text` | No | — | Check: `challenge_published`, `threshold_reached`, `challenge_closed` |
| `idempotency_key` | `text` | No | — | Globally unique deterministic event key |
| `payload` | `jsonb` | No | — | Object check; provider-neutral, contains no secrets or answer key |
| `delivery_status` | `text` | No | `'pending'` | Check: `pending`, `processing`, `sent`, `failed` |
| `attempt_count` | `integer` | No | `0` | Check `>= 0` |
| `available_at` | `timestamptz` | No | `now()` | Earliest retry/claim instant |
| `claimed_at` | `timestamptz` | Yes | — | Worker claim time for processing |
| `sent_at` | `timestamptz` | Yes | — | Set after provider accepts delivery |
| `last_error` | `text` | Yes | — | Sanitized operational summary; no credentials or raw sensitive payload |
| `provider_reference` | `text` | Yes | â€” | Opaque poll reference saved after successful publication for later closure |
| `created_at` | `timestamptz` | No | `now()` | Audit timestamp |
| `updated_at` | `timestamptz` | No | `now()` | Shared update trigger |

Named constraints include `fk_message_outbox_challenge`, `uq_message_outbox_idempotency_key`, `ck_message_outbox_event_type`, `ck_message_outbox_delivery_status`, `ck_message_outbox_attempt_count`, `ck_message_outbox_payload_object`, `ck_message_outbox_recipient_shape`, `ck_message_outbox_timestamps`, `ck_message_outbox_provider_reference_nonblank`, and `ck_message_outbox_published_sent_reference`. Partial unique indexes `uq_message_outbox_group_challenge_event` and `uq_message_outbox_private_challenge_student_event` preserve one group event per challenge/type and one private event per challenge/student/type. The timestamp check requires `claimed_at` exactly while processing and `sent_at` exactly when sent; pending and failed rows have neither timestamp. A stored provider reference must contain non-whitespace text, and a sent `challenge_published` event must have one. The dispatcher clears `claimed_at` on success or retry/failure. Partial index `ix_message_outbox_due` on `(delivery_status, available_at, created_at)` for pending/failed rows supports due work; `ix_message_outbox_challenge_created` on `(challenge_id, created_at)` supports challenge audit. The manually invoked dispatcher claims due rows transactionally with `FOR UPDATE SKIP LOCKED`, commits the claim, performs provider I/O outside the transaction, then records success or retry/failure. Temporary and rate-limited errors return to pending with an availability delay; permanent, configuration, and provider-reported unknown-outcome errors become failed and are not automatically retried. Invalid persisted payloads are failed before provider I/O. Unexpected provider exceptions, process interruption after the provider call, or database failure while recording success leave the row processing because the remote outcome may be unknown. Operators must reconcile with the provider before manual recovery.

The outbox stores logical challenge events and rendered provider-neutral content. A nullable opaque `provider_reference` stores the delivered poll reference needed to close a poll later. Group events resolve the approved group mapping at claim time; private events bind to the exact student and immutable finalization, verify the original provider identity and active private destination at claim time, and pass the captured destination to the provider. No recipient fallback or post-claim re-resolution is permitted. Group events are unique per challenge and type; private incorrect explanations and correct congratulations are unique per student, challenge, and type. Private explanation eligibility uses complete finalized response evidence and either the frozen delay from first valid receipt or actual full answered participation; poll closure by itself does not shorten the delay. Correct congratulations are staged only after successful settlement and use already-earned ledger points and badges.

### Eligibility, authorization, and transaction boundary (implemented by DC-57)

- Challenge create/read/update/publish/close requires a verified Supabase identity, active `user_profiles` row, and database-stored Admin or Teacher role. Admins may manage all groups; Teachers only groups they own. Creator ID is always derived from the active profile. Student access remains a separate safe projection; students cannot write challenges, snapshots, or outbox rows.
- Draft creation and publication require an active group and a question that is currently published. At publish, revalidate question status, active subject/topic/class applicability, and current group/question compatibility. For a grade-specific group, question and group classes must match. For a mixed-grade group, eligibility is limited to active students whose current academic class matches the question. Show the eligible grade and current eligible count before publication, recalculate transactionally at publication, and reject an empty set. The group/date uniqueness applies regardless of grade.
- A complete publish transaction locks eligible student rows by UUID, then group rows, subject, topic, academic class, question, and challenge; rechecks the roster under those locks; validates nonempty eligibility and `closes_at > now()`; inserts immutable participant snapshots; sets `published_at`/status; inserts the unique `challenge_published` outbox event; commits. Any failure rolls back all effects. DC-55's service verifies that the rows it stages match the full eligible roster; the database enforces only nonempty publication and participant immutability. The API response confirms database publication, not provider delivery. The snapshot controls future response eligibility but cannot guarantee a messaging provider can restrict poll visibility.
- Authorized staff may close a published challenge before or after `closes_at`. On first close, lock the group and challenge, set `closed` and actual `closed_at`, and insert the unique close event in one transaction. A repeated request returns the existing closed challenge without issuing another update, preserving the original `closed_at`, participant snapshot, and deadline. A threshold event should be enqueued in the transaction that first records the response crossing the threshold (future response work), guarded by the unique challenge/event key; DC-57 does not generate it.
- External provider calls happen only after the lifecycle commit. The manually invoked dispatcher uses a short claim transaction, performs provider I/O outside database transactions, and updates delivery state in a separate transaction. A database transaction cannot make external messaging exactly once; event keys and provider idempotency where available provide at-least-once/retry safety.
- RLS is enabled on all three API-owned tables, and direct `PUBLIC`, `anon`, and `authenticated` privileges are revoked with no browser policies. The trusted API session enforces application role and resource authorization. Student response projections omit correctness, explanations until the product release condition, and all internal outbox fields.

### Approved product rules

For mixed-grade groups, the one question's grade determines eligibility: only active students at that grade are snapshotted. One challenge per group/local date applies regardless of grade. The application default is `Asia/Kolkata`, while every challenge stores its explicit IANA timezone. Staff may close early; `closed_at` records the actual first close and the configured `closes_at` and participant snapshot remain unchanged. Only currently published questions may be selected; later archival does not invalidate historical challenge references. Eligibility snapshots determine response eligibility but do not guarantee provider-level poll visibility restrictions.


## Future-domain boundaries

DC-34 defined the original nine entities above. DC-52 accepted the design for `challenges`, `challenge_participants`, and `message_outbox`; DC-53, DC-55, and DC-57 implement those tables. The original deferred response, badge, point ledger, provider identity, and Telegram update designs were later implemented in their respective stories. The participant composite key remains the eligibility boundary for responses and badge award evidence.

### `telegram_group_mappings` (DC-60)

One administrator-approved mapping connects one internal learning group to one Telegram group or supergroup. Telegram identifiers stay in this messaging-owned table and in the provider-specific opaque poll reference; they do not enter challenge services or the provider-neutral publication payload.

| Column | PostgreSQL type | Nullable | Default | Constraint / reference |
| --- | --- | --- | --- | --- |
| `id` | `uuid` | No | `gen_random_uuid()` | PK |
| `learning_group_id` | `uuid` | No | — | FK → `learning_groups(id)` `ON DELETE RESTRICT ON UPDATE RESTRICT`; unique, one mapping per internal group |
| `telegram_chat_id` | `bigint` | No | — | Signed 64-bit Telegram group/supergroup ID; unique |
| `registration_status` | `text` | No | `'active'` | Check: `active`, `inactive`; only admin-confirmed and verified mappings are stored |
| `registered_by_user_profile_id` | `uuid` | No | — | FK → `user_profiles(id)` `ON DELETE RESTRICT ON UPDATE RESTRICT`; administrator who confirmed registration |
| `created_at` | `timestamptz` | No | `now()` | Audit timestamp |
| `updated_at` | `timestamptz` | No | `now()` | Shared update trigger |

Revision `0011_telegram_group_mappings` implements this table with named restrictive FKs, one-to-one unique constraints, status check and registering-profile index. It enables RLS, creates no browser policies, revokes direct `PUBLIC`, `anon`, and `authenticated` privileges, and installs the standard immutable-creation/update-time audit trigger. Application services enforce Admin mapping management and Teacher read access only for owned groups. Mapping changes lock group, mapping, then unresolved publication rows and are rejected while publication is pending, processing, or failed with an unknown delivery outcome. Historical provider references remain unchanged.

Teachers may identify a destination and add the bot, but only an authenticated Admin can independently confirm and manage the mapping. The server verifies the chat is a group/supergroup, calls `getMe` and `getChatMember` to validate the configured bot's identity and membership, and checks that bot permissions allow sending polls. Bot membership alone is not proof that the chat belongs to a Teacher's learning group.

Mapping changes take the learning-group lock before the mapping and outbox locks. Reject a chat-ID change or deactivation while that group's publication event is pending, processing, or has an unresolved ambiguous outcome. Dispatcher preflight uses the same group-first ordering and snapshots the mapping before commit. Once a poll is sent, later closure uses the persisted provider reference for the original Telegram chat, never the group's current mapping. Registration status or mapping changes must not rewrite historical poll references.

## DC-64 inbound response schema (implemented through DC-68)

The six entities below follow the approved design in [ADR-011](decisions/ADR-011-secure-inbound-responses-and-student-identity-linking.md). DC-65 implements the inbox; DC-66 implements the two identity tables; DC-67 implements poll association; DC-68 implements current response and response history. The overlay ERD is in [Database ERD](05-Database-ERD.md). Every implemented table is API-owned, has RLS enabled with no browser policies, and revokes direct `PUBLIC`, `anon`, and `authenticated` grants. Only the trusted API principal may access it. All FKs use `ON UPDATE RESTRICT`; deletes are restricted unless a later approved retention operation explicitly purges terminal records.

### `student_external_identities` (implemented DC-66, revision `0013_student_identity_linking`)

One verified external account link per provider account and internal student. Telegram IDs are stored as canonical decimal text; no usernames or profile names are stored.

| Column | Type | Nullable | Proposed constraint/reference |
| --- | --- | --- | --- |
| `id` | `uuid` | No | PK, `gen_random_uuid()` |
| `student_id` | `uuid` | No | FK `students(id)` `ON DELETE RESTRICT` |
| `provider` | `text` | No | Nonblank provider discriminator |
| `provider_account_id` | `text` | No | Nonblank provider bot/account identity |
| `provider_user_id` | `text` | No | Nonblank verified provider user ID |
| `status` | `text` | No | `active` or `revoked` |
| `verified_at` | `timestamptz` | No | Linking inbox event's immutable `received_at`, not processor time |
| `revoked_at` | `timestamptz` | Yes | Set once when status becomes revoked |
| `revoked_by_user_profile_id` | `uuid` | Yes | FK `user_profiles(id)` `ON DELETE RESTRICT` |
| `created_at` | `timestamptz` | No | `now()` |

Checks bind active rows to null revocation fields and revoked rows to both revocation fields. Partial unique indexes enforce one active `(provider, provider_account_id, provider_user_id)` identity and one active identity per `(provider, provider_account_id, student_id)`. A unique composite key `(id, student_id, provider, provider_account_id)` allows the consumed-request FK to prove that its resulting identity belongs to the same student and provider account. A database guard and service check prohibit ever assigning a provider identity to a different student in the POC, including after revocation; a same-student relink requires fresh proof and a new row. Revision `0014_identity_lifecycle` prevents identity reassignment and reopening a revoked row. `ix_student_external_identities_student_status` supports staff revocation and history lookup. Link rows are never reassigned or hard-deleted.

### `student_identity_link_requests` (implemented DC-66, revision `0013_student_identity_linking`)

Single-use, short-lived proof that an Admin authorized a student link. The credential is a keyed digest only.

| Column | Type | Nullable | Proposed constraint/reference |
| --- | --- | --- | --- |
| `id` | `uuid` | No | PK |
| `student_id` | `uuid` | No | FK `students(id)` `ON DELETE RESTRICT` |
| `provider` / `provider_account_id` | `text` | No | Nonblank provider and verified bot/account scope |
| `credential_digest` | `bytea` | No | Unique HMAC-SHA-256 digest; never raw credential |
| `credential_key_version` | `text` | No | Non-secret pepper version for rotation during the short TTL |
| `status` | `text` | No | `pending`, `consumed`, `revoked`, `expired`, `locked` |
| `issued_by_user_profile_id` | `uuid` | No | FK `user_profiles(id)` `ON DELETE RESTRICT`; stored Admin |
| `expires_at` | `timestamptz` | No | Issuance time + approved 15-minute lifetime |
| `attempt_count` | `integer` | No | Default 0; check 0 through 5, maximum five attempts per request |
| `consumed_identity_id` | `uuid` | Yes | FK `student_external_identities(id)` `ON DELETE RESTRICT` |
| `consumed_at` | `timestamptz` | Yes | Set only on successful proof |
| `revoked_by_user_profile_id` | `uuid` | Yes | FK `user_profiles(id)` `ON DELETE RESTRICT`; set for staff revocation or Admin supersession |
| `revoked_at` | `timestamptz` | Yes | Set when status becomes revoked, including Admin supersession |
| `created_at` | `timestamptz` | No | `now()` |

Checks enforce status/lifecycle field combinations, expiry after creation, and a maximum of five attempts per request. The approved provider-user limit is five attempts in any 15-minute window and is counted using the separate keyed HMAC pseudonym in the inbound table. A partial unique index permits one pending request per `(provider, provider_account_id, student_id)`; a unique digest index supports constant-time HMAC comparison after lookup. `consumed_identity_id` is also unique, and together with `(student_id, provider, provider_account_id)` forms a composite FK to the identity's matching composite unique key. `ix_student_identity_link_requests_expiry` on `(status, expires_at)` supports cleanup and expiry checks. Supersession uses existing status `revoked` with actor/time metadata. Identity creation requires current status `pending` at consume time, in addition to a proof received within its lifetime; revoked, superseded, attempt-locked, consumed, and terminally expired requests cannot create/restore identity regardless of proof receipt time. Revision `0014_identity_lifecycle` makes terminal transitions one-way. The Admin authorization decision is checked on every issue/revoke operation, not encoded as a caller-supplied role.

### `provider_poll_associations` (implemented DC-67, revision `0015_provider_poll_associations`)

Normalized, indexed poll lookup created atomically with successful publication result persistence. It is one-to-one with the sent publication event, and does not replace `message_outbox.provider_reference`.

| Column | Type | Nullable | Proposed constraint/reference |
| --- | --- | --- | --- |
| `id` | `uuid` | No | PK |
| `publication_outbox_id` | `uuid` | No | Unique FK `message_outbox(id)` `ON DELETE RESTRICT` |
| `provider` | `text` | No | Nonblank provider discriminator |
| `provider_account_id` | `text` | No | Original provider bot/account identity |
| `provider_poll_id` | `text` | No | Original provider poll identity |
| `provider_chat_id` | `text` | No | Original provider chat identity from durable reference |
| `provider_message_id` | `text` | No | Original provider message identity from durable reference |
| `option_id_order` | `jsonb` | No | Array of ordered question-option UUIDs actually sent |
| `provider_option_id_map` | `jsonb` | No | Stable provider option ID strings to internal UUIDs; empty when unsupported |
| `published_at` | `timestamptz` | No | Provider success persistence time |

Unique `(provider, provider_account_id, provider_poll_id)` is the inbound lookup key. Checks require nonblank provider IDs, a JSON array with 2–12 UUID strings, and a JSON object for the provider-ID map. `option_id_order` always records exact send order and remains the positional mapping. Telegram's successful poll result supplies `PollOption.persistent_id`; `provider_option_id_map` stores each persistent ID to internal UUID pair in the same publication result transaction. Telegram `PollAnswer.option_ids` maps as zero-based positions and `option_persistent_ids` maps through the persistent-ID object. Both arrays must have the same cardinality and resolve in the same order to identical UUIDs; mismatched/empty-only-one-form is rejected. For providers without persistent option IDs, the object is empty and positional mapping is authoritative. Every map target must occur exactly once in `option_id_order`. The service validates all members against the immutable challenge question's options and original publication payload. The FK must point to a `challenge_published` outbox event in `sent` state with a nonblank durable provider reference; because this is cross-row state, validate under the outbox row lock in the same transaction that persists success. No current mapping FK exists by design.

DC-67 implements the table with RLS enabled and direct browser-role grants revoked. The successful publication result transaction writes the opaque outbox provider reference, the original provider/account/poll/chat/message identifiers, the request's frozen option order, persistent Telegram option-ID mappings, and sent outbox state together. Telegram publication results without complete, unique persistent option IDs fail closed as an unknown delivery outcome and are not automatically retried. The association is immutable through application behavior and references the original publication; resolution never reads the current group mapping. The resolver decodes the stored Telegram reference and checks its challenge, bot, poll, chat, and message identifiers against the original association before validating an answer. If no association is visible while a publication is processing, it returns the inbox row to pending with payload and receipt preserved and bounded backoff; retry exhaustion or missing/failed/ambiguous association quarantines the row with its minimized payload retained. Validated intents leave the inbox row processing for DC-68 to commit response and history atomically.

### `messaging_inbound_updates` (implemented DC-65, revision `0012_messaging_inbound_updates`)

Provider-neutral durable inbox and deduplication tombstone. Store normalized allowlisted fields only; never retain raw Telegram Update JSON.

| Column | Type | Nullable | Constraint/reference |
| --- | --- | --- | --- |
| `id` | `uuid` | No | PK |
| `provider` / `provider_account_id` | `text` | No | Nonblank provider and verified bot/account identity |
| `provider_update_id` | `text` | No | Provider identifier, unique with provider/account |
| `provider_sequence` | `bigint` | Yes | Numeric ordering value when supplied; Telegram `update_id` |
| `sequence_epoch` | `integer` | No | Nonnegative provider-account sequence generation |
| `event_kind` | `text` | No | `poll_answer` or `private_identity_start` |
| `provider_poll_association_id` | `uuid` | Yes | DC-73 revision `0018_inbound_poll_association`; write-once FK to a validated original sent poll association, `ON DELETE RESTRICT` |
| `normalized_payload` | `jsonb` | Yes | Allowlisted poll/user/position IDs/persistent option IDs or start-token digest; cleared after terminal state |
| `rate_limit_subject_digest` | `bytea` | Yes | Keyed HMAC pseudonym for provider-user rate windows; separate from clearable payload |
| `status` | `text` | No | `pending`, `processing`, `processed`, `rejected`, `quarantined` |
| `attempt_count` | `integer` | No | Default 0; nonnegative and bounded |
| `received_at` | `timestamptz` | No | PostgreSQL `clock_timestamp()` sampled immediately before insert; only a successful commit makes it the first durable receipt |
| `available_at` | `timestamptz` | No | Due time for manual retry |
| `claimed_at` / `lease_expires_at` / `processed_at` | `timestamptz` | Yes | Claim lease and terminal time |
| `claim_token` | `uuid` | Yes | Fresh processor ownership token; required while processing |
| `last_error_code` | `text` | Yes | Sanitized allowlisted code only |
| `created_at` / `updated_at` | `timestamptz` | No | Audit timestamps |

Unique `(provider, provider_account_id, provider_update_id)` prevents repeated delivery. The migrations enable RLS, revoke browser-role grants, and install triggers that prevent changes to identity, sequence, creation, and first receipt fields. Revision `0018_inbound_poll_association` additionally validates that the optional association points to a sent `challenge_published` event for the same provider/account and that initial retained poll routing evidence agrees; once assigned, the reference cannot change or be cleared. `received_at` is sampled with PostgreSQL `clock_timestamp()` immediately before the insert in the same transaction; it becomes authoritative only after commit. Duplicate inserts leave the original row and timestamp unchanged. `event_kind` permits only normalized `poll_answer` and `private_identity_start`; authenticated unsupported kinds and malformed supported events are acknowledged without insertion. Checks constrain status, counters, epoch, and lifecycle fields. Claims commit a fresh token and lease; later ownership-sensitive changes require that token. The manual command performs one bounded `FOR UPDATE SKIP LOCKED` claim pass and does not invoke a worker. Per-provider-user link start attempts are limited to five in 15 minutes using a separate HMAC pseudonym, which is cleared from rows after the rate window. The webhook source limiter is process-local and bounded, defaults to 60 requests per peer per 60 seconds, and does not trust forwarding headers; deployments with multiple API processes need an upstream shared limit before production. For poll answers, a missing sequence or seven-day-or-longer account receipt gap creates sticky ambiguity. Subsequent poll answers remain quarantined until independent evidence and reviewed reconciliation; later receipts cannot clear the marker. Ordinary out-of-order deliveries within a confirmed epoch do not create a boundary marker. DC-73 serializes private-proof and poll-answer row processing with the existing provider/account advisory lock before locking an inbox row, retains eligible vote payload during bounded proof retry, and records validated association identity before terminal cleanup.

DC-68 replaces the DC-67 deferred valid-intent handoff with a same-transaction response service. It revalidates the claim and poll intent under the shared per-bot ingress sequence lock, serializes by the locked student and current response, persists newer answers or withdrawals to current state and immutable history, derives correctness from the private option key, and completes the inbox row atomically. Stale updates do not change current response or history. Terminal inbox payloads are cleared; quarantined minimized payloads remain available for reviewed disposition. The manual processor makes no Telegram calls and introduces no worker.

### `challenge_responses` (implemented DC-68, revision `0016_challenge_responses_history`)

One current answer/retraction per publication-time participant.

| Column | Type | Nullable | Constraint/reference |
| --- | --- | --- | --- |
| `id` | `uuid` | No | PK |
| `challenge_id` / `student_id` | `uuid` | No | Unique pair; composite FK to `challenge_participants(challenge_id, student_id)` `ON DELETE RESTRICT` |
| `status` | `text` | No | `answered` or `retracted` |
| `selected_question_option_id` | `uuid` | Yes | FK `question_options(id)` `ON DELETE RESTRICT` |
| `selected_option_index` | `smallint` | Yes | Zero-based position in `provider_poll_associations.option_id_order` |
| `last_inbound_update_id` | `uuid` | No | FK `messaging_inbound_updates(id)` `ON DELETE RESTRICT` |
| `last_sequence_epoch` / `last_provider_sequence` | `integer` / `bigint` | No | Ordering tuple of last accepted change |
| `received_at` | `timestamptz` | No | First durable receipt time of last accepted change |
| `created_at` / `updated_at` | `timestamptz` | No | Audit timestamps |

Checks require both option fields for `answered`, both null for `retracted`, and index in 0–11. Unique `(challenge_id, student_id)` plus composite unique `(id, challenge_id, student_id)` supports history consistency and student lookups. A unique FK on `last_inbound_update_id` ensures one provider update cannot become the latest state for multiple responses. `ix_challenge_responses_student_challenge` supports student history; partial `ix_challenge_responses_answered_challenge` on `(challenge_id, student_id)` where status is `answered` supports distinct participation counts. Service validation checks the selected option belongs to the immutable question for that challenge and agrees with the stored provider option map. Answered/retracted changes occur only through the response processor.

### `challenge_response_history` (implemented DC-68, revision `0016_challenge_responses_history`)

Append-only record of each accepted newer answer or retraction.

| Column | Type | Nullable | Constraint/reference |
| --- | --- | --- | --- |
| `id` | `uuid` | No | PK |
| `challenge_response_id` | `uuid` | No | FK `challenge_responses(id)` `ON DELETE RESTRICT` |
| `challenge_id` / `student_id` | `uuid` | No | Composite FK to `challenge_participants` `ON DELETE RESTRICT` |
| `inbound_update_id` | `uuid` | No | Unique FK `messaging_inbound_updates(id)` `ON DELETE RESTRICT` |
| `external_identity_id` | `uuid` | No | FK `student_external_identities(id)` `ON DELETE RESTRICT` |
| `provider_poll_association_id` | `uuid` | No | FK `provider_poll_associations(id)` `ON DELETE RESTRICT` |
| `action` | `text` | No | `answered` or `retracted` |
| `selected_option_index` | `smallint` | Yes | Zero-based provider index; null on retract |
| `selected_question_option_id` | `uuid` | Yes | FK `question_options(id)`; null on retract |
| `sequence_epoch` / `provider_sequence` | `integer` / `bigint` | No | Provider order tuple |
| `received_at` / `recorded_at` | `timestamptz` | No | First receipt and DB persistence times |

Checks align action and selected-option nullability. Unique `inbound_update_id` makes one accepted history row per update; unique `(challenge_id, student_id, sequence_epoch, provider_sequence)` prevents duplicate history for a participant's provider sequence. A composite FK `(challenge_response_id, challenge_id, student_id)` references the matching `(id, challenge_id, student_id)` response key, and `(challenge_id, student_id)` also references the publication participant. `ix_challenge_response_history_participant_time` on `(challenge_id, student_id, recorded_at, id)` supports authorized audit history. History is append-only by database enforcement: a trigger rejects UPDATE and DELETE for application principals, in addition to no update/delete API and no browser grant. Any later legally required purge must be a separately approved privileged retention operation and is not part of this design. The option FK plus service validation preserves the question association.

### Retention and relationship rules

All response writes require an identity valid at `received_at` and the existing composite participant key. Validity means `verified_at < received_at` and no revocation at receipt (`revoked_at IS NULL OR received_at < revoked_at`); equal timestamps fail closed and identities established after receipt can never capture delayed votes. Inactive students can still be eligible if the immutable publication snapshot contains them; current roster status does not rewrite eligibility. Identity revocation blocks updates received at/after revocation but does not invalidate accepted history. Challenge, participant, question-option, poll association, identity, and history references are restrictive. The normalized payload is cleared after terminal processing; retain unreferenced terminal inbox records for the approved 90-day period. Keep response history for the challenge-record retention period. Keep identity audit records for one year, subject to historical FK restrictions; those references can require retention beyond one year. A broader production educational-record retention/deletion policy remains separate; no retention job is part of DC-64.

DC-68 derives response correctness server-side by joining the selected option to `question_options.is_correct`; correctness is not stored in the inbox or exposed in student/webhook projections, logs, or provider messages. The approved POC rule is a configurable 60% default participation threshold with the calculation and retraction behavior described above; a final explanation remains required at closure. Threshold evaluation/events and explanation delivery are approved policies but implementation is deferred to future stories beyond DC-69.

## DC-71 accepted scoring and rewards design entities; DC-72/DC-73 implementation

This design reuses the implemented `challenges`, `challenge_participants`, `provider_poll_associations`, `challenge_responses`, and `challenge_response_history`. It does not add another response or answer evaluation table. The accepted design relationships are shown in the [DC-71 ERD](05-Database-ERD.md#accepted-scoring-and-rewards-design-dc-72-through-dc-74-persistence-implemented) and its [scalable SVG](images/dc71-scoring-rewards-domain-erd.svg). The accepted decision, readiness algorithm, API contracts, ranking and blocker policy are in [ADR-012](decisions/ADR-012-scoring-and-rewards-architecture.md).

### `challenge_score_settlements` (implemented in revision 0017)

One immutable row means one challenge is fully settled. A closed challenge can remain unsettled until all potentially relevant pre-cutoff work is complete or reviewed.

| Column | PostgreSQL type | Null | Constraint/reference |
| --- | --- | --- | --- |
| `id` | `uuid` | No | PK, generated UUID |
| `challenge_id` | `uuid` | No | Unique FK to `challenges(id)`, `ON DELETE RESTRICT`; unique with `id` for ledger FK |
| `provider_poll_association_id` | `uuid` | No | FK to original `provider_poll_associations(id)`, `ON DELETE RESTRICT` |
| `policy_version` | `text` | No | Nonblank; initially `scoring-v1` |
| `closes_at_snapshot` / `closed_at_snapshot` | `timestamptz` | No | Immutable copies of deadline and actual closure |
| `effective_cutoff` | `timestamptz` | No | Check equals `LEAST(closes_at_snapshot, closed_at_snapshot)` |
| `participant_count` | `integer` | No | Positive publication-snapshot size |
| `answered_count` / `correct_count` | `integer` | No | Nonnegative; correct ≤ answered ≤ participants |
| `settled_by_user_profile_id` | `uuid` | No | Verified actor FK to `user_profiles(id)`, `ON DELETE RESTRICT` |
| `settled_at` / `created_at` | `timestamptz` | No | Settlement and creation audit instants |

Named constraints: `pk_challenge_score_settlements`, `uq_challenge_score_settlements_challenge`, `uq_challenge_score_settlements_id_challenge`, `fk_challenge_score_settlements_challenge`, `fk_challenge_score_settlements_poll_association`, `fk_challenge_score_settlements_actor`, `ck_challenge_score_settlements_policy`, `ck_challenge_score_settlements_cutoff`, and `ck_challenge_score_settlements_counts`. The unique challenge index enforces one settlement per challenge. Index the association FK for restrictive-reference checks. Row updates/deletes are prohibited by application policy and a database immutability guard.

### `point_transactions` (implemented in revision 0017)

Append-only ledger with one row per participant per settlement. Explicit zero rows represent incorrect, retracted, absent, invalid, or ineligible final outcomes; a missing row is an incomplete settlement.

| Column | PostgreSQL type | Null | Constraint/reference |
| --- | --- | --- | --- |
| `id` | `uuid` | No | PK, generated UUID |
| `settlement_id` / `challenge_id` | `uuid` | No | Composite FK to settlement `(id, challenge_id)`, `ON DELETE RESTRICT` |
| `student_id` | `uuid` | No | With `challenge_id`, FK to exact `challenge_participants` composite key, `ON DELETE RESTRICT` |
| `final_response_id` | `uuid` | Yes | Composite FK `(id, challenge_id, student_id)` to `challenge_responses`; absent only for no accepted response |
| `final_response_history_id` | `uuid` | Yes | FK to exact final accepted `challenge_response_history(id)`, `ON DELETE RESTRICT` |
| `outcome` | `text` | No | `correct`, `incorrect`, `retracted`, or `unanswered` |
| `points` | `integer` | No | Nonnegative; `scoring-v1` is 10 for correct and zero otherwise |
| `created_at` | `timestamptz` | No | Audit instant |

Named constraints: `pk_point_transactions`, `uq_point_transactions_settlement_student`, `fk_point_transactions_settlement_challenge`, `fk_point_transactions_participant`, `fk_point_transactions_final_response`, `fk_point_transactions_final_history`, and `ck_point_transactions_outcome_evidence`. Evidence check requires current-response and history references for correct/incorrect/retracted rows and null references for unanswered rows. The service validates history/current-response agreement and derives correctness from the immutable question option. The unique `(settlement_id, student_id)` prevents repeat awards. Index `(student_id, settlement_id)` for progress and `(challenge_id, student_id)` for evidence. Rows cannot be updated or deleted; totals are always derived from this ledger and never stored in a mutable counter.

### `badges` and `student_badges` (implemented by DC-74, revision `0019_badges`)

`badges` is a versioned immutable definition table. Columns are `id uuid PK`, `code text`, `definition_version text`, `display_name text`, `award_scope text`, and `created_at timestamptz`. Check nonblank code/version/name and that `daily_star` maps only to `challenge` while `maths_explorer` maps only to `learning_group`; named unique `uq_badges_code_version` and `uq_badges_id_code_scope (id, code, award_scope)` for exact-version composite references. A repeatable seed inserts the approved `daily_star`/challenge-scope and `maths_explorer`/learning-group-scope definitions only if absent, then verifies the existing definition exactly; it never updates an existing definition or award. A changed rule receives a new definition version.

`student_badges` is immutable award evidence: `id uuid PK`, `badge_id uuid`, `badge_code text`, `award_scope text`, `student_id uuid`, `learning_group_id uuid`, `challenge_id uuid NULL`, `triggering_settlement_id uuid`, `awarded_at timestamptz`, and `created_at timestamptz`. All IDs are restrictive FKs; `(badge_id, badge_code, award_scope)` references the exact versioned badge definition, and `(challenge_id, student_id)` references the publication participant when challenge-scoped. The triggering settlement is required for both scopes; a composite `(triggering_settlement_id, challenge_id)` FK ties a challenge-specific award to that challenge's settlement. The named check `ck_student_badges_scope_shape` requires challenge scope to have a challenge ID and group scope to have none; group is always present. Named partial unique indexes use stable badge identity across definition versions: `uq_student_badges_challenge_award (badge_code, student_id, challenge_id) WHERE award_scope='challenge'` and `uq_student_badges_group_award (badge_code, student_id, learning_group_id) WHERE award_scope='learning_group'`. Index `(student_id, learning_group_id, awarded_at)` for authorized progress reads. Deletion/update is restricted by FKs and append-only policy/database guard.

Daily Star is earned once per correct settled challenge and can repeat across challenges. Maths Explorer is earned once per student per learning group after five distinct correct settled challenges in that group. Neither badge changes points. An already-settled result may have its badge rows reconciled idempotently in DC-74 without rewriting its settlement/ledger; no bulk historical scoring is approved. Before initial award or reconciliation, validate the triggering settlement, challenge, group, student snapshot, and corresponding `correct`/10-point ledger evidence. Maths Explorer additionally requires five distinct correct settled challenge ledger rows for that student/group. Both initial evaluation and reconciliation hold the learning-group row lock while checking eligibility and inserting awards; multi-group work locks group UUIDs in sorted order. The stable-code unique indexes are the final concurrency guard across definition versions.

Settlement, ledger, badge-definition, and award tables are API-owned. All enable RLS, create no browser policies, and revoke direct `PUBLIC`, `anon`, and `authenticated` privileges. Only trusted API operations after verified role and resource authorization may read/write them. All references are historical and restrictive; no cascade deletion or cleanup job is proposed. Settlement/ledger/award rows and badge definitions are immutable and audit times are persisted; there is no mutable point total.

DC-76 validates the persisted evidence path without changing the schema: a guarded rollback-isolated synthetic workflow processes final responses, blocks settlement on an unresolved timely receipt, settles the complete participant ledger, awards eligible badges, and reads group-scoped leaderboard/progress results through their HTTP routes. Existing focused tests continue to cover PostgreSQL constraints, cross-version badge uniqueness, concurrent settlement, rollback, and single-statement read snapshots. The expected Alembic head remains `0019_badges`; no migration or pagination schema is part of DC-76.

## Open questions for later stories

- Confirm whether future school or section entities are needed; `academic_classes` currently means a canonical grade level, not a school-specific classroom.
- Confirm whether a student may later link multiple guardian accounts. This design permits at most one `UserProfile` link per student and should be extended explicitly if guardian relationships are required.
- DC-52's accepted challenge rules are recorded in ADR-009; implementation is deferred to later stories.
- Future response/scoring stories must define response versioning, answer submission idempotency, and scoring ledger constraints without exposing answer keys.
