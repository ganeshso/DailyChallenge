# ADR-013: Participation, Answer Finalization, and Explanation Lifecycle

- Status: **Proposed**; requires independent technical review and design acceptance before implementation.
- Date: 2026-12-29
- Scope: Design only for DC-77. No application behavior, schema migration, or provider interaction is implemented by this ADR.
- Depends on: [ADR-009](ADR-009-challenge-lifecycle-and-outbox.md), [ADR-010](ADR-010-telegram-integration-and-external-identity-mapping.md), [ADR-011](ADR-011-secure-inbound-responses-and-student-identity-linking.md), [ADR-012](ADR-012-scoring-and-rewards-architecture.md), and DC-52–76.

## Context and status vocabulary

DC-77 records approved product policy and proposes the smallest design extension needed to finalize individual responses, count participation from immutable outcomes, and make explanation delivery safe. ADR-009/010/011/012 and the cited DC stories describe implemented functionality where stated; this ADR's lifecycle additions remain **proposed** until independent review and technical design acceptance. DC-70 remains the mandatory live pre-pilot gate. This document does not authorize implementation.

## Approved product decisions

### Challenge and poll timing

- One daily challenge remains manually published. The poll duration defaults to 240 minutes and is independently configurable. The recommended publication window is 5–9 PM `Asia/Kolkata`; this is guidance, not an enforced scheduler or a restriction on manual publication.
- The publication-time configuration snapshot determines the provider poll duration and internal `closes_at`. The default may therefore cross local midnight. Replace ADR-009's same-local-day deadline constraint for newly configured challenges with a positive duration bounded by the approved configuration validation. Preserve the challenge's local `challenge_date` and timezone for uniqueness and reporting; do not derive them again from the cutoff.
- Poll text/description must clearly say that a student's answer can be revised for five minutes after their first accepted valid answer, subject to the challenge closing sooner, and that the latest valid answer in that window is used. The shared Telegram poll may remain editable after an individual student's scoring window ends.
- No automatic scheduler is introduced in Sprint 8. General-purpose scheduling is deferred to DC-12. Manual publication, finalization, reconciliation, and dispatch remain available.

### Answer revision and immutable finalization

- Revision duration defaults to five minutes and is independently configurable. For each eligible participant, the first accepted valid answer receipt establishes `revision_deadline_at = min(first_valid_received_at + revision_duration, effective_cutoff)`.
- `effective_cutoff = min(challenge.closes_at, challenge.closed_at)` when the challenge has closed, otherwise `challenge.closes_at`. A receipt is timely only when `received_at < effective_cutoff`; equality is late. A valid accepted answer can revise the answer only when `received_at < revision_deadline_at`; equality is outside the window. A withdrawal is a valid ordered response event but never restarts the timer. Late revisions never affect the frozen result or scoring.
- The latest valid response event in the window, according to confirmed provider sequence order, determines the frozen final answer. If its terminal event is a withdrawal, finalize `withdrawn`; if there was no accepted answer/withdrawal, finalize `unanswered`. Invalid, ineligible, duplicate, and stale events do not alter current response state.
- Receipt time is the durable server receipt sample already defined in ADR-011, not an asserted Telegram vote time. Delayed processing does not make a timely event late. Do not finalize while any potentially relevant timely evidence is pending, processing, quarantined, or otherwise indeterminate.
- The first-valid-receipt anchor is the earliest durable `received_at` among valid answer events that survive identity, eligibility, option, and provider-sequence validation. Processing order is not receipt order: a later-processed event with an earlier receipt sample may move the anchor earlier while unresolved, which can only shorten the deadline. Any pending candidate that could change the earliest valid receipt or the final ordered response holds finalization. The latest eligible answer/withdrawal is selected using the confirmed provider sequence in the account epoch; sequence ambiguity remains sticky under ADR-011 until reviewed reconciliation. Never guess from processor arrival order or local idleness.

### Participation, explanations, scoring

- Participation is distinct finalized `answered` outcomes among the immutable publication-time eligible snapshot. It counts neither raw vote updates nor correctness. Default threshold is 60%; required responses are `ceil(snapshot_count * threshold_percent / 100)`.
- Create at most one group encouragement intent when finalized answered participation first reaches the threshold. Its content must not contain the answer, a revealing hint, or solution. If closure happens while encouragement is pending, retain its intent and preserve group-message order: send an unattempted encouragement before the final explanation if its threshold event remains valid. An attempted/unknown encouragement outcome blocks the final explanation until reconciled; an operator may explicitly suppress an intent confirmed not delivered. The final explanation remains required after that disposition. Withdrawal after threshold does not retract an already-created historical threshold event.
- After an incorrect answer is durably finalized, create one private explanation intent for that student/challenge. Never create it before finalization. Correct, unanswered, withdrawn, invalid, and ineligible outcomes do not trigger it.
- After confirmed closure of the original Telegram poll, create the complete group explanation intent regardless of participation. Confirmed closure means the original poll is known closed by provider confirmation or authoritative provider auto-close evidence reconciled to the original association. Never treat database closure alone or an ambiguous `stopPoll` outcome as provider closure.
- Preserve ADR-012's `scoring-v1`: 10 points for a correct frozen final answer and zero otherwise. Settle points and evaluate badges only after challenge closure and complete relevant response processing/finalization. Settled evidence is immutable; no retroactive rescoring or rewriting history.

## Proposed configuration and compatibility

Configuration is per challenge, authored only by an active Admin or an active Teacher authorized for the challenge's group. Proposed independently validated fields are `poll_duration_minutes`, `answer_revision_minutes`, and `participation_threshold_percent`; recommended bounds are poll 1–600 minutes, revision 1–60 minutes, and threshold 1–100 percent. Reviewers must accept or replace these bounds before implementation. Defaults are 240, 5, and 60. Draft edits validate the values; publication freezes them in the challenge row and computes `closes_at` from the actual `published_at`. Subsequent configuration changes cannot alter a published snapshot or an existing deadline.

Persist a `lifecycle_policy_version` (proposed value `participation-v1`) with the published configuration. For legacy published/closed challenges, do not infer a revision period or participation policy from current defaults. Treat their existing cutoff and response/scoring semantics as legacy; do not emit new explanation events for those challenges unless an explicit reviewed backfill policy is approved. Existing `scoring-v1` remains the scoring version and stays compatible with zero-point rows. No migration/backfill is authorized by this design ADR.

## Proposed additive data model

The minimal proposal is:

1. Add the three configuration snapshot fields and `lifecycle_policy_version` to `challenges`; retain `published_at`, `closes_at`, and `closed_at`.
2. Add one API-owned `challenge_response_finalizations` row per `(challenge_id, student_id)`, keyed to the existing composite participant key. Fields: `first_valid_received_at`, `revision_deadline_at`, `finalized_at`, `outcome` (`answered`, `withdrawn`, `unanswered`), nullable `final_response_history_id`, and a lifecycle policy version. The row is mutable only while unresolved; the final transition is immutable and guarded by a database trigger. An unanswered result has no history reference. An answered result references the exact final `challenge_response_history` evidence; a withdrawn result references the final withdrawal history evidence. No selected-option or correctness field is duplicated.
3. Reuse the existing append-only `challenge_response_history`, current `challenge_responses`, immutable participant snapshot, inbox, poll association, settlement, and outbox. Do not add a scheduler, delivery table, or provider-specific columns.

The finalization relation is one-to-one with `challenge_participants`; RLS is enabled, browser policies are absent, and direct browser-role grants are revoked. Its final row is retained as settlement evidence and uses restrictive foreign keys. Proposed indexes cover due unresolved finalizations by challenge/deadline and outcome counts by challenge. The [proposed ERD overlay](../05-Database-ERD.md#dc-77-proposed-participation-and-finalization-design) is illustrative, not an implemented schema.

## Receipt ordering and finalization algorithm

The response service continues to use the ADR-011 order and transaction boundaries. It takes the existing per-account sequence coordination lock before inbox row locks, then student, identity, group, question/challenge, participant/current response, and finalization state in the established compatible order. Do not introduce a participant-before-challenge lock order or lock an outbox row while holding provider/network work.

For each candidate finalization:

1. Require challenge closure or a reached deadline and calculate the effective cutoff. Only receipts in `[published_at, effective_cutoff)` can affect the result.
2. Prove all relevant inbox evidence has reached a definitive terminal disposition. Pending earlier identity proofs that could validate a timely vote, pending/processing receipts, and relevant quarantined or ambiguous evidence block finalization. Existing DC-73 relevance rules remain authoritative; sequence-boundary ambiguity stays sticky until reviewed reconciliation.
3. Derive the first valid receipt and latest valid ordered event from immutable response-history/inbox evidence. Resolve delayed timely receipts before freezing. If an event can change the earliest valid receipt or final ordering, defer. Receipt equality at either cutoff is excluded. Never use database processing order to break an unresolved sequence tie.
4. Atomically insert/update the unresolved finalization into its immutable terminal outcome and add eligible outbox intents. A unique participant key and deterministic idempotency keys prevent duplicate finalization and dispatch intents. Transaction failure writes none of the terminal transition or dependent intents.
5. Settlement readiness requires database challenge closure, every publication-snapshot participant finalized, all potentially relevant inbound evidence resolved, and integrity of the original association and final history references. It does not wait for group-message delivery. The separate final group explanation handoff requires confirmed original provider poll closure and complete relevant finalization. Scoring itself remains provider-independent and follows ADR-012.

Manual processing may finalize immediately once the above proof is available. It cannot guarantee delivery exactly at five minutes; no timer worker or exact delivery SLA is proposed.

## Provider-neutral outbox intents and delivery safety

Use the existing transactional outbox with three provider-neutral intent kinds:

| Intent | Creation condition | Destination/payload boundary |
|---|---|---|
| `participation_threshold_reached` | First transaction that proves finalized answered count reaches the frozen threshold | Logical challenge/group IDs and pre-approved non-revealing text; no correctness or answer data |
| `private_incorrect_explanation` | Incorrect finalization transaction | Logical challenge/student IDs and approved explanation content; no Telegram IDs or username |
| `final_group_explanation` | Transaction that records confirmed original poll closure and complete relevant finalization readiness | Logical challenge/group/question IDs and complete approved explanation; no fabricated close result |

One unique idempotency key per challenge/event for group intents and per challenge/student/event for private intents. Provider adapters resolve destinations after a short claim transaction. Group delivery requires the current approved group mapping captured using group → mapping → outbox order. Private delivery requires the original verified student identity and original bot account, with active/revocation state rechecked immediately before dispatch; take account → student → identity (and then group/challenge/outbox only when required) according to the approved shared order. Never route by username or fall back to a group message. If identity is revoked, missing, blocked, mismatched, or ambiguous, suppress/hold and expose only a sanitized operator disposition.

Keep provider calls outside transactions. Confirmed temporary failures may retry at most five times with bounded backoff (proposed delays: 1, 5, 15, and 60 minutes before subsequent attempts; after the fifth confirmed temporary failure, require operator disposition). Permanent failures stop. Unknown outcomes are not blindly retried because a message may already have been delivered; reconcile against provider evidence or an operator decision before retry/suppress. Existing outbox state and unique keys provide idempotent intent creation, not exactly-once external delivery. Do not disclose which student caused an unresolved state in group or student-facing APIs.

Private delivery is not confidential after receipt: a student can show or forward the explanation. Telegram regular poll voter identity/selection visibility must be disclosed; this design does not claim to prevent peer sharing or cheating.

## Provider closure and cutoff alignment

At publication, the internal deadline and provider poll duration are derived from the same frozen duration and actual `published_at`. Provider auto-close may be used only if the selected adapter contract can set and later verify the exact supported duration. Otherwise manual one-shot closure calls `stopPoll` against the persisted original poll association. A confirmed early close records the database `closed_at`; a provider auto-close discovered later is reconciled against the original association and recorded without inventing a successful close response. If provider closure is ambiguous, block the final group explanation and settlement until operator reconciliation. Database close and provider close remain distinct facts.

For delayed outbox publication, the proposed source of truth is the database publication instant: freeze an absolute provider `close_date` equal to `challenges.closes_at`, and use that same instant for the internal cutoff. A dispatch delay therefore shortens the visible poll window but cannot extend answer eligibility beyond provider closure. If fewer than five seconds remain (or the deadline has passed), do not call `sendPoll`; leave publication failed/held for operator disposition rather than sending a poll with a fabricated or divergent deadline. This edge behavior is an approval question because Telegram requires `close_date` to be at least five seconds and at most 2,628,000 seconds in the future; `open_period` has the same range and cannot be supplied together with `close_date`. The proposed app-level 600-minute maximum is below the provider maximum. See the official [Telegram Bot API `sendPoll` parameters](https://core.telegram.org/bots/api#sendpoll). Poll auto-close remains provider evidence; it is not inferred merely because the internal deadline has passed.

## API, authorization, and operational scope

DC-77 adds no API route. Future staff configuration APIs must use verified Supabase identity, active stored Admin/Teacher roles, group ownership authorization, strict allowlisted schemas, and no client-supplied actor, eligibility, participant count, correctness, or provider IDs. Student APIs must not expose correctness, final answer selection, explanation content, or raw inbox/outbox evidence. Future manual one-shot commands should process due finalizations, reconcile provider closure, and dispatch eligible outbox work with bounded batches; they must not register webhooks or call providers unless the operator explicitly invokes the established command.

## Subsequent story boundaries

- DC-78: configurable poll duration, revision window, threshold, and frozen publication snapshot.
- DC-83: first valid receipt, revision processing, and immutable final response.
- DC-79: finalized participation and once-only group encouragement.
- DC-80: confirmed-close final group explanation handoff.
- DC-81: group encouragement/final explanation provider delivery.
- DC-84: secure private explanation trigger and delivery.
- DC-82: end-to-end validation.
- DC-70 remains the mandatory live pre-pilot gate. DC-12 owns any future general-purpose scheduler.

## Open decisions for independent review

1. Accept or revise proposed numeric configuration bounds and handling of provider duration limits.
2. Confirm whether an explicitly reviewed legacy policy/backfill is ever needed; default is no backfill and no retroactive explanations.
3. Confirm final group explanation content authorization/approval source and handling when question content is later unavailable (published question immutability currently preserves it).
4. Accept or revise the proposed five-attempt bounded retry/backoff and an operator reconciliation procedure for unknown delivery outcomes and provider auto-close evidence.
5. Confirm that requiring all publication-snapshot participants to reach terminal finalization is the settlement readiness rule, including participants with no accepted answer.

## Consequences and limits

The design makes final responses and participation durable and explainable while preserving append-only receipt evidence, current provider boundaries, and `scoring-v1`. It adds no worker, scheduler, dependency, live interaction, or migration in DC-77. Manual processing cannot promise exact five-minute notification timing. Provider delivery is at-least-once only where retry is known safe; ambiguous outcomes need reconciliation. ADR-013 must remain Proposed until independent review and technical design acceptance.
