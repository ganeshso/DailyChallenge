# Core Domain Database ERD

DC-86 implements `challenge_publication_schedules`, and DC-87 adds the internal `automation_stage_cursors` table for fair bounded continuation, as described in [ADR-014](decisions/ADR-014-scheduling-and-automation.md) and [Database Design](04-Database-Design.md#dc-87-automation-stage-cursors).

DC-78 implements lifecycle settings and frozen participant/required-count columns on `challenges`. DC-83 implements `challenge_response_finalizations` and the history acceptance disposition. DC-80 implements original-poll closure evidence and the final group explanation outbox handoff; DC-84 implements per-student private explanation and congratulations intents with partial uniqueness and participant/finalization references.

## DC-77 proposed participation and finalization design

This overlay combines implemented DC-78–84 data and lifecycle behavior. Revision `0021_response_finalization` implements terminal response evidence. Revision `0023_group_explanation_handoff` implements `provider_poll_closure_evidence` and pins a single final explanation outbox row to the original provider poll association. Revision `0024_poll_assoc_guard` permits validated closure updates to bind to that association. Revision `0025_private_message_outbox` implements per-student private event references and uniqueness. See [ADR-013](decisions/ADR-013-participation-answer-finalization-and-explanations.md) for exact checks, cardinality, and lifecycle semantics.

![Proposed DC-77 participation and answer finalization ERD](images/dc77-participation-finalization-erd.svg)

```mermaid
erDiagram
    CHALLENGES ||--o{ CHALLENGE_PARTICIPANTS : snapshots
    AUTOMATION_STAGE_CURSORS {
        text stage_key PK
        text last_candidate_id
        timestamptz updated_at
    }
    CHALLENGES ||--o| CHALLENGE_PUBLICATION_SCHEDULES : schedule
    CHALLENGE_PUBLICATION_SCHEDULES ||--o{ CHALLENGE_SCHEDULE_AUTHORIZATION_EVENTS : records
    USER_PROFILES ||--o{ CHALLENGE_PUBLICATION_SCHEDULES : approves
    USER_PROFILES o|--o{ CHALLENGE_PUBLICATION_SCHEDULES : authorizes_automation
    USER_PROFILES ||--o{ CHALLENGE_SCHEDULE_AUTHORIZATION_EVENTS : records_actor
    CHALLENGE_PARTICIPANTS ||--o| CHALLENGE_RESPONSE_FINALIZATIONS : finalizes
    CHALLENGE_RESPONSE_HISTORY o|--o| CHALLENGE_RESPONSE_FINALIZATIONS : evidence_for
    CHALLENGES ||--o{ MESSAGE_OUTBOX : creates_intents
    PROVIDER_POLL_ASSOCIATIONS ||--o{ PROVIDER_POLL_CLOSURE_EVIDENCE : confirms
    PROVIDER_POLL_ASSOCIATIONS o|--o{ MESSAGE_OUTBOX : pins_destination
    PROVIDER_POLL_CLOSURE_EVIDENCE ||--o{ MESSAGE_OUTBOX : gates_final_explanation
    CHALLENGE_RESPONSE_FINALIZATIONS o|--o| MESSAGE_OUTBOX : private_intent
    CHALLENGE_RESPONSE_FINALIZATIONS o|--o| POINT_TRANSACTIONS : settled_from
    CHALLENGE_SCORE_SETTLEMENTS ||--|{ POINT_TRANSACTIONS : writes
    CHALLENGES {
        uuid id PK
        smallint poll_duration_minutes
        smallint answer_revision_minutes
        smallint participation_threshold_percent
        smallint participation_evaluation_delay_minutes
        smallint private_explanation_delay_minutes
        smallint early_completion_threshold_percent
        text lifecycle_policy_version
    }
    CHALLENGE_PUBLICATION_SCHEDULES {
        uuid challenge_id PK,FK
        timestamptz scheduled_for
        time local_publication_time
        text time_zone
        smallint missed_publication_grace_minutes
        text status
        integer version
        integer approved_version
        jsonb approved_resource_snapshot
        uuid approved_by_user_profile_id FK
        timestamptz approved_at
        uuid automation_authorized_by_user_profile_id FK
        timestamptz automation_authorized_at
        integer automation_authorized_version
        timestamptz automation_revoked_at
        timestamptz last_checked_at
    }
    CHALLENGE_SCHEDULE_AUTHORIZATION_EVENTS {
        uuid id PK
        uuid challenge_id FK
        integer schedule_version
        text action
        uuid actor_user_profile_id FK
        jsonb approved_resource_snapshot
        timestamptz occurred_at
    }
    CHALLENGE_PARTICIPANTS {
        uuid challenge_id PK,FK
        uuid student_id PK,FK
    }
    CHALLENGE_RESPONSE_FINALIZATIONS {
        uuid id PK
        uuid challenge_id FK
        uuid student_id FK
        timestamptz first_valid_received_at
        timestamptz revision_deadline_at
        text outcome
        uuid final_response_history_id FK
        timestamptz finalized_at
        text lifecycle_policy_version
    }
    PROVIDER_POLL_ASSOCIATIONS {
        uuid id PK
        uuid challenge_id FK
        uuid publication_outbox_id FK
        text provider_poll_id
        text provider_chat_id
    }
    PROVIDER_POLL_CLOSURE_EVIDENCE {
        uuid id PK
        uuid challenge_id FK
        uuid provider_poll_association_id FK
        text evidence_source
        uuid inbound_update_id FK
        uuid close_outbox_id FK
        timestamptz observed_at
    }
    CHALLENGE_RESPONSE_HISTORY {
        uuid id PK
        uuid challenge_id FK
        uuid student_id FK
        timestamptz received_at
        text acceptance_disposition
    }
    MESSAGE_OUTBOX {
        uuid id PK
        uuid challenge_id FK
        text event_type
        uuid student_id FK
        uuid finalization_id FK
        uuid provider_poll_association_id FK
        text idempotency_key UK
    }
    CHALLENGE_SCORE_SETTLEMENTS {
        uuid id PK
        uuid challenge_id UK
        text lifecycle_policy_version_snapshot
    }
    POINT_TRANSACTIONS {
        uuid id PK
        uuid challenge_id FK
        uuid student_id FK
        uuid finalization_id FK
        uuid final_response_history_id FK
        text outcome
        integer points
    }
```

This diagram shows implemented application tables, including DC-53 challenges, DC-55 participant snapshots, the DC-57 outbox, the DC-60 Telegram group mapping, the DC-65 inbound inbox, DC-66 identities, DC-67 original poll association, DC-68 response history, DC-83 finalizations, DC-80 closure evidence and explanation handoff, DC-84 private message intents and DC-86 publication schedules. Other migration references are detailed in [Database Design](04-Database-Design.md).

```mermaid
erDiagram
    AUTH_USERS ||--o| USER_PROFILES : "identity profile"
    USER_PROFILES ||--o{ USER_PROFILE_ROLES : "assigned"
    USER_PROFILES ||--o| STUDENTS : "optional student login"
    ACADEMIC_CLASSES ||--o{ STUDENTS : "grade for"
    USER_PROFILES ||--o{ LEARNING_GROUPS : "owns"
    ACADEMIC_CLASSES o|--o{ LEARNING_GROUPS : "optional grade"
    LEARNING_GROUPS ||--o{ GROUP_MEMBERSHIPS : "has periods"
    STUDENTS ||--o{ GROUP_MEMBERSHIPS : "participates through"
    SUBJECTS ||--o{ TOPICS : "contains"
    TOPICS ||--o{ TOPIC_ACADEMIC_CLASSES : "applies to"
    ACADEMIC_CLASSES ||--o{ TOPIC_ACADEMIC_CLASSES : "covers"
    TOPICS ||--o{ QUESTIONS : "categorizes"
    ACADEMIC_CLASSES ||--o{ QUESTIONS : "retained grade"
    USER_PROFILES o|--o{ QUESTIONS : "authors"
    QUESTIONS ||--o{ QUESTION_OPTIONS : "has choices"
    LEARNING_GROUPS ||--o{ CHALLENGES : "one per local date"
    QUESTIONS ||--o{ CHALLENGES : "immutable approved reference"
    USER_PROFILES ||--o{ CHALLENGES : "created by verified staff"
    CHALLENGES ||--o{ CHALLENGE_PARTICIPANTS : "snapshots on publish"
    STUDENTS ||--o{ CHALLENGE_PARTICIPANTS : "eligible student snapshot"
    CHALLENGES ||--o{ MESSAGE_OUTBOX : "queues provider-neutral event"
    LEARNING_GROUPS ||--o| TELEGRAM_GROUP_MAPPINGS : "proposed external destination"
    USER_PROFILES ||--o{ TELEGRAM_GROUP_MAPPINGS : "admin confirmed"

    AUTH_USERS {
        uuid id PK "Supabase-managed auth.users id"
    }
    USER_PROFILES {
        uuid id PK, FK "Equals auth_users.id"
        varchar display_name
        text account_status
        timestamptz created_at
        timestamptz updated_at
    }
    USER_PROFILE_ROLES {
        uuid profile_id PK, FK
        varchar role PK "admin or teacher"
    }
    STUDENTS {
        uuid id PK
        uuid user_profile_id FK, UK "Nullable; one student per login"
        varchar display_name
        uuid academic_class_id FK
        text status
        timestamptz created_at
        timestamptz updated_at
    }
    ACADEMIC_CLASSES {
        uuid id PK
        smallint grade_level UK
        text description
        text status
        timestamptz created_at
        timestamptz updated_at
    }
    LEARNING_GROUPS {
        uuid id PK
        varchar name
        uuid owner_user_profile_id FK
        uuid academic_class_id FK "Nullable"
        text status
        timestamptz created_at
        timestamptz updated_at
    }
    GROUP_MEMBERSHIPS {
        uuid id PK
        uuid learning_group_id FK, UK "Partial composite UK with student_id when active"
        uuid student_id FK, UK "Partial composite UK with learning_group_id when active"
        text status
        timestamptz joined_at
        timestamptz deactivated_at
        timestamptz created_at
        timestamptz updated_at
    }
    SUBJECTS {
        uuid id PK
        varchar name UK "Unique by lower(name)"
        text description
        text status
        timestamptz created_at
        timestamptz updated_at
    }
    TOPICS {
        uuid id PK
        uuid subject_id FK, UK "Composite UQ with lower(name)"
        varchar name UK "Composite UQ by subject_id and lower(name)"
        text description
        integer display_order
        text status
        timestamptz created_at
        timestamptz updated_at
    }
    TOPIC_ACADEMIC_CLASSES {
        uuid topic_id PK, FK
        uuid academic_class_id PK, FK
    }
    QUESTIONS {
        uuid id PK
        uuid topic_id FK
        uuid academic_class_id FK
        text question_text
        text difficulty
        text explanation
        text status
        uuid created_by_user_profile_id FK "Nullable for seeded content"
        timestamptz created_at
        timestamptz updated_at
    }
    QUESTION_OPTIONS {
        uuid id PK
        uuid question_id FK, UK "Composite UQ with display_order"
        text option_text
        smallint display_order UK "Composite UQ with question_id"
        boolean is_correct "Confidential answer key; at most one per question"
        timestamptz created_at
        timestamptz updated_at
    }
    CHALLENGES {
        uuid id PK
        uuid learning_group_id FK
        uuid question_id FK
        uuid created_by_user_profile_id FK
        date challenge_date "Local date in time_zone; unique with group"
        text time_zone "IANA identifier"
        text status "draft, published, closed, cancelled"
        timestamptz closes_at
        timestamptz published_at
        timestamptz closed_at
        timestamptz created_at
        timestamptz updated_at
    }
    CHALLENGE_PARTICIPANTS {
        uuid challenge_id PK, FK
        uuid student_id PK, FK
        varchar display_name_snapshot
        smallint grade_level_snapshot
        timestamptz snapshot_at
    }
    MESSAGE_OUTBOX {
        uuid id PK
        uuid challenge_id FK
        text event_type
        text idempotency_key UK
        jsonb payload
        text delivery_status
        integer attempt_count
        timestamptz available_at
        timestamptz claimed_at
        timestamptz sent_at
        text provider_reference
        timestamptz created_at
        timestamptz updated_at
    }
    TELEGRAM_GROUP_MAPPINGS {
        uuid id PK "implemented in 0011_telegram_group_mappings"
        uuid learning_group_id FK, UK "one per internal group"
        bigint telegram_chat_id UK "signed 64-bit group/supergroup ID"
        text registration_status "active or inactive"
        uuid registered_by_user_profile_id FK "Admin confirmation"
        timestamptz created_at
        timestamptz updated_at
    }
    MESSAGING_INBOUND_UPDATES {
        uuid id PK
        text provider
        text provider_account_id
        text provider_update_id
        bigint provider_sequence
        integer sequence_epoch
        text event_kind
        jsonb normalized_payload
        bytea rate_limit_subject_digest
        text status
        integer attempt_count
        timestamptz received_at
        timestamptz available_at
        timestamptz claimed_at
        timestamptz lease_expires_at
        uuid claim_token
        timestamptz processed_at
        text last_error_code
    }
```

## Diagram notes

- DC-42 adds a role assignment table alongside the nine DC-34 entities. The Auth FK enforces one account per profile and allows an account to await provisioning. The visual and Mermaid diagrams both include `USER_PROFILE_ROLES`.
- DC-48 implements `SUBJECTS`, `TOPICS`, and the `TOPIC_ACADEMIC_CLASSES` junction table. Each Mathematics seed topic applies to existing grade catalog entries 3, 4, and 5; the migration does not create grade rows.
- DC-50 implements `QUESTIONS` and `QUESTION_OPTIONS`. Each question retains one required academic class independently of topic applicability. Deferred constraint triggers require a valid option set for reviewed, published, and archived questions.
- Optionality is represented on the FK side: a student may have no linked login, a learning group may have no grade, and a question may have no human author when seeded by the system.
- `GROUP_MEMBERSHIPS` is an entity because each row represents a distinct membership period. A partial unique index on active memberships prevents duplicate current group/student links while preserving prior periods.
- The unique key labels on subject/topic names represent functional unique indexes on normalized lowercase values; for topics, the subject ID is part of the index. The `QUESTION_OPTIONS.display_order` unique key is composite with `question_id`.
- The diagram shows the question-option relationship, but draft questions may temporarily have no options. Option writes and status changes lock their question row; a deferred database constraint trigger requires at least two options and exactly one correct option before an in-review/published question transaction commits. `is_correct` is never included in student response schemas.
- `CHALLENGES` is implemented by DC-53, `CHALLENGE_PARTICIPANTS` by DC-55, and `MESSAGE_OUTBOX` by DC-57. The composite participant key makes each student's publication-time eligibility unique. The database requires at least one participant row for publication and prevents participant mutation; the service compares the staged IDs with the full eligible roster. DC-79 adds the `participation_threshold_reached` outbox event, staged from distinct finalized answered participants joined to this immutable snapshot. Its existing group-event uniqueness and idempotency key enforce once-only intent; generic dispatch excludes it until DC-81. Outbox delivery state is independent from challenge lifecycle state, and its opaque provider reference supports later poll closure. DC-60 implements `TELEGRAM_GROUP_MAPPINGS`; restrictive foreign keys and unique internal-group/chat constraints preserve one-to-one mapping. For mixed-grade groups, the selected question's grade limits eligibility to matching active students; snapshots control response eligibility but cannot guarantee provider-level poll visibility restriction.

## Visual ERD

![DC-55 challenge and participant persistence with accepted outbox design](images/daily_challenge_challenge_domain_erd.svg)

[View scalable challenge domain ERD](images/daily_challenge_challenge_domain_erd.svg)

The [original core-domain SVG](images/daily_challenge_core_domain_erd.svg) predates DC-52 and depicts implemented tables only. The challenge SVG distinguishes implemented tables from the proposed Telegram mapping.

The Mermaid diagram below provides an editable representation of the same model.

## DC-64 inbound response architecture overlay

This approved architecture overlay references existing `students`, `user_profiles`, `challenge_participants`, `question_options`, and `message_outbox`. DC-65 implements `messaging_inbound_updates`; DC-66 implements the two identity tables; DC-67 implements `provider_poll_associations`. DC-68 implements current response and append-only history tables in revision `0016_challenge_responses_history`. The response-to-participant relationship uses the exact composite `(challenge_id, student_id)` key, so an ineligible student cannot be represented. The poll association references the original sent publication event, not the current group mapping. Detailed keys, checks, indexes, retention, and RLS are in [Database Design](04-Database-Design.md#dc-64-inbound-response-schema-implemented-through-dc-68) and [ADR-011](decisions/ADR-011-secure-inbound-responses-and-student-identity-linking.md).

![DC-68 inbound response, identity, and poll association tables](images/dc64-inbound-response-erd.svg)

```mermaid
erDiagram
    STUDENTS ||--o{ STUDENT_EXTERNAL_IDENTITIES : "verified provider links"
    STUDENTS ||--o{ STUDENT_IDENTITY_LINK_REQUESTS : "staff authorized link"
    USER_PROFILES ||--o{ STUDENT_IDENTITY_LINK_REQUESTS : "Admin issued"
    STUDENT_IDENTITY_LINK_REQUESTS o|--o| STUDENT_EXTERNAL_IDENTITIES : "consumed by link"
    MESSAGE_OUTBOX ||--o| PROVIDER_POLL_ASSOCIATIONS : "successful publication"
    PROVIDER_POLL_ASSOCIATIONS ||--o{ MESSAGING_INBOUND_UPDATES : "poll lookup"
    CHALLENGE_PARTICIPANTS ||--o| CHALLENGE_RESPONSES : "eligible current response"
    CHALLENGE_PARTICIPANTS ||--o{ CHALLENGE_RESPONSE_HISTORY : "eligible history"
    STUDENT_EXTERNAL_IDENTITIES ||--o{ CHALLENGE_RESPONSE_HISTORY : "verified voter"
    PROVIDER_POLL_ASSOCIATIONS ||--o{ CHALLENGE_RESPONSE_HISTORY : "original poll"
    MESSAGING_INBOUND_UPDATES ||--o| CHALLENGE_RESPONSE_HISTORY : "one accepted event"
    CHALLENGE_RESPONSES ||--o{ CHALLENGE_RESPONSE_HISTORY : "append-only versions"
    QUESTION_OPTIONS ||--o{ CHALLENGE_RESPONSES : "selected option"
    QUESTION_OPTIONS ||--o{ CHALLENGE_RESPONSE_HISTORY : "option at receipt"

    STUDENT_EXTERNAL_IDENTITIES {
        uuid id PK
        uuid student_id FK
        text provider
        text provider_account_id
        text provider_user_id
        text status
        timestamptz verified_at
        timestamptz revoked_at
        uuid revoked_by_user_profile_id FK
    }
    STUDENT_IDENTITY_LINK_REQUESTS {
        uuid id PK
        uuid student_id FK
        text provider
        text provider_account_id
        bytea credential_digest UK
        text status
        uuid issued_by_user_profile_id FK
        timestamptz expires_at
        integer attempt_count
        uuid consumed_identity_id FK
        timestamptz consumed_at
        timestamptz revoked_at
    }
    PROVIDER_POLL_ASSOCIATIONS {
        uuid id PK
        uuid publication_outbox_id FK, UK
        text provider
        text provider_account_id
        text provider_poll_id
        text provider_chat_id
        text provider_message_id
        jsonb option_id_order
        jsonb provider_option_id_map
        timestamptz published_at
    }
    MESSAGING_INBOUND_UPDATES {
        uuid id PK
        text provider
        text provider_account_id
        text provider_update_id
        bigint provider_sequence
        integer sequence_epoch
        text event_kind
        jsonb normalized_payload
        bytea rate_limit_subject_digest
        text status
        integer attempt_count
        timestamptz received_at
        timestamptz available_at
        timestamptz claimed_at
        timestamptz lease_expires_at
        uuid claim_token
        timestamptz processed_at
        text last_error_code
    }
    CHALLENGE_RESPONSES {
        uuid id PK
        uuid challenge_id FK
        uuid student_id FK
        text status
        uuid selected_question_option_id FK
        smallint selected_option_index
        uuid last_inbound_update_id FK
        integer last_sequence_epoch
        bigint last_provider_sequence
        timestamptz received_at
    }
    CHALLENGE_RESPONSE_HISTORY {
        uuid id PK
        uuid challenge_response_id FK
        uuid challenge_id FK
        uuid student_id FK
        uuid inbound_update_id FK
        uuid external_identity_id FK
        uuid provider_poll_association_id FK
        text action
        smallint selected_option_index
        uuid selected_question_option_id FK
        integer sequence_epoch
        bigint provider_sequence
        timestamptz received_at
        timestamptz recorded_at
    }
```

The visual snapshot includes the implemented DC-68 response and history tables alongside identity, inbound, and original poll association tables.

## Accepted scoring and rewards design; DC-72 through DC-74 persistence implemented

The scoring/reward entities and inbox association reference shown here are defined by accepted [ADR-012](decisions/ADR-012-scoring-and-rewards-architecture.md). DC-72 implements `challenge_score_settlements` and `point_transactions` in revision `0017_scoring_ledger`; DC-73 implements the immutable inbox association reference in `0018_inbound_poll_association` and manual settlement; DC-74 implements versioned badge definitions and immutable awards in `0019_badges`. Settlement and award evaluation use the per-account lock before inbox row locking and the group lock before badge eligibility checks. Before association validation, retained minimized provider/account/poll routing evidence is matched conservatively inside `challenge.published_at <= received_at < effective_cutoff`; outside that interval, ordinary historical evidence cannot block the target challenge, while account-level sequence markers remain sticky until reviewed reconciliation. The settlement points back to the original successful poll association and immutable participant snapshot; the ledger retains exact final response/history evidence without duplicating response data.

![Accepted scoring and rewards ERD; settlement, ledger, definitions, and awards implemented by DC-72 through DC-74](images/dc71-scoring-rewards-domain-erd.svg)

[View scalable accepted scoring and rewards design ERD](images/dc71-scoring-rewards-domain-erd.svg)

```mermaid
erDiagram
    CHALLENGES ||--o| CHALLENGE_SCORE_SETTLEMENTS : "one immutable settlement"
    PROVIDER_POLL_ASSOCIATIONS ||--o| CHALLENGE_SCORE_SETTLEMENTS : "original sent poll evidence"
    PROVIDER_POLL_ASSOCIATIONS ||--o{ MESSAGING_INBOUND_UPDATES : "validated immutable relevance reference"
    CHALLENGE_SCORE_SETTLEMENTS ||--|{ POINT_TRANSACTIONS : "one result per snapshot student"
    CHALLENGE_PARTICIPANTS ||--o| POINT_TRANSACTIONS : "composite eligible student FK"
    CHALLENGE_RESPONSES o|--o| POINT_TRANSACTIONS : "final accepted current state"
    CHALLENGE_RESPONSE_HISTORY o|--o| POINT_TRANSACTIONS : "exact final history evidence"
    BADGES ||--o{ STUDENT_BADGES : "versioned definition"
    STUDENTS ||--o{ STUDENT_BADGES : "earned by"
    LEARNING_GROUPS ||--o{ STUDENT_BADGES : "award scope"
    CHALLENGES o|--o{ STUDENT_BADGES : "Daily Star challenge scope"
    CHALLENGE_SCORE_SETTLEMENTS ||--o{ STUDENT_BADGES : "triggering settlement"

    CHALLENGES {
        uuid id PK
        uuid learning_group_id FK
        text status
        timestamptz closes_at
        timestamptz closed_at
    }
    PROVIDER_POLL_ASSOCIATIONS {
        uuid id PK
        uuid publication_outbox_id FK
        text provider_account_id
        text provider_poll_id
    }
    CHALLENGE_PARTICIPANTS {
        uuid challenge_id PK
        uuid student_id PK
    }
    MESSAGING_INBOUND_UPDATES {
        uuid id PK
        text provider
        text provider_account_id
        text status
        uuid provider_poll_association_id FK
        timestamptz received_at
        text last_error_code
    }
    CHALLENGE_RESPONSES {
        uuid id PK
        uuid challenge_id FK
        uuid student_id FK
        text status
        uuid last_inbound_update_id FK
    }
    CHALLENGE_RESPONSE_HISTORY {
        uuid id PK
        uuid challenge_response_id FK
        uuid challenge_id FK
        uuid student_id FK
        uuid selected_question_option_id FK
    }
    STUDENTS {
        uuid id PK
    }
    LEARNING_GROUPS {
        uuid id PK
    }
    CHALLENGE_SCORE_SETTLEMENTS {
        uuid id PK
        uuid challenge_id UK
        uuid provider_poll_association_id FK
        text policy_version
        timestamptz closes_at_snapshot
        timestamptz closed_at_snapshot
        timestamptz effective_cutoff
        integer participant_count
        integer answered_count
        integer correct_count
        uuid settled_by_user_profile_id FK
        timestamptz settled_at
        timestamptz created_at
    }
    POINT_TRANSACTIONS {
        uuid id PK
        uuid settlement_id FK
        uuid challenge_id FK
        uuid student_id FK
        uuid final_response_id FK
        uuid final_response_history_id FK
        text outcome
        integer points
        timestamptz created_at
    }
    BADGES {
        uuid id PK
        text code
        text definition_version
        text display_name
        text award_scope
        timestamptz created_at
    }
    STUDENT_BADGES {
        uuid id PK
        uuid badge_id FK
        text badge_code FK
        text award_scope FK
        uuid student_id FK
        uuid learning_group_id FK
        uuid challenge_id FK
        uuid triggering_settlement_id FK
        timestamptz awarded_at
        timestamptz created_at
    }

```

`point_transactions` has one row for every participant in a settlement, including zero-point outcomes. The participant relationship is the existing composite `(challenge_id, student_id)` key. Badge awards are unique by stable badge code across definition versions: `(badge_code, student_id, challenge_id)` for Daily Star and `(badge_code, student_id, learning_group_id)` for Maths Explorer. Both award paths validate settlement, group, participant, and correct ledger evidence under the learning-group row lock; neither creates points. The accepted inbox-reference design scopes identity-readiness evidence to the original poll/challenge; the relationship does not imply that raw payload or provider-user IDs are retained. Full column constraints, immutable evidence rules, indexes, and access controls are documented in [Database Design](04-Database-Design.md#badges-and-student_badges-implemented-by-dc-74-revision-0019_badges).
