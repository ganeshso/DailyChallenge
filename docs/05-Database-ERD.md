# Core Domain Database ERD

This diagram shows implemented application tables, including DC-53 challenges, DC-55 participant snapshots, and the DC-57 outbox, alongside the proposed DC-58 Telegram group mapping. `CHALLENGES` is implemented in revision `0007_challenges`; `CHALLENGE_PARTICIPANTS` in `0008_challenge_participants`; `MESSAGE_OUTBOX` in `0009_message_outbox` with provider-reference checks in `0010_outbox_refs`. `TELEGRAM_GROUP_MAPPINGS` is proposed only and has no model or migration. `auth_users` represents the externally managed Supabase `auth.users` table. Column types and constraints are detailed in [Database Design](04-Database-Design.md).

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
        uuid id PK "proposed; no migration"
        uuid learning_group_id FK, UK "one per internal group"
        bigint telegram_chat_id UK "signed 64-bit group/supergroup ID"
        text registration_status "active or inactive"
        uuid registered_by_user_profile_id FK "Admin confirmation"
        timestamptz created_at
        timestamptz updated_at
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
- `CHALLENGES` is implemented by DC-53, `CHALLENGE_PARTICIPANTS` by DC-55, and `MESSAGE_OUTBOX` by DC-57. The composite participant key makes each student's publication-time eligibility unique. The database requires at least one participant row for publication and prevents participant mutation; the service compares the staged IDs with the full eligible roster. Outbox delivery state is independent from challenge lifecycle state, and its opaque provider reference supports later poll closure. `TELEGRAM_GROUP_MAPPINGS` is a proposed DC-58 design only; its foreign keys and uniqueness preserve one-to-one internal/external mapping. For mixed-grade groups, the selected question's grade limits eligibility to matching active students; snapshots control response eligibility but cannot guarantee provider-level poll visibility restriction.

## Visual ERD

![DC-55 challenge and participant persistence with accepted outbox design](images/daily_challenge_challenge_domain_erd.svg)

[View scalable challenge domain ERD](images/daily_challenge_challenge_domain_erd.svg)

The [original core-domain SVG](images/daily_challenge_core_domain_erd.svg) predates DC-52 and depicts implemented tables only. The challenge SVG distinguishes implemented tables from the proposed Telegram mapping.

The Mermaid diagram below provides an editable representation of the same model.
