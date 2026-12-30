# ADR-012: Scoring and Rewards Architecture

- Status: **Accepted** - architecture approved; DC-72 persistence and DC-73 inbound coordination and settlement are implemented.
- Date: 2026-12-28
- Product-owner approval date: 28 December 2026 (2026-12-28)
- Depends on: [ADR-005](ADR-005-core-domain-data-model.md), [ADR-009](ADR-009-challenge-lifecycle-and-outbox.md), [ADR-011](ADR-011-secure-inbound-responses-and-student-identity-linking.md), and implemented revision `0016_challenge_responses_history`.
- Jira: DC-71; implementation boundaries are DC-72 through DC-76. The approved poll-association and identity-proof dependency is assigned to DC-73; its Jira acceptance criteria have been updated.

## Context and scope

DC-68 already supplies the authoritative current accepted response, its append-only accepted-change history, the original successful provider poll association, the immutable publication participant snapshot, and a durable inbox with immutable first-receipt times. Scoring must reuse those records. It must not create a second answer/response model, infer correctness from a client or provider payload, or settle on the assumption that `challenge.status = 'closed'` means all eligible inbound work is finished.

This ADR accepts the design of four API-owned tables, a manual settlement operation, and staff-only read models. DC-71 was documentation-only. DC-72 implements `challenge_score_settlements` and `point_transactions` in revision `0017_scoring_ledger`, including their immutable evidence and database access protections. DC-73 implements settlement readiness, service-level evidence validation/scoring, the staff settlement route, the validated inbox association reference in revision `0018_inbound_poll_association`, and concurrency-safe proof/poll processing. DC-74 implements badge definitions and awards in revision `0019_badges`, including settlement-integrated award evaluation and authorized retry reconciliation. DC-75 implements staff-only group leaderboard and student progress reads from committed settlement, ledger, participant-snapshot, and badge-award evidence. No schema migration or student-facing read API was added.

## Approved scoring policy

The first immutable policy version is `scoring-v1`:

- Award 10 points for the final accepted answer when it selects the correct option.
- Award zero for a final incorrect answer, a retracted answer, no accepted answer, or an invalid/ineligible update. A response change replaces the scoring interpretation of the final current state; earlier history rows do not earn points.
- There is no negative marking, speed bonus, difficulty multiplier, or badge bonus.
- Score once, after challenge closure and proof that every potentially relevant eligible pre-cutoff update has reached a safe terminal disposition.
- Store the policy version on the settlement. Settled rows and their ledger entries are immutable. A future policy applies to future settlements and never silently recalculates a settled result.

| Accepted sequence of final states | Settled outcome | Points |
| --- | --- | ---: |
| Correct answer, then changed to incorrect | Incorrect | 0 |
| Incorrect answer, then changed to correct | Correct | 10 |
| Correct answer, then withdrawn | Retracted | 0 |
| No accepted answer by settlement | Unanswered | 0 |
| Invalid or ineligible updates only | Unanswered | 0 |
| Repeated or stale update after a newer accepted state | Newer current state remains authoritative | No extra transaction |

One `point_transactions` row is written for every publication-time participant, including a zero-point outcome. A missing row is an incomplete settlement, not an implicit zero. `answered` is the sum of correct and incorrect outcomes. `retracted` is reported separately and is included in the progress API's `unanswered_count`; counts will state this overlap explicitly.

## Source-of-truth and readiness

### Evidence used for one settlement

Settlement uses all of the following existing evidence:

1. The challenge's one `challenge_published` outbox event must be `sent` and have exactly one original `provider_poll_associations` row. The association must reference that publication and its provider-neutral challenge. If publication delivery, reference decoding, or association consistency is absent, settlement fails closed. The service never constructs an association from an inbox payload or current group mapping.
2. `challenge_participants` is the complete scoring population. Current group membership, current student status, and current roster display names do not replace or shrink that historical snapshot.
3. For each snapshot participant, use only the final `challenge_responses` row and its exact latest accepted history evidence. Derive answer correctness on the server from the immutable published question option. No historical answer other than the final accepted response scores.
4. The effective receipt cutoff is the strict instant `min(challenges.closes_at, challenges.closed_at)`. A response is eligible only when `challenge.published_at <= received_at < effective_cutoff`; equality at the upper cutoff and later receipts are out of scope. Processor time is never the scoring cutoff. ADR-011 identity validity, original-poll resolution, participant, option-map, and sequence-order checks remain authoritative.

Provider identifiers remain private infrastructure evidence. Public/staff response contracts expose neither provider IDs nor raw/minimized inbox payloads.

### Readiness blockers and safe exclusions

A closed challenge may return `settlement_not_ready`. It must not reject, discard, or rewrite an otherwise eligible timely receipt just because someone requested scoring. After the blocking work is processed or reviewed, a staff member retries the manual operation. Define `effective_cutoff = min(challenge.closes_at, challenge.closed_at)`. A row can be relevant only when `challenge.published_at <= received_at < effective_cutoff`.

Under the provider/account coordination lock described below, inspect durable receipt rows. For new rows with a validated immutable `provider_poll_association_id`, relevance is exact association equality with the target challenge's original sent poll. Before association validation, compare the retained minimized `(provider, provider_account_id, poll_id)` with the target's original association; a different poll/account is excluded. If retained routing evidence is incomplete or inconsistent, fail closed only for rows in the target challenge window above and require reviewed disposition; never infer association from mutable group mapping. A relevant pre-cutoff `poll_answer` that is `pending` or `processing` blocks settlement even when `available_at` is in the future or a processor lease is active. A matching pre-cutoff quarantined receipt also blocks. No automatic association invention, quarantine clearing, payload rewrite, or data deletion to unblock scoring is permitted. A terminal accepted answer is reflected by current response/history; a terminal stale update cannot change that state; a definitive terminal rejection contributes no accepted answer and therefore zero.

The account-level sticky `sequence_boundary_ambiguous` / `sequence_boundary_unresolved` condition blocks settlement for that provider account until ADR-011's independent-evidence, reviewed reconciliation resolves it. A new settlement operation does not clear or reinterpret the marker.

Pending or processing `private_identity_start` proofs block when their normalized provider-user ID matches a potentially eligible pre-cutoff poll answer and the proof's own immutable `received_at` is earlier than that answer. Such a proof may establish an identity that was valid at the answer's receipt time even if proof processing is later. A quarantined matching proof also blocks for reviewed disposition. A proof received at/after the answer cannot make that earlier answer eligible. A successfully consumed proof is evaluated using its recorded receipt-time `verified_at`; current identity status is not substituted for ADR-011's receipt-time rule.

Other-account receipts, receipts for a different poll whose successful association is proven, and any receipt at or after the strict cutoff cannot affect this challenge and are excluded. A missing/failed/ambiguous original publication association cannot be excluded and is a blocker.

Terminal `poll_identity_unresolved` alone is not a challenge-relevance signal. Classify records narrowly:

- **Definitively rejected or ineligible:** a proven target association plus zero identities valid at immutable `received_at`, with no matching proof received earlier, is terminally rejected and contributes no accepted answer. Other deterministic failures (such as a receipt at/after the cutoff, a student absent from the frozen participant snapshot, or an invalid option mapping) also do not block. A later proof cannot make a vote eligible retroactively.
- **Potentially eligible, waiting for proof:** a pre-cutoff vote with a matching private-start proof whose immutable `received_at` is earlier must not be terminally rejected while that proof is pending or processing. It blocks settlement until the proof commits or reaches a reviewed terminal disposition. A matching quarantined proof blocks for reviewed disposition. Receipt-time identity checks remain strict; a proof at/after the vote cannot qualify it.
- **Genuinely ambiguous historical evidence:** a relevant quarantined row with unresolved association, incomplete routing, non-unique identity evidence, or inconsistent identity/student recheck remains fail-closed until reviewed disposition. A row with validated association is relevant only to that challenge. Before validation, retained minimized provider/account/poll routing evidence is matched against the target original association; incomplete evidence is conservatively relevant only inside `published_at <= received_at < effective_cutoff`. A legacy terminal identity row with cleared routing is likewise relevant only inside that challenge-specific window. Rows before publication or at/after cutoff cannot block the target. An account's sticky ADR-011 sequence-boundary marker remains account-wide until its existing reviewed reconciliation resolves it.

ADR-011 clears normalized payload and provider-user fields when a terminal row is finalized. **The accepted ADR assigns a narrowly scoped mandatory inbound-processing adjustment to DC-73:** when the original sent poll association is validated, persist its internal association ID immutably on the inbox row; do not add raw provider IDs or option selections. Before finalizing `poll_identity_unresolved`, distinguish zero receipt-valid identities from non-unique or inconsistent identity state. If zero identities exist but a matching private-start proof with an earlier immutable receipt is pending/processing, defer the vote with the existing bounded backoff and retain its minimized payload; if the retry budget expires first, quarantine it with payload retained. If that proof is quarantined, quarantine the vote and retain its minimized payload. Only zero identities with no earlier matching proof may be definitively rejected and cleared. This preserves receipt time and identity-at-receipt rules. Keep non-unique/recheck cases quarantined for reviewed disposition. For new rows, the association ID scopes readiness to the exact challenge. Before association validation, retained minimized routing evidence is used conservatively: exact provider/account/poll match is relevant, a proven different poll/account is excluded, and incomplete evidence is relevant only inside the target's publication-to-cutoff window. Legacy rows whose routing was already cleared use that same challenge-specific window; rows outside it cannot block. Relevant indeterminate rows remain blocked until reviewed disposition. Do not assume automatic retention purging or delete evidence to unblock scoring. DC-73 Jira acceptance criteria have been updated to require this dependency. DC-71 does not implement it or add a general reconciliation system.

### Concurrency, lock order, and atomicity

The accepted manual `POST /settle` transaction uses this order:

1. Make an unlocked, read-only lookup to identify the challenge's original poll association/account keys. Reject a known non-closed lifecycle state. Missing/ambiguous publication evidence fails closed.
2. Sort distinct `(provider, provider_account_id)` values and acquire the existing transaction-scoped `acquire_provider_sequence_lock` for each in that deterministic order. Do not introduce a new lock key or acquire the integration-test advisory lock.
3. Lock matching pre-cutoff inbound rows (including matching private-start proofs) in deterministic `(provider, account, received_at, id)` order and evaluate readiness. A claim that already changed an eligible row to `processing` is visible and blocks. If settlement obtains a row lock while it is still `pending`, readiness blocks and the transaction releases the lock; the processor can then proceed.
4. Follow the challenge domain order: lock the group, then refresh/lock the challenge, then lock/read the immutable participant snapshot, then current response rows in stable student UUID order. Do not take a group/challenge lock and subsequently request an account lock or inbox row.
5. Recheck `closed`, `closed_at`, `closes_at`, group, sent publication, association, participant count, and cutoff under lock. Build one settlement, all per-participant point rows, and eligible badge awards, then commit once.

Receipt intake already takes the same provider/account transaction lock before inserting and samples `received_at` after lock waits immediately before insertion. If intake owns the lock first, settlement waits and then sees the committed row; a timely pending row blocks. If settlement owns it first, intake waits until the settlement transaction ends, then samples receipt time. Since the challenge is already closed, that later sample cannot satisfy the strict pre-`closed_at` cutoff.

The accepted DC-73 processing dependency requires both private-proof processing and poll-answer processing to take this existing per-provider/account transaction advisory lock before locking their claimed inbox row, or use an equivalent ordering proven to serialize both paths. The separately committed claim step must not hold an inbox row lock into processing. With the shared lock first, if proof processing wins, it commits identity with `verified_at` from the proof's immutable `received_at`; poll processing then sees that state and applies the strict receipt-time identity check. If poll processing wins while an earlier matching proof is pending/processing, it defers or quarantines the vote with minimized payload retained and cannot reject it as identity-unresolved. The proof processor then commits (or reaches quarantine), and a later poll attempt re-evaluates under the same lock. Proofs received at/after the vote never qualify. Thus an earlier matching proof completing concurrently cannot turn an otherwise eligible vote into a terminal rejection.

Settlement follows the same provider/account-lock-before-inbox prefix and does not invert it. Response processing then locks student/identity, group, question, challenge, participant, and current response in the established order. Challenge closure takes group then challenge and does not request the provider lock; settlement re-reads the challenge after taking those same domain locks, so a concurrent close is either observed as closed or causes a safe retry. Multiple provider accounts are locked in sorted order to avoid cross-account deadlocks.

The readiness check, settlement row, one ledger row per participant, and eventual badge evaluation commit atomically. A failed insert, constraint, or badge calculation rolls the transaction back completely. Before settlement, a sanitized not-ready response exposes no student, poll, provider ID, payload, or answer key. A unique challenge settlement and unique per-settlement participant ledger row make retries/concurrent requests idempotent. Once committed, retries return the existing policy version and result without recomputing or rewriting it. In DC-74, a retry may idempotently reconcile missing badge rows for that one already-settled result; it must not rescore or bulk-backfill historical challenges. Initial badge evaluation runs while the settlement transaction holds the learning-group row lock. A separate reconciliation acquires the same group row lock before checking eligibility and inserting awards; multi-group operations lock group UUIDs in sorted order. Stable-code unique indexes remain the final cross-version race guard.

The service does not need to wait for provider-side `challenge_closed` message delivery. The database `closed_at` and strict receipt cutoff control scoring; later provider receipts cannot become eligible. At the time of this ADR, settlement was manual-only. Accepted ADR-014 supersedes that operating-mode restriction: automatic settlement is allowed only for a challenge with a current, explicitly authorized human grant and complete validated evidence. The internal authorization path is not implemented; existing manual settlement remains supported.

## Accepted API-owned data model (implementation status by entity)

All four entities are accepted design. DC-72 implements the two persistence tables described below; DC-74 implements badge definitions and awards. Use UUID primary keys generated by PostgreSQL, timezone-aware timestamps, named constraints, `ON UPDATE RESTRICT`, and restrictive historical foreign keys. Enable RLS on each table, create no browser policies, and revoke direct `PUBLIC`, `anon`, and `authenticated` privileges. FastAPI performs trusted reads/writes after role/resource checks.

### `challenge_score_settlements` (implemented by DC-72, revision 0017)

One immutable successful settlement per closed challenge. Row existence means settled; no mutable `pending`/`processing` status is needed.

| Column | Type | Null | Purpose / rule |
| --- | --- | --- | --- |
| `id` | `uuid` | No | PK, `gen_random_uuid()` |
| `challenge_id` | `uuid` | No | FK to `challenges(id)` `ON DELETE RESTRICT`; unique, also unique with `id` for ledger composite FK |
| `provider_poll_association_id` | `uuid` | No | FK to the original successful `provider_poll_associations(id)` `ON DELETE RESTRICT`; service verifies its sent publication belongs to `challenge_id` |
| `policy_version` | `text` | No | Nonblank immutable value, initially `scoring-v1` |
| `closes_at_snapshot` | `timestamptz` | No | Configured deadline captured at settlement |
| `closed_at_snapshot` | `timestamptz` | No | Actual database close instant; must be non-null |
| `effective_cutoff` | `timestamptz` | No | Must equal `LEAST(closes_at_snapshot, closed_at_snapshot)` |
| `participant_count` | `integer` | No | Snapshot count, positive |
| `answered_count` | `integer` | No | Correct + incorrect; `0 <= answered_count <= participant_count` |
| `correct_count` | `integer` | No | Correct settled outcomes; `0 <= correct_count <= answered_count` |
| `settled_by_user_profile_id` | `uuid` | No | FK to `user_profiles(id)` `ON DELETE RESTRICT`; verified staff actor |
| `settled_at` / `created_at` | `timestamptz` | No | Database settlement and row creation audit times |

Named constraints: `pk_challenge_score_settlements`, `uq_challenge_score_settlements_challenge`, `uq_challenge_score_settlements_id_challenge`, `fk_challenge_score_settlements_challenge`, `fk_challenge_score_settlements_poll_association`, `fk_challenge_score_settlements_actor`, and checks for nonblank policy, cutoff equality, positive participant count, and consistent counts. The unique challenge index enforces one settlement. Add an index on `provider_poll_association_id` for restrictive FK checks. No update/delete route or application mutation is allowed; a database guard should reject updates/deletes for the API principal.

### `point_transactions` (implemented by DC-72, revision 0017)

Append-only scoring ledger. Exactly one row per participant for each settlement, even for zero points.

| Column | Type | Null | Purpose / rule |
| --- | --- | --- | --- |
| `id` | `uuid` | No | PK, `gen_random_uuid()` |
| `settlement_id` | `uuid` | No | FK `(settlement_id, challenge_id)` to settlement `(id, challenge_id)` `ON DELETE RESTRICT` |
| `challenge_id` / `student_id` | `uuid` | No | Composite FK to `challenge_participants(challenge_id, student_id)` `ON DELETE RESTRICT` |
| `final_response_id` | `uuid` | Yes | FK `(id, challenge_id, student_id)` to `challenge_responses`; null only for no accepted current response |
| `final_response_history_id` | `uuid` | Yes | FK to the exact final accepted `challenge_response_history(id)` `ON DELETE RESTRICT`; service checks it matches the response's last accepted inbound update |
| `outcome` | `text` | No | `correct`, `incorrect`, `retracted`, or `unanswered` |
| `points` | `integer` | No | Nonnegative immutable value; under `scoring-v1`, correct=10 and all other outcomes=0 |
| `created_at` | `timestamptz` | No | Audit time |

Named constraints: `pk_point_transactions`, `uq_point_transactions_settlement_student`, `fk_point_transactions_settlement_challenge`, `fk_point_transactions_participant`, `fk_point_transactions_final_response`, `fk_point_transactions_final_history`, and `ck_point_transactions_outcome_evidence`. The check requires response and history evidence for correct/incorrect/retracted outcomes; `unanswered` requires both references null; all points are nonnegative. The service verifies that the current response, exact latest history row, outcome, and correctness agree before insert. Do not add a mutable student balance. Useful indexes are `(student_id, settlement_id)` for all-time progress and `(challenge_id, student_id)` for participant evidence; the unique settlement/student key already supports per-settlement lookup. Updates/deletes are rejected by database guard and application policy.

### `badges` (accepted design; not implemented)

Versioned, immutable badge definitions. Rule implementation remains in trusted scoring/reward service code; a row does not contain executable policy text.

| Column | Type | Null | Purpose / rule |
| --- | --- | --- | --- |
| `id` | `uuid` | No | PK, `gen_random_uuid()` |
| `code` | `text` | No | Stable code: `daily_star` or `maths_explorer` |
| `definition_version` | `text` | No | Nonblank immutable rule/version label |
| `display_name` | `text` | No | Staff-facing label |
| `award_scope` | `text` | No | `challenge` or `learning_group` |
| `created_at` | `timestamptz` | No | Audit time |

Named constraints: `pk_badges`, `uq_badges_code_version`, `uq_badges_id_code_scope (id, code, award_scope)`, and checks mapping `daily_star` only to `challenge` and `maths_explorer` only to `learning_group`. Seed the two approved definitions idempotently with insert-if-absent plus exact-definition verification; never update an existing definition or existing award during a seed. A policy change creates a new definition version. Restrict deletion; do not mutate awarded definitions.

### `student_badges` (accepted design; not implemented)

Immutable badge award evidence. `daily_star` is repeatable per correctly answered settled challenge; `maths_explorer` is one-time per student/group after five distinct correct settled challenges. Awards add no points.

| Column | Type | Null | Purpose / rule |
| --- | --- | --- | --- |
| `id` | `uuid` | No | PK, `gen_random_uuid()` |
| `badge_id` | `uuid` | No | Part of restrictive composite FK to exact versioned definition |
| `badge_code` | `text` | No | Immutable stable code snapshot (`daily_star` or `maths_explorer`) |
| `award_scope` | `text` | No | Snapshot constrained to its badge definition's scope |
| `student_id` | `uuid` | No | FK to `students(id)` `ON DELETE RESTRICT` |
| `learning_group_id` | `uuid` | No | FK to `learning_groups(id)` `ON DELETE RESTRICT` |
| `challenge_id` | `uuid` | Yes | Challenge-scoped Daily Star only; composite participant FK with student |
| `triggering_settlement_id` | `uuid` | No | FK to settlement; for a challenge award, composite FK with challenge to the matching settlement |
| `awarded_at` / `created_at` | `timestamptz` | No | Award and audit timestamps |

Named constraints: `pk_student_badges`, `fk_student_badges_definition_code_scope` referencing unique `(id, code, award_scope)` on `badges`, `fk_student_badges_student`, `fk_student_badges_group`, `fk_student_badges_participant`, `fk_student_badges_settlement`, `fk_student_badges_challenge_settlement`, and `ck_student_badges_scope_shape`. The scope/code check maps `daily_star` only to `challenge` and `maths_explorer` only to `learning_group`. Scope check: `challenge` requires a challenge ID; `learning_group` requires a null challenge ID; group, student, badge definition, stable code, scope, and triggering settlement are always present. Use partial unique indexes across definition versions: `uq_student_badges_challenge_award (badge_code, student_id, challenge_id) WHERE award_scope='challenge'` and `uq_student_badges_group_award (badge_code, student_id, learning_group_id) WHERE award_scope='learning_group'`. Index `(student_id, learning_group_id, awarded_at)` for staff progress. All FKs are restrictive; awards are append-only and cannot be deleted or rewritten by application roles.

Before either first award evaluation or reconciliation, validate that the triggering settlement belongs to a closed challenge in the stored `learning_group_id`, the student is in that challenge's immutable participant snapshot, and the ledger row for `(settlement, challenge, student)` is `correct` with 10 points. A Daily Star must reference that same challenge/settlement and group. A Maths Explorer must be supported by at least five distinct correct settled challenge ledger rows for that student in that group; its triggering settlement must be one of them. Recheck eligibility under the group lock, not from caller-supplied or cached counts.

### Totals, constraints, and privilege summary

Leaderboard and progress totals are `SUM(point_transactions.points)` over ledger rows joined to committed settlements for the requested group's challenges. Never maintain `students.total_points` or another mutable aggregate. Zero-point transactions are first-class evidence; no transaction row is an integrity/readiness error. Settlement rows, ledger rows, and badge definitions/awards are immutable. Historical FK references use `ON DELETE RESTRICT`; no cascade purge is proposed. All four tables enable RLS, have no browser policies, and revoke direct `PUBLIC`, `anon`, and `authenticated` privileges. API authorization remains mandatory even with RLS.

## Leaderboard, progress, and badge calculations

The all-time group eligible population is the distinct union of `challenge_participants.student_id` for challenges in that group that have a committed settlement. Do not join current `group_memberships` to decide historical eligibility. A student whose settled ledger rows are all zero still appears. A group with no settlements has an empty eligible population.

For each eligible student, total points are the sum of all settlement ledger rows for that group. Rank with competition `RANK() OVER (ORDER BY total_points DESC)`: equal point totals receive equal rank and later ranks contain gaps. For display only, order rows by rank, case-insensitive display-name snapshot and student UUID; that secondary order never changes rank. Prefer the most recent immutable participant `display_name_snapshot` for display, with student UUID as the deterministic final order. The API can expose the minimum currently authorized display label; it must not use current membership as eligibility.

Each settled participant outcome is one of correct, incorrect, retracted, or unanswered. `no_response_count` means no accepted current response, including missing, invalid, or ineligible updates. In progress aggregates, `answered_count = correct_count + incorrect_count`; `unanswered_count = retracted_count + no_response_count` (so retracted is a disclosed subset and these aggregate fields are intentionally not mutually exclusive). `settled_challenges_count` is the denominator for `answer_rate = answered / settled_challenges`; it includes withdrawn/no-response outcomes. `correctness_rate = correct / answered` and is `null` when `answered_count = 0`. `answer_rate` is `null` when there are no settled participant challenges. Percentages are numeric percentages rounded to one decimal place; do not manufacture 0% where the denominator is zero. Badge counts are scoped to the requested group and derived from immutable `student_badges`. Unsettled challenges contribute neither eligibility nor totals, counts, percentages, nor awards.

Example after two settled challenges, each with the same four-snapshot participants:

| Student | Final outcomes | Points | Answer rate | Correctness rate | Competition rank |
| --- | --- | ---: | ---: | ---: | ---: |
| Asha | correct, correct | 20 | 100% | 100% | 1 |
| Bina | correct, incorrect | 10 | 100% | 50% | 2 |
| Charu | correct, then withdrawn | 10 | 50% | 100% | 2 |
| Dev | missing, invalid/ineligible only | 0 | 0% | null | 4 |

In this example, Asha has two Daily Stars and no Maths Explorer yet. Bina has one Daily Star. Charu has one Daily Star; the withdrawn challenge receives no Daily Star. Dev has no award. When a student reaches five distinct correct settled challenges in the same group, Maths Explorer is awarded once. A correct answer changed to incorrect earns zero for that challenge; incorrect changed to correct earns 10 once; duplicate/stale delivery does not create another transaction or badge.

## Accepted API contracts and authorization (settlement and DC-75 reads implemented)

The settlement contract below is registered in FastAPI/OpenAPI by DC-73. DC-75 registers the accepted leaderboard and progress contracts as read-only staff routes.

### `POST /api/v1/challenges/{challenge_id}/settle`

Manual operation with an empty body. The server derives actor, correctness, policy, participants, and points. Only an active Admin or active Teacher who owns the challenge's group may invoke it. First success returns `201 Created`; an idempotent retry returns `200 OK` with the existing settlement. Example response:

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

Do not return answer keys, selected options, provider IDs, raw inbox data, or pre-settlement outcome details. A closed but unready challenge returns sanitized `409 settlement_not_ready`; draft/published/cancelled lifecycle states return sanitized `409 challenge_not_settleable`. Missing challenge uses `404`; inactive/missing role uses `403`; database failure uses sanitized `503`. A retry never accepts points or correctness in its request.

### `GET /api/v1/groups/{group_id}/leaderboard`

Implemented as an all-time staff-only view of committed settlements in one group; no monthly filter, public access, or student-facing route. DC-75 returns the complete population without pagination. Return `learning_group_id`, `as_of`, and entries with `student_id`, authorized display label, `total_points`, competition `rank`, and per-code badge counts. Students are drawn from settled participant snapshots, including zero-point students; no settlements means an empty entries array. Display ordering is rank then case-insensitive display label and student UUID, not a scoring tiebreaker. Ranks are calculated over the complete group population.

### `GET /api/v1/groups/{group_id}/students/{student_id}/progress`

Implemented as an all-time staff-only group-scoped summary. Return only the group and student IDs, the latest authorized participant display-name snapshot, `settled_challenges_count`, `answered_count`, `correct_count`, `incorrect_count`, `retracted_count`, `no_response_count`, `unanswered_count`, `answer_rate`, `correctness_rate`, `total_points`, and badge counts by approved code. `unanswered_count` includes retracted and no-response outcomes; `retracted_count` is a subset. Percentages are rounded to one decimal place and are null when their denominator is zero. A student not present in any settled challenge snapshot is not eligible for this historical summary and receives a sanitized not-found result. Do not include selected options, answer correctness per question before settlement, provider identifiers, or unrelated groups/students.

For all three endpoints, derive identity only from verified Supabase JWT `sub`, require active profile and stored application role, and query resource ownership on the server. Admins may access all groups; Teachers may access and settle only owned groups. Never trust body/query actor, role, correctness, points, totals, badge counts, or membership claims. Do not disclose pending blockers' identities or event details. There is no public or student-facing leaderboard in Sprint 7.

## Story boundaries, consequences, and unresolved design risk

- **DC-72** implements the reviewed settlement/ledger schema, metadata, migration, immutability, and database tests.
- **DC-73** implements readiness, manual transaction-scoped settlement, authorization, idempotency, the POST contract, and the approved poll-association and identity-proof processing dependency. Both processors preserve lock ordering and fail closed as specified here. DC-73 Jira acceptance criteria were updated to include this dependency.
- **DC-74** implements versioned badge definitions/awards and idempotent per-settlement evaluation; no extra badges or bonus points.
- **DC-75** implements only staff group leaderboard and progress reads with these historical population, rank, and percentage semantics.
- **DC-76** validates the integrated response → settlement → ledger/badge → staff-read path with guarded synthetic PostgreSQL fixtures. Its composite regression checks final correct, incorrect, changed, withdrawn and unanswered outcomes; a timely unresolved receipt processed after closure; exact participant ledger evidence; the Maths Explorer milestone; idempotent settlement; and group-scoped leaderboard/progress HTTP responses. The Story reuses DC-72–75 focused coverage for cross-owner denial, strict cutoff and sticky sequence guards, independent-transaction concurrency, atomic rollback, badge isolation, and consistent read snapshots. Actual test counts and commands are recorded in the Unreleased changelog and Draft PR. The composite fixture is rollback-isolated; the earlier DC-75 independent-transaction snapshot fixture remains retained in the dedicated local database because append-only protections are preserved. Leaderboard pagination remains outside the current POC requirement. Live inbound Telegram validation has not been performed and automated results do not establish production readiness; DC-70 remains the mandatory live pre-pilot gate.

DC-73 implemented the narrowly scoped association-reference and concurrency-safe proof-processing adjustment described above. Readiness uses the accepted challenge-specific boundary `challenge.published_at <= received_at < effective_cutoff`; outside it, historical rows cannot block that challenge. No automatic purge or deletion to unblock scoring is assumed. The implementation preserves ADR-011 receipt-time identity, reviewed sequence reconciliation, payload minimization, privacy, and immutability policies. Live inbound validation remains deferred to DC-70, the mandatory pre-pilot gate.

## DC-77 proposed settlement-readiness extension

For the future timed-revision lifecycle, retain accepted `scoring-v1`: 10 points for a correct frozen final answer and zero otherwise. **Accepted ADR-013** adds readiness requirements that every publication-snapshot participant has an immutable terminal finalization and all potentially relevant receipt/identity/sequence evidence is definitively resolved before settlement or badge evaluation. Settled evidence remains immutable; no retroactive rescoring or history rewrite is proposed. Final group explanation handoff also waits for confirmed closure of the original provider poll; this provider-delivery prerequisite is distinct from database closure. These additions are a proposed compatibility layer and do not change DC-72–76 implementation or authorize schema changes until the planned implementation stories are reviewed.

For `participation-v1`, consume `challenge_response_finalizations` as the sole response authority. Validate one terminal row for every immutable snapshot participant and its exact final history FK. Derive answer correctness from that history's option and the immutable question; do not require the mutable `challenge_responses` row to match. Persist the existing `final_response_id` and `final_response_history_id` ledger evidence from that frozen result, plus a nullable finalization reference for policy-version compatibility. Map withdrawn to the existing `retracted` zero-point ledger outcome and unanswered to `unanswered`; answered yields correct/10 or incorrect/0. For legacy policy rows, retain existing current-response/history readiness. Provider closure evidence is not a settlement prerequisite: it gates the required final group explanation handoff only.

Correct-answer congratulations and any actually earned badge(s) may be sent privately once after settlement under ADR-013; this does not alter award timing, criteria, scoring or ledger and is not a generalized reward notification system.
