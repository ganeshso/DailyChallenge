# ADR-013: Participation, Answer Finalization, and Explanation Lifecycle

- Status: **Accepted** (product-owner approval, 2026-12-29). DC-78 implements lifecycle settings, DC-83 implements response finalization and frozen-answer settlement, DC-79 stages once-only finalized-participation encouragement intents, and DC-80 implements closure reconciliation and the transactional final-group explanation handoff. Provider delivery and private messages remain DC-81/82/84.
- Date: 2026-12-29
- Scope: Design only for DC-77. No application behavior, schema migration, or provider interaction is implemented by this ADR.
- Depends on: [ADR-009](ADR-009-challenge-lifecycle-and-outbox.md), [ADR-010](ADR-010-telegram-integration-and-external-identity-mapping.md), [ADR-011](ADR-011-secure-inbound-responses-and-student-identity-linking.md), [ADR-012](ADR-012-scoring-and-rewards-architecture.md), and DC-52â€“76.

## Context and status vocabulary

DC-77 records the approved product baseline and accepted minimal design extension needed to finalize individual responses, count participation from immutable outcomes, and hand off messages safely. Existing ADRs and completed stories describe implemented behavior. DC-78, DC-83, DC-79, and DC-80 implement the configuration snapshot, finalization, encouragement-intent, and final group explanation handoff portions respectively; provider delivery and private messages stay in their assigned stories. This approval does not authorize schema changes or live provider calls as part of DC-77. DC-70 remains the mandatory pre-pilot live gate.

## Approved product decisions

### Challenge and poll timing

- One daily challenge remains manually published. The poll duration defaults to 240 minutes and is independently configurable. The recommended publication window is 5â€“9 PM `Asia/Kolkata`; this is guidance, not an enforced scheduler or a restriction on manual publication.
- The publication-time configuration snapshot determines the provider poll duration and internal `closes_at`. The default may therefore cross local midnight. Replace ADR-009's same-local-day deadline constraint for newly configured challenges with a positive duration bounded by the approved configuration validation. Preserve the challenge's local `challenge_date` and timezone for uniqueness and reporting; do not derive them again from the cutoff.
- Poll text/description must clearly say that a student's answer can be revised for five minutes after their first accepted valid answer, subject to the challenge closing sooner, and that the latest valid answer in that window is used. The shared Telegram poll may remain editable after an individual student's scoring window ends.
- No automatic scheduler is introduced in Sprint 8. General-purpose scheduling is deferred to DC-12. Manual publication, finalization, reconciliation, and dispatch remain available.

### Answer revision and immutable finalization

- Revision duration defaults to five minutes and is independently configurable. For each eligible participant, the first accepted valid answer receipt establishes `revision_deadline_at = min(first_valid_received_at + revision_duration, effective_cutoff)`.
- `effective_cutoff = min(challenge.closes_at, challenge.closed_at)` when the challenge has closed, otherwise `challenge.closes_at`. A receipt is timely only when `received_at < effective_cutoff`; equality is late. A valid accepted answer can revise the answer only when `received_at < revision_deadline_at`; equality is outside the window. A withdrawal is a valid ordered response event but never restarts the timer. Late revisions never affect the frozen result or scoring.
- The latest valid response event within the personal window determines the frozen result. If a first valid answer exists and the terminal event is a withdrawal, finalize `withdrawn`. If no valid first answer exists (including withdrawal-only evidence), wait until the effective challenge cutoff and finalize `unanswered` with null anchor/deadline/history. Invalid, ineligible, duplicate and sequence-stale receipts do not overwrite current response state.
- Receipt time is the durable server receipt sample already defined in ADR-011, not an asserted Telegram vote time. Delayed processing does not make a timely event late. Do not finalize while any potentially relevant timely evidence is pending, processing, quarantined, or otherwise indeterminate.
- Processing order, receipt order, and provider sequence order are separate. First-valid receipt is the minimum durable `received_at` among fully validated `answered` events for the participant, including events the current-response path classifies as stale by sequence. A later-processed event may move the provisional anchor earlier; until frozen, that only moves the personal deadline earlier. The deadline is `min(first_valid_received_at + answer_revision_minutes, effective_cutoff)` and does not restart for later answers or withdrawals. A withdrawal cannot start the window by itself.
- The final event is the maximum `(sequence_epoch, provider_sequence)` among fully validated answer and withdrawal receipts whose immutable `received_at` is strictly before both the personal deadline and effective challenge cutoff. If two distinct nonduplicate receipts make provider order ambiguous, or inbox/identity/sequence-boundary evidence could change the anchor or maximum event, finalization waits for reviewed resolution. No processing order, receipt timestamp, UUID, or current-response winner breaks a sequence tie. With a valid first-answer anchor, a final answer maps to `answered` and a final withdrawal maps to `withdrawn`; without an anchor, finalize `unanswered` at cutoff. Equality at either cutoff is excluded.
- A valid candidate must resolve to the original successful poll association, a publication-snapshot participant, an external identity valid at immutable receipt time, a valid option mapping (or empty withdrawal), and a confirmed provider sequence epoch. Invalid, ineligible, duplicate, or definitive rejection evidence does not become an answer candidate. A receipt first reaching the server at/after the effective cutoff is late even if the student claims it was cast earlier.

### Participation, explanations, scoring

- Participation is distinct finalized `answered` outcomes among the immutable nonempty eligible snapshot. Neither raw votes nor correctness count. Compute both encouragement and early-completion required counts by `ceil(snapshot_count * configured_percent / 100)`.
- Create at most one non-revealing group encouragement intent when both the frozen participation threshold (default 60%) and the frozen evaluation delay (default 60 minutes from `published_at`) are reached while the challenge remains open and below the early-completion threshold. Reevaluate on either due time or progress; threshold reached early is not lost. Skip encouragement on early completion and suppress pending events on closure; never create, claim or retry after closure. Retain attempt/error evidence. Ambiguous delivery is independently reconciled and does not block final explanation.
- Incorrect answers: create at most one private explanation intent only after durable incorrect finalization AND either `first_valid_received_at + private_explanation_delay_minutes` (default 60 minutes) is reached or actual 100% eligible finalized answered participation is reached, whichever comes first. Reevaluate on due time and participation progress; expiry alone does not accelerate private delivery. Correct answers get no explanation; after settlement, issue one private congratulations message including any badge actually earned for that challenge. Unanswered, withdrawn, invalid and ineligible outcomes get neither message.
- Early completion: once the frozen early-completion threshold (default 100%) is met, take the existing authorized database closure path and original-poll close intent, once; otherwise close at expiry (manual early close remains subject to existing authorization). A configured lower early threshold closes the challenge but does not count as actual 100% for accelerated private explanations. Create one complete group explanation only when database closure, authoritative original-poll closure, and complete relevant finalization evidence all hold, regardless of which prerequisite arrives last and regardless of participation. Never fabricate provider closure.
- Preserve ADR-012's `scoring-v1`: 10 points for a correct frozen final answer and zero otherwise. Settle points and evaluate badges only after challenge closure and complete relevant response processing/finalization. Settled evidence is immutable; no retroactive rescoring or rewriting history.

## Proposed configuration and compatibility

Configuration is per challenge, authored only by an active Admin or an active Teacher authorized for its group. Preserve all existing fields; add three independently configurable settings. Draft edits validate the values; publication freezes all six and computes `closes_at` from actual `published_at`. Subsequent edits cannot alter a published snapshot or deadline.

| Setting | Default | Bounds |
|---|---:|---|
| `poll_duration_minutes` | 240 | 1–600 |
| `answer_revision_minutes` | 5 | 1–60 |
| `participation_threshold_percent` | 60 | 1–100 |
| `participation_evaluation_delay_minutes` | 60 | 1–600 |
| `private_explanation_delay_minutes` | 60 | 1–600 |
| `early_completion_threshold_percent` | 100 | 1–100 |

If the evaluation delay exceeds poll duration or the encouragement threshold is at/above early completion, no encouragement is required. No new global settings or timer table.

Persist a `lifecycle_policy_version` (proposed value `participation-v1`) with the published configuration. For legacy published/closed challenges, do not infer a revision period or participation policy from current defaults. Treat their existing cutoff and response/scoring semantics as legacy; do not emit new explanation events for those challenges unless an explicit reviewed backfill policy is approved. Existing `scoring-v1` remains the scoring version and stays compatible with zero-point rows. No migration/backfill is authorized by this design ADR.

## Proposed additive data model

The minimal proposal is:

1. Add the six configuration snapshot fields and `lifecycle_policy_version` to `challenges`; retain `published_at`, `closes_at`, and `closed_at`.
2. Add an API-owned immutable `challenge_response_finalizations` row only when a participant is ready to freeze. Give it an `id` PK, unique `(id, challenge_id, student_id)`, unique `(challenge_id, student_id)`, and restrictive composite FK `(challenge_id, student_id)` to `challenge_participants`. Persist `first_valid_received_at` (nullable only when there was no valid answer), `revision_deadline_at` (same nullability), `finalized_at`, `outcome`, nullable `final_response_history_id`, and the frozen lifecycle policy version. A composite FK ties a history reference to the same challenge/student; a trigger verifies history action, outcome, anchor, and deadline. Rows are append-only. A terminal row for every participant is required before new-policy settlement.
3. Extend `challenge_response_history` minimally for DC-83: add `acceptance_disposition` with `applied_current` or `stale_sequence`, default existing rows to `applied_current`, and insert a minimized append-only history row for every fully validated response, including stale sequence events, before clearing its inbox payload. Keep unique `inbound_update_id`. Replace the all-row `(challenge_id, student_id, sequence_epoch, provider_sequence)` constraint with a partial unique index for `applied_current`; distinct stale candidates that share a sequence remain durable for ambiguity review instead of being dropped by a uniqueness error. Keep action/option checks and response/participant FKs. This preserves candidate evidence without changing the current answer on a stale receipt.
4. Reuse the participant snapshot, inbox, original poll association, and outbox. Add one small immutable `provider_poll_closure_evidence` table because provider confirmation is distinct from challenge closure and outbox intent state. No separate response event table, scheduler, or provider-specific delivery table is needed.

Finalization rows are zero-or-one per snapshot participant until readiness, then exactly one terminal row per participant at settlement. Enable RLS, add no browser policies, revoke browser-role grants, and retain restrictive references. Derive due work from participant snapshots, finalized rows, policy deadline, and relevant inbox state; do not add a mutable timer/job table. The [proposed ERD overlay](../05-Database-ERD.md#dc-77-proposed-participation-and-finalization-design) is illustrative, not implemented.

## Receipt ordering and finalization algorithm

The response service continues to use the ADR-011 order and transaction boundaries. It takes the existing per-account sequence coordination lock before inbox row locks, then student, identity, group, question/challenge, participant/current response, and finalization state in the established compatible order. Do not introduce a participant-before-challenge lock order or lock an outbox row while holding provider/network work.

For each candidate finalization:

1. Calculate effective cutoff under the existing account/domain lock order. With a valid first-answer anchor, require the reached personal deadline; without an anchor require the effective challenge cutoff to have been reached. Only receipts in `[published_at, effective_cutoff)` can affect the result.
2. Prove all relevant inbox evidence has reached a definitive terminal disposition. Pending earlier identity proofs that could validate a timely vote, pending/processing receipts, and relevant quarantined or ambiguous evidence block finalization. Existing DC-73 relevance rules remain authoritative; sequence-boundary ambiguity stays sticky until reviewed reconciliation.
3. Derive the minimum valid answer `received_at` and maximum valid response sequence tuple independently from complete immutable validated history, including `stale_sequence` evidence. Resolve delayed timely receipts before freezing. If an event can change the earliest valid receipt or final ordering, defer. Receipt equality at either cutoff is excluded. Never use database processing order to break an unresolved sequence tie.
4. Atomically insert the immutable terminal finalization once and stage any currently eligible outbox intents. Due work after this insert is reevaluated by the manual processor; no mutable finalization row exists. A unique participant key and deterministic idempotency keys prevent duplicate finalization and dispatch intents. Transaction failure writes none of the terminal transition or dependent intents.
5. Settlement readiness requires database challenge closure, every publication-snapshot participant finalized, all potentially relevant inbound evidence resolved, and integrity of the original association and final history references. It never waits for provider-close delivery or group-message delivery. For `participation-v1`, settlement reads the immutable finalization row for each participant, validates its exact history evidence, derives correctness from that selected option, and writes the existing zero-inclusive point ledger. `answered` scores 10 or 0; `withdrawn` maps to the existing retracted/zero ledger outcome; `unanswered` maps to zero with null response/history references. Frozen history, not mutable `challenge_responses`, is authoritative. Legacy challenges retain the existing current-response/history validation path.

Manual processing may finalize immediately once the above proof is available. It cannot guarantee delivery exactly at five minutes; no timer worker or exact delivery SLA is proposed.

## Provider-neutral outbox intents and delivery safety

Use the existing transactional outbox with four provider-neutral intent kinds:

| Intent | Creation condition | Destination/payload boundary |
|---|---|---|
| `participation_threshold_reached` | Frozen evaluation time and threshold reached, open and below early completion | Logical challenge/group IDs and pre-approved non-revealing text; no correctness or answer data |
| `private_incorrect_explanation` | Frozen incorrect AND (delay reached OR actual 100% finalized answered) | Logical challenge/student IDs and approved explanation content; no Telegram IDs or username |
| `private_correct_congratulations` | Correct finalization settled; include actually earned challenge badge(s) only | Logical challenge/student IDs and approved congratulations; no solution |
| `final_group_explanation` | Database closure, confirmed original poll closure and complete relevant finalization (any order) | Logical challenge/group/question IDs and complete approved explanation; no fabricated close result |

The existing outbox has a global unique `idempotency_key`, a unique `(challenge_id, event_type)`, and a check limited to `challenge_published`, `threshold_reached`, and `challenge_closed`. Retain the global key and legacy event meanings. Expand the check for the new kinds and add nullable `student_id`, `finalization_id`, and `provider_poll_association_id`. A recipient-shape check requires null student/finalization fields for group intents and both nonnull for either private intent. Add restrictive composite FKs tying student to the challenge participant, finalization to that same challenge/student, and poll association to the challenge's original publication.

Drop `uq_message_outbox_challenge_event`. Replace it with a partial unique group index on `(challenge_id, event_type) WHERE student_id IS NULL` and a partial unique private index on `(challenge_id, student_id, event_type) WHERE student_id IS NOT NULL`. This preserves one group intent per challenge/event while allowing one private intent for each student. Keep deterministic globally unique idempotency keys (group: challenge+event; private: challenge+student+event). A private intent references the exact `challenge_response_finalizations` row; the final history referenced by that row supplies `external_identity_id`.

For a group intent, lock group → active mapping → outbox before claim. Require the current active approved mapping to match the original bot/chat; hold on missing, revoked or changed mapping. Then validate before claim that the stored association matches the original `challenge_published` outbox row, that publication is sent, and that the decoded opaque reference's challenge, provider/account, poll, chat, and message IDs match the immutable association. Capture its original `provider_chat_id` in a call-scoped dispatch context in the same transaction that marks the intent processing, then commit. The provider uses only that captured destination. It must not read the current group mapping or perform a fresh destination lookup after claim, so remapping cannot redirect an explanation to another chat. For either private intent, dispatch loads the referenced frozen finalization/history, takes the exact `external_identity_id` from that history, verifies it belongs to the same student and original bot account, and rechecks that identity's current active/revocation state immediately before provider I/O. It must not substitute a newer relinked identity, use a username, or fall back to a group message. Missing, blocked, revoked, mismatched, or ambiguous identity is held/suppressed with a sanitized operator disposition.

Keep provider calls outside transactions. Confirmed temporary failures may retry at most five attempts with bounded backoff (delays: 1, 5, 15, and 60 minutes before subsequent attempts; after the fifth confirmed temporary failure, require operator disposition). Permanent failures stop. Unknown outcomes are not blindly retried because a message may already have been delivered; reconcile against provider evidence or an operator decision before retry/suppress. Never create or claim encouragement before its configured delay or after closure/early completion. At database closure, suppress any unsent pending encouragement by setting terminal `failed` and `last_error=suppressed_after_challenge_close`; retain its row and attempt count. If an encouragement call is already processing, record its actual provider result; if it returns a confirmed retryable failure after closure, suppress it instead of queuing another attempt. Unknown encouragement outcome remains unretried and is reconciled independently. Neither pending nor ambiguous encouragement gates the separately eligible final group explanation. Do not disclose which student caused an unresolved state in group or student-facing APIs.

Private delivery is not confidential after receipt: a student can show or forward the explanation. Telegram regular poll voter identity/selection visibility must be disclosed; this design does not claim to prevent peer sharing or cheating.

## Provider closure and cutoff alignment

At publication, internal cutoff and provider close time derive from the same frozen duration and `published_at`. Provider closure is a separate fact from database closure. The effective response cutoff remains `min(challenges.closes_at, challenges.closed_at)` when closed, otherwise `closes_at`. A later provider confirmation never rewrites `closes_at`, `closed_at`, or a participant's frozen cutoff. Provider closure uncertainty can delay only final group explanation; it cannot block settlement once the database challenge is closed and response evidence is finalized.

For delayed outbox publication, freeze an absolute provider `close_date` equal to `challenges.closes_at`, and use that same instant for the internal cutoff. Dispatch delay shortens the visible poll window but cannot extend answer eligibility. If fewer than five seconds remain or the deadline has passed, do not call `sendPoll`; leave the publication failed/held for operator disposition. This is the accepted behavior. Telegram's current Bot API requires `close_date` to be 5–2,628,000 seconds in the future; `open_period` has that range and cannot be supplied with `close_date`. The proposed 600-minute application maximum is lower than that provider maximum. See [Telegram Bot API `sendPoll`](https://core.telegram.org/bots/api#sendpoll).

Authoritative provider closure evidence is limited to (a) a successful `stopPoll` result for the exact original chat/message/poll whose returned `Poll.is_closed` is true, or (b) an authenticated and deduplicated `Update.poll` for the original provider account/poll with `is_closed=true`, uniquely matched to its immutable association. Persist normalized immutable evidence with association ID, evidence source, inbound update or close-outbox reference, and server observation time. Do not claim an exact provider close timestamp where the provider supplies none. An elapsed deadline, database `closed` state, timeout/error, unknown poll, or changed current mapping is not closure evidence. If authoritative evidence is unavailable, keep the final explanation held for operator reconciliation; scoring remains independent. See the [Telegram Bot API `Update` and `Poll`](https://core.telegram.org/bots/api#update) and [`stopPoll`](https://core.telegram.org/bots/api#stoppoll) definitions.

## API, authorization, and operational scope

DC-77 adds no API route. Future staff configuration APIs must use verified Supabase identity, active stored Admin/Teacher roles, group ownership authorization, strict allowlisted schemas, and no client-supplied actor, eligibility, participant count, correctness, or provider IDs. Student APIs must not expose correctness, final answer selection, explanation content, or raw inbox/outbox evidence. Future manual one-shot commands should process due finalizations, reconcile provider closure, and dispatch eligible outbox work with bounded batches; they must not register webhooks or call providers unless the operator explicitly invokes the established command.

## Subsequent story boundaries

- DC-78: configurable poll duration, revision window, threshold, and frozen publication snapshot.
- DC-83: first valid receipt, revision processing, and immutable final response.
- DC-79: finalized participation and once-only group encouragement.
- DC-80: early completion/expiry closure and confirmed-close final group explanation handoff (including normalized `Update.poll` intake/reconciliation).
- DC-81: group encouragement/final explanation provider delivery.
- DC-84: delayed incorrect explanation and settled correct congratulations/earned badge trigger and secure delivery.
- DC-82: end-to-end validation.
- DC-70 remains the mandatory live pre-pilot gate. DC-12 owns any future general-purpose scheduler.

## Accepted technical decisions

Keep the approved bounds above, no legacy backfill or retroactive messages, published immutable question explanation as approved content, five-attempt bounded confirmed-retry policy and explicit operator reconciliation, and one terminal finalization per participant before settlement. DC-78–84 implement only these accepted responsibilities; no scheduler, generalized reward notifications or new feature scope. Private recipients can share messages; the one-hour delay reduces but does not eliminate that possibility.

## Consequences and limits

### DC-84 implementation note

DC-84 implements the accepted per-student events with Alembic revision `0025_private_message_outbox`. Incorrect explanation staging uses immutable finalization/history and the frozen delay-or-actual-full-participation gate; correct congratulations follow settled ledger and badge evidence. The private dispatcher rechecks the pinned active identity and exact original bot account before claim, captures the numeric Telegram recipient, commits, and only then calls the provider. Confirmed retryable failures use the existing bounded five-attempt policy; ambiguous results remain held for reconciliation.

The design makes final responses and participation durable and explainable while preserving append-only receipt evidence, current provider boundaries, and `scoring-v1`. It adds no worker, scheduler, dependency, live interaction, or migration in DC-77. Manual processing cannot promise exact five-minute notification timing. Provider delivery is at-least-once only where retry is known safe; ambiguous outcomes need reconciliation. ADR-013 is accepted for the POC baseline; the planned stories still require their normal implementation reviews and DC-70 live gate.
