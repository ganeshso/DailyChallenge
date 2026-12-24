# ADR-011: Secure Inbound Responses and Student Identity Linking

- Status: **Proposed for DC-64; not approved and not implemented**
- Date: 2026-12-24
- Depends on: [ADR-002](ADR-002-messaging-abstraction.md), [ADR-005](ADR-005-core-domain-data-model.md), [ADR-006](ADR-006-profile-role-assignments.md), [ADR-008](ADR-008-postgresql-integration-tests.md), [ADR-009](ADR-009-challenge-lifecycle-and-outbox.md), [ADR-010](ADR-010-telegram-integration-and-external-identity-mapping.md)

## Context

DC-63 delivers regular, non-anonymous Telegram polls and persists an opaque publication reference in `message_outbox.provider_reference`. The API has no inbound webhook, verified student-to-provider identity, poll lookup index, current response, or response history. A Telegram voter ID is not a DailyChallenge student ID. Group membership and the current Telegram group mapping cannot safely establish who voted or which historical poll a vote belongs to.

The design must accept inbound updates durably without adding a scheduler, worker service, Redis, or Celery. It must remain provider-neutral at the response domain boundary, retain the publication-time `challenge_participants` eligibility rule, and keep answer keys private.

## Decision proposed

Approve six API-owned tables: `student_external_identities`, `student_identity_link_requests`, `provider_poll_associations`, `messaging_inbound_updates`, `challenge_responses`, and `challenge_response_history`. Their proposed columns and constraints are in [Database Design](../04-Database-Design.md); their relationships are in the proposed overlay in [Database ERD](../05-Database-ERD.md).

All six tables have RLS enabled, no browser policies, and direct `PUBLIC`, `anon`, and `authenticated` privileges revoked. The trusted FastAPI database principal performs all reads and writes. They are proposals only: DC-64 creates no model, route, migration, configuration, webhook, or database object.

### 1. Student external identity

`student_external_identities` stores a verified provider account/user identity and the internal student it represents. The key is provider + provider-account (the Telegram bot identity) + provider-user ID; usernames, display names, chat titles, and caller-supplied IDs are never identity evidence. Telegram values are canonical decimal strings to keep the abstraction independent of one provider's integer representation.

Only active links participate in partial unique indexes: one active internal student per external identity and one active identity per student/provider account. Rows are append-and-revoke lifecycle records; relinking inserts a new row. Student deletion is restricted by snapshot and identity history. Revocation records the time and authenticated Admin profile and does not delete prior response history.

### 2. One-time identity-link request

An authenticated Admin chooses a student through an authorized staff API. Generate 32 cryptographically random bytes and encode them as an unpadded base64url Telegram `/start` payload (43 characters, within Telegram's 64-character deep-link payload limit). Store only an HMAC-SHA-256 digest using a server-held pepper, never the raw credential; store a non-secret key version so short-lived requests can be verified during pepper rotation. The Admin must verify the intended student's identity through an existing trusted school process and privately deliver the link; the one-time credential is a bearer secret until consumed. Return the deep link once to the Admin over the authenticated channel; do not log it or persist it in an outbox or audit message.

The proposed lifetime is 15 minutes and the request is single-use. Issue/revoke operations lock the student, expire or revoke its previous pending request for that provider account, then insert the replacement. A database partial unique index permits one pending request per student/provider account. A private `/start` update proves control of the Telegram user account. The bot must receive a private chat; the request does not accept username, name, group, or user ID from the Admin request body. A successful transaction consumes the request and inserts the active external identity together. Duplicate active identity for another student is a generic conflict and never reveals the other student. Same-student repeated completion is idempotent. Expired, consumed, revoked, and attempt-locked credentials cannot link again.

Only an Admin can issue and revoke links in this proposal. The caller must have an active profile and stored Admin role. Teacher authorization is deferred until a separate ownership rule for student identity linking is approved. Students do not need Supabase Auth accounts to vote. Bound link attempts by request count and by a per-provider-user fixed window using the already persisted, minimized inbound records; rate-limit unauthenticated webhook requests at the existing API edge and in the route. No new rate-limit service is introduced. The exact attempt/window limits require product/security approval before implementation.

Revocation locks the student before the identity row, marks the link revoked with the actor and timestamp, and keeps history. It blocks later updates from that identity; previously accepted responses remain historical and remain current unless a separately approved product rule invalidates them. Relinking always requires a newly issued credential and fresh private proof.

### 3. Poll association and durable publication reference

`provider_poll_associations` is a one-to-one, normalized lookup record for each successfully sent poll. It stores the `message_outbox` publication event FK, provider name, original provider account/bot ID, poll ID, chat ID, message ID, ordered question-option UUID map, and `published_at`. Unique constraints cover the publication event and `(provider, provider_account_id, provider_poll_id)`. The provider account and poll identifiers come only from the validated successful provider result.

The opaque `message_outbox.provider_reference` remains the canonical reference used for closure. The association is written in the same result transaction that marks the publication event sent. It exists to index inbound poll lookup and freeze the exact option order; it does not replace or rewrite the outbox reference. A vote lookup uses provider + original bot identity + poll ID and then the referenced sent publication. It never consults the current group mapping. A missing association during publication processing leaves the inbound update pending for later manual processing; an absent, failed, ambiguous, or non-unique association is quarantined/rejected without attributing a vote.

The ordered option map records exactly the `question_option_id` sequence sent to the provider. Telegram's zero-based `option_ids` map by array position; mapping to a question option is checked against the immutable question associated with the challenge. When supplied, provider persistent option IDs must agree with that mapping. The update is rejected if a single-answer poll contains anything other than one valid index, or if the option does not belong to the challenge's question. Empty selection is a retraction.

### 4. Durable inbound intake and deduplication

`messaging_inbound_updates` stores an allowlisted normalized event, not an unrestricted Telegram JSON body. Its dedupe key is `(provider, provider_account_id, provider_update_id)`. For Telegram, `provider_update_id` is the Bot API `Update.update_id`; `provider_account_id` is the verified bot ID. The normalized payload contains only the fields needed for a poll answer or private linking start: poll ID, external user ID, selected zero-based option indexes (and persistent option IDs if present), or an HMAC of the start payload. It excludes names, usernames, language settings, chat titles, and raw message text.

Statuses are `pending`, `processing`, `processed`, `rejected`, and `quarantined`; attempt count, available/claimed/processed timestamps, and a sanitized error code support bounded manual recovery. An ingress transaction inserts the event and commits before returning HTTP 200. A duplicate unique-key insert returns HTTP 200 without mutating the original receipt timestamp or processing result. Database failure returns a retryable non-2xx response. Authenticated, well-formed but unsupported update kinds are durably marked rejected/ignored and acknowledged, preventing poison redelivery. No processing occurs before durable receipt.

Processing is a separately and explicitly invoked one-shot operator command, matching DC-62's manual dispatch model. There is no background worker. It claims bounded due rows with `FOR UPDATE SKIP LOCKED`, commits a processing lease, then resolves each update in a database-only transaction. That transaction atomically records any current response and immutable history and changes the inbound row to its terminal state. A crash rolls back response/history changes; an expired processing lease can be reclaimed because no external side effect occurs during response processing. Transient DB/association-not-yet-visible cases are retried with bounded backoff. Invalid, unauthorized, stale, unsupported, or irrecoverably ambiguous events become rejected/quarantined with a sanitized code. Never log the payload, external IDs, credentials, or selections.

### 5. Current response and immutable history

`challenge_responses` has one row per `(challenge_id, student_id)` with status `answered` or `retracted`, selected question-option ID/index (null only for a retraction), last accepted inbound update, provider sequence epoch/ID, and receipt/update timestamps. The composite FK `(challenge_id, student_id)` references the existing `challenge_participants` primary key. This makes publication-time eligibility a database invariant. A separate option FK and service validation require the mapped option to belong to the challenge's immutable published question. A composite unique key `(id, challenge_id, student_id)` lets history enforce that it references the matching current response and participant, not merely an unrelated response UUID.

`challenge_response_history` appends each accepted, newer answer or retraction, with the response, participant, inbound update, verified external identity, poll association, provider sequence, receipt/recording timestamps, action, and option index/ID. `inbound_update_id` is unique. A composite FK `(challenge_response_id, challenge_id, student_id)` ties the history row to the matching current row; a second composite FK enforces the publication participant key. Only inserts are allowed; no update/delete API or browser grant exists. Duplicate deliveries and stale sequence values are marked processed without changing the current response or adding history. Invalid selections are rejected without a response mutation. Empty option arrays create a retraction history row and set the current row to `retracted` with null selection; retracted rows do not count toward participation.

Correctness is computed only in a trusted response/evaluation service by joining the stored option ID to `question_options.is_correct`. It is never included in webhook acknowledgements, student response projections, logs, or provider messages. Explanations are not part of this story. No points, badges, scoring ledger, explanation threshold/evaluation, or threshold event is implemented.

### 6. Webhook boundary and Telegram-specific behavior

The proposed public route is `POST /api/v1/webhooks/telegram`. It is disabled by default behind a proposed `DAILY_CHALLENGE_TELEGRAM_WEBHOOK_ENABLED=false` setting and accepts only HTTPS requests, strict JSON, a 16 KiB maximum body, and a dedicated `X-Telegram-Bot-Api-Secret-Token`. Compare fixed-size keyed digests with a constant-time comparison. The secret is a random base64url value in server-side secret configuration, never the bot token, URL path, database, or logs. Telegram accepts a 1–256-character secret token using only ASCII letters, digits, `_`, and `-`; a 32-byte base64url token fits. Rotation accepts current and previous secret digests for a bounded 24-hour overlap, then removes the previous value; this grace period is a proposed operational value requiring approval.

Configure `setWebhook` with `allowed_updates=["poll_answer", "message"]` (`message` is required only for private `/start` linking), `drop_pending_updates=false`, HTTPS, and the secret token. Before/after an approved change, inspect `getWebhookInfo` for configured update types and pending count; do not drop queued updates. Webhook registration is an explicit operator action and is not part of this design implementation. Telegram retries an unsuccessful webhook delivery for a reasonable but unspecified number of attempts. Therefore 2xx follows durable receipt, not successful response processing. The endpoint accepts only non-anonymous `poll_answer` and private `/start` link messages. It rejects `voter_chat`/missing `user`, wrong bot/account, malformed/extra fields, group messages, invalid option selections, and username-based linking. Telegram sends `poll_answer` only for non-anonymous polls sent by that same bot.

Telegram documents `PollAnswer` with poll ID, optional `user`, optional `voter_chat`, and zero-based option IDs; empty option IDs represent a retraction. It provides no vote timestamp. `Update.update_id` normally increases and helps restore order, but Telegram may choose a random next value after a week with no updates. Assign an internal `sequence_epoch` under a transaction-scoped per-bot advisory lock: increment it when the last durable receipt is at least seven days old; within an epoch compare numeric `update_id`. This avoids treating a post-idle random reset as an old answer. Pending rows from the prior epoch retain their earlier epoch and are processed first. Update IDs deduplicate deliveries; `received_at` is the database timestamp of first durable receipt and never changes on redelivery.

## Proposed API contracts (not implemented)

- `POST /api/v1/admin/students/{student_id}/telegram-identity-link` — active Admin only. No identity or Telegram ID in the request; response contains a one-time deep link and expiry and must be excluded from logs/cache.
- `DELETE /api/v1/admin/students/{student_id}/external-identities/{identity_id}` — active Admin only; idempotently revokes the active link and preserves history.
- `POST /api/v1/webhooks/telegram` — no Supabase Bearer token; authenticates only the dedicated webhook secret, normalizes and durably stores the update, then returns an empty 200. It never returns student identity, selections, correctness, or processing detail.
- A future staff-only current-response endpoint may expose a minimal participation status only after a separate API review. No response endpoint is approved or implemented by DC-64.

All staff writes derive the acting profile from a verified Supabase JWT and stored role. Request bodies never accept actor identity, student identity, bot ID, voter ID, poll ID, update ID, role, correctness, or audit fields as authoritative values.

## Receipt-time cutoff, order, and closure race

Telegram does not provide the time a student voted. The proposed deterministic rule uses immutable first `received_at` from successful durable intake, never processing time or a Telegram client timestamp. An update is eligible only if `received_at < challenge.closes_at` and either the challenge is still published or `received_at < challenge.closed_at` for a closed challenge. A row received before a close/deadline may be processed after it; one first received at or after either cutoff is rejected. `cancelled` challenges reject all answers. This lets the durable receipt win when webhook delivery reaches PostgreSQL before a close, while not pretending that delayed updates reveal their original vote time.

Concurrent updates for one student are serialized by student and current-response row locks. The current answer advances only for a greater `(sequence_epoch, update_id)` tuple. A lower/equal tuple, a duplicate update, or an update from a revoked identity cannot change current response, history, or participation. An empty answer is an ordered retraction. Concurrent close and response processing serialize on the group then challenge rows: a pre-close receipt can be processed after close; post-close receipt cannot. The product must explicitly approve whether responses received before early closure but processed after it remain eligible; this proposal says yes.

## Transaction and lock order

1. Intake validates size, JSON shape, webhook secret, configured bot account, then in one short transaction acquires the per-bot advisory sequence lock and inserts the unique inbound row. Commit before 2xx. Duplicate conflicts do not rewrite receipt or sequence.
2. The manual processor claims inbox rows in a short transaction with `SKIP LOCKED`; no provider call occurs.
3. For a poll answer, resolution first reads the immutable poll association/outbox link. Acquire locks in order: inbound update, student (UUID order), external identity, learning group, question, challenge, current response, then insert history and finalize inbound state. `challenge_participants` is checked/locked after the challenge as the immutable eligibility key. Keep the existing student-before-group and group-before-challenge ordering; close already locks group before challenge. Identity issuance/revocation uses student before link-request/identity rows.
4. The response transaction writes history, upserts current response/retraction, and marks the inbound row processed/rejected atomically. A rollback changes none of them. Use uniqueness constraints and sequence comparison to protect against duplicate or stale writes even if a row is replayed.
5. Publication delivery persists `provider_reference`, `provider_poll_associations`, and sent outbox state in one result transaction. If this transaction fails after Telegram sent the poll, the outbox remains ambiguous per ADR-009; inbound votes stay durable but unresolved until reconciliation. Do not infer an association from the current group mapping.

No database or Telegram work is performed from a background scheduler. Do not allow concurrent independent dispatch processors to bypass row locks; transaction locks and uniqueness remain authoritative.

## Privacy, retention, and participation

Non-anonymous poll voters and their selections can be visible to group members. State this before a group is connected. Use synthetic student records and consenting adults for local/live validation only. Do not store Telegram names, usernames, photos, phone numbers, or chat titles. Raw updates are not retained; only normalized allowlisted fields are stored. After terminal processing, clear the external user ID, token digest, and normalized payload from the inbox row. Keep unreferenced deduplication tombstones for a proposed 90 days; retain stripped tombstones referenced by current/history response rows for the same period as those challenge records. Keep revoked identity and terminal linking-request audit rows for a proposed one year, or longer when restrictive response-history FKs require them. A project-wide educational-record retention/deletion policy remains an approval dependency. Purging is a reviewed operation, not a DC-64 background job. These proposed periods require privacy/legal approval before implementation.

Future participation is `distinct eligible students with a valid current response / publication-time participant count`. The proposed default threshold is 60% and is configurable. This measures participation, not correctness. DC-64 does not evaluate the threshold, award anything, or deliver a final explanation; final explanation at closure remains a separate future requirement.

## Product/security decisions requiring approval

- Approve Admin-only identity issuance/revocation, 15-minute token lifetime, 5-attempt request cap, per-user rate window, and the selected deep-link delivery to staff.
- Approve 24-hour webhook-secret rotation overlap and API/edge rate limits.
- Approve the receipt-time cutoff for early close and deadline races, including acceptance of pre-close durable receipts processed later.
- Approve response-history and inbound/identity audit retention periods and who can read current response/participation details.
- Confirm Regular Poll remains non-anonymous and explain voter visibility to participants. No anonymous `voter_chat` association is supported.
- Approve whether bot-level provider sequence epochs should be reset after seven days of inactivity as proposed.

## Remaining ambiguities and conflicts for independent review

The recommendations above are incorporated where they fit the current outbox, participant-snapshot, authorization, and provider-abstraction design. The following items remain deliberately unresolved because choosing a value or policy would change privacy, eligibility, or operational behavior:

| Topic | Proposed default | Remaining ambiguity or conflict | Decision needed before implementation |
| --- | --- | --- | --- |
| Identity-link authority | Active Admin only; a short-lived one-time private-bot proof | The proposal does not define an approved school process for verifying the intended student or how the Admin delivers the bearer deep link. Teacher ownership-based issuance is also undefined. | Approve the identity-check and delivery procedure, and whether any Teacher role may issue or revoke links. |
| Link and webhook abuse limits | Five attempts per link request; per-user and edge limits; current/previous webhook secret overlap for 24 hours | The per-user window, ingress rate values, and operational rotation procedure are not specified. A fixed attempt cap alone does not define behavior across repeated requests. | Set numeric limits and rotation/incident procedures before enabling the endpoint. |
| Receipt cutoff at early close | First successful durable receipt before close remains eligible even if processed later | Telegram provides no vote timestamp. This can accept a delivery received before close even if the student actually voted after close, and rejects a late delivery for a vote made earlier. | Product must accept this observable-receipt rule or choose another explicit policy. |
| Retention and deletion | 90-day unreferenced dedupe tombstones; challenge-record response history; one-year identity/link audit metadata | Restrictive FKs mean some tombstones or identity rows cannot be purged on those timelines while response history references them. The project-wide educational-record policy and authority for exceptional deletion are not defined. | Privacy/legal owners must set a coherent retention schedule and deletion/exception process before schema implementation. |
| Poll visibility | Keep Regular Poll non-anonymous; do not support `voter_chat` | Telegram exposes non-anonymous voter selections to group members. The proposal calls for disclosure before group connection but does not define the consent/notice owner or whether product permits this visibility for minors. | Product/privacy must approve non-anonymous operation and the notice/consent requirement. |
| Provider ordering | Order by provider sequence within an epoch; advance Telegram epoch after seven days idle | Telegram can choose a random next update ID after a week. The idle reset rule is proposed, but behavior for delayed prior-epoch updates arriving after reset and for providers without ordered sequence values needs a provider-neutral policy. | Approve the Telegram reset behavior and define ordering/fallback semantics for each provider adapter. |
| Participation visibility and threshold | Count distinct eligible students with an answered current response; proposed default threshold 60% | The threshold is not used by DC-64, and the staff/student visibility contract and any action at threshold are not approved. | Keep threshold evaluation and response projections out of implementation until product approves them separately. |
| Publication association recovery | Persist poll association with successful outbox result; leave votes pending if the association is unavailable | If Telegram accepts a poll but local result persistence fails, ADR-009 leaves outbound state ambiguous and no safe automatic association can be inferred from the current group mapping. | Define the operator reconciliation procedure and whether a manually verified association may be recorded. |

These are review questions, not implicit approval to implement the listed defaults. ADR-011 remains **Proposed** until the required owners resolve them.

## Consequences and future story boundaries

- DC-64 defines the design only. It does not create tables, routes, secrets, webhook settings, tests, workers, or migrations.
- DC-65 can implement identity/link lifecycle and provider poll association persistence; DC-66 can add authenticated webhook receipt/deduplication; DC-67 can implement response resolution/current/history; DC-68 can define staff API/participation projections and threshold policy; DC-69 can evaluate participation/explanation delivery only after explicit product decisions. These are suggested boundaries, not Jira commitments.
- Real Telegram webhook validation requires a public HTTPS endpoint and approved setWebhook operation; neither is performed in DC-64. No public tunnel is proposed for local validation.
- Database-only inbound processing is safely repeatable; ambiguous outbound delivery remains governed by ADR-009 and operator reconciliation.

## Official Telegram API sources reviewed

- [Bot API — Update and getUpdates](https://core.telegram.org/bots/api#update): `update_id` deduplication/order and the random-ID reset after a week without updates.
- [Bot API — PollAnswer](https://core.telegram.org/bots/api#pollanswer): non-anonymous vote shape, optional `user`/`voter_chat`, zero-based option IDs, and empty retractions; no vote timestamp is defined.
- [Bot API — setWebhook](https://core.telegram.org/bots/api#setwebhook): HTTPS POST delivery, retry on non-2xx, `secret_token` header requirements, `allowed_updates`, and the no-drop-pending option.
- [Bot API — getWebhookInfo](https://core.telegram.org/bots/api#getwebhookinfo): pending update count, configured update types, and sanitized webhook status information.
- [Bot API — Getting updates](https://core.telegram.org/bots/api#getting-updates): webhook and `getUpdates` are mutually exclusive; updates are retained for no longer than 24 hours.
