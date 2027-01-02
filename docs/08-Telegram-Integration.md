# Telegram Integration

## DC-78/DC-83 timing and answer finalization

DC-78 and DC-83 implement the timing and answer-finalization portions of [Accepted ADR-013](decisions/ADR-013-participation-answer-finalization-and-explanations.md). Publication freezes the configured poll duration from actual manual publication (recommended 5–9 PM `Asia/Kolkata`). The provider deadline and internal cutoff use the same frozen duration. A shared Telegram poll may stay editable after an individual five-minute scoring window ends; poll wording explains this rule. Provider auto-close is usable only if configured and later verified against the original poll association. Otherwise use the existing `stopPoll` path. Database closure or ambiguous provider response is not proof of provider closure; no final group explanation is sent until closure is confirmed/reconciled. Final explanation is required regardless of participation. Private explanations follow only durably finalized incorrect outcomes with an identity/revocation recheck. Regular poll selections can be visible to peers and recipients can share private explanations. No confidentiality or anti-cheating guarantee is made.

For encouragement and final explanation, match the outbox's association reference to the successful original publication row and verify the opaque reference's challenge, bot, poll, chat, and message IDs against that association. Capture its original chat ID before committing the outbox claim and use only that captured destination for provider I/O. A later change to the group's Telegram mapping cannot reroute the message. DC-84 private intents pin the identity recorded on immutable final-answer history. The dispatcher locks the student and identity in revocation order, verifies that identity remains active and belongs to the same Telegram bot account, captures its original numeric user ID, and commits the claim before provider I/O. The adapter verifies the configured bot and sends only to the captured user ID; there is no username, phone, mapping, or group fallback.

Provider-closure evidence is authoritative only when the original poll's `stopPoll` response returns `is_closed=true`, or a verified Telegram poll-state update for the original bot account and poll ID reports `is_closed=true`. DC-80 persists the matched association, evidence source, source update/close intent, and server observation time in `provider_poll_closure_evidence`. An expired timer, database close, network timeout, API error, unknown delivery outcome, or unmatched poll update is not proof. Native Telegram auto-close is reconciled through authenticated, deduplicated `Update.poll`; it never fabricates a close result or changes `closes_at`, `closed_at`, or the frozen effective cutoff. If proof cannot be reconciled, hold the final explanation only; scoring stays eligible after database closure and complete finalization.

DC-79 stages encouragement after the configured publication delay (default 60 minutes) and finalized participation threshold (default 60%), while open and below early completion. DC-81 rechecks these frozen gates before each claim and retry. Database closure suppresses pending encouragement. At configured early completion (default 100% finalized answered), DC-80 closes internally and reconciles original provider closure; otherwise it closes at poll expiry. Once database closure, authoritative provider closure, and complete finalization are all present, DC-80 stages one provider-neutral explanation event regardless of participation or encouragement state. DC-81 delivers only the published immutable explanation and does not depend on scoring, badges, or encouragement. Require the currently approved active group mapping to match the original bot/chat at claim; mismatched, revoked, or ambiguous destinations remain held without consuming attempts. Provider calls use the captured original chat and verify the configured bot identity; no mapping is resolved after claim commit.

## Status and scope

DC-84 stages private incorrect explanations only after complete immutable finalization and either the frozen receipt delay or actual 100% finalized answered participation. Correct congratulations wait for settlement and reflect only earned points and triggering-settlement badges. Private claims bind final response history to the original active identity and bot account, capture the Telegram user ID before commit, and call the provider after commit. Poll closure never accelerates the private delay. The implemented inbound/outbox paths remain manual; accepted ADR-014 defines future bounded automation but adds no runtime here.

DC-56 implements provider-independent `MessagingProvider` contracts. DC-57 implements the transactional outbox and manually invoked dispatcher. DC-59 implements disabled-by-default bot settings; DC-60 implements Admin-approved group mapping; DC-61 implements Telegram poll and group messaging. DC-62 integrates poll dispatch with locked destination capture and adds an explicit one-shot operator command. DC-81 extends that command to deliver participation encouragement and final group explanation with original association, current mapping, lifecycle, closure-evidence, and finalization checks. DC-65–69 implement inbound processing, and DC-83 adds stale evidence history and due finalization to the existing manual inbound command. DC-86's bounded schedule publication preflights bot permissions outside the database transaction, then rechecks and locks the exact active Admin-confirmed mapping in the existing publication transaction. DC-87–88 complete the disabled-by-default one-shot runner: after lifecycle closure it settles only closed challenges with a current unrevoked human grant, then asks the same dispatcher to examine at most 100 candidates per family and make at most one provider attempt across the pass. The manual dispatch command retains its existing behavior. No recurring loop or scheduler installation is added.

Regular Poll mode is the only challenge poll mode for Sprint 5. Telegram Quiz mode is a possible future enhancement for standalone practice and assessments, with a separate product and privacy review. Do not send correctness identifiers or explanations to Telegram for Sprint 5 challenges.

### Local bot connectivity check (DC-59)

From `apps/api`, place the token in the private ignored `.env` file and set `DAILY_CHALLENGE_TELEGRAM_ENABLED=true`. Use a synthetic or dedicated test bot; never pass the token as a command-line argument.

```powershell
uv run python -m app.modules.messaging.telegram_check
```

Success prints the bot ID and username returned by `getMe`, for example `Telegram connectivity verified (bot id: 123456789, username: example_bot).` A controlled failure prints a sanitized code such as `Telegram connectivity failed: configuration_error.` and exits nonzero. To disable the integration, set `DAILY_CHALLENGE_TELEGRAM_ENABLED=false`; then even a configured token cannot trigger a request. Missing, blank, or malformed credentials fail before network I/O. The command is never run at startup or from ordinary tests. Mocked tests do not contact Telegram; no live validation is claimed for this story.

## Proposed component boundary

`ChallengeService` continues to call only provider-independent challenge and outbox repositories. Publication commits the challenge state, complete participant snapshot, and provider-neutral outbox event together. Closure commits the lifecycle transition and close event together. The manual dispatcher claims and commits work, then injects `TelegramMessagingProvider`; no Telegram request occurs inside either lifecycle transaction.

The adapter owns Telegram HTTP transport, signed 64-bit chat IDs, Bot API response types, Bot API errors, mapping resolution, and parsing of the opaque provider reference. A proposed `TelegramGroupMappingRepository` supplies only an Admin-confirmed active destination. Challenge services and the provider-neutral `PublishPollRequest` never receive Telegram IDs.

```mermaid
graph LR
    Staff[Admin or Teacher] --> ChallengeService[Challenge service]
    ChallengeService -->|atomic transaction| Outbox[(message_outbox)]
    Operator[Explicit manual operator] --> Dispatcher[Outbox dispatcher]
    Dispatcher -->|claim and commit first| Provider[MessagingProvider]
    Provider --> Adapter[TelegramMessagingProvider - DC-61]
    Adapter --> MappingRepo[Telegram mapping repository - proposed]
    MappingRepo --> Mapping[(telegram_group_mappings - implemented DC-60)]
    Adapter -->|HTTPS with Bot API token| BotAPI[Telegram Bot API]
    BotAPI -->|Message and poll identifiers| Adapter
    Adapter -->|versioned opaque reference| Dispatcher
    Dispatcher -->|separate result transaction| Outbox
```

Suggested future module structure:

```text
app/modules/messaging/
  provider.py                 # existing provider-independent Protocol
  contracts.py                # existing logical requests/results
  dispatcher.py               # existing manual outbox dispatcher
  providers/telegram.py       # TelegramMessagingProvider (DC-61)
  telegram_client.py          # proposed bounded HTTPS Bot API client
  telegram_references.py      # proposed versioned reference codec/validator
app/modules/telegram_groups/
  models.py                   # proposed mapping model
  repository.py               # proposed mapping persistence
  schemas.py                  # proposed Admin/Teacher safe projections
  services.py                 # proposed approval, verification, change policy
  routes.py                   # proposed staff-only management routes
```

The concrete package names and endpoints belong to implementation stories. Telegram types must not leak into `modules/challenges` or student API schemas.

## Bot configuration and connectivity

DC-66 link issuance also requires `DAILY_CHALLENGE_TELEGRAM_BOT_USERNAME`, configured server-side from the trusted bot account (without the `@`). Together with `DAILY_CHALLENGE_TELEGRAM_WEBHOOK_BOT_ID`, it scopes the deep-link destination to the same configured bot. Link issuance makes no Telegram API call. Keep the HMAC pepper and its version stable while pending 15-minute credentials can still be used; after changing the version, old requests fail closed and an Admin must issue a fresh link.

DC-59 implements these Pydantic settings in `app.core.config`:

| Setting | Default and rule |
| --- | --- |
| `DAILY_CHALLENGE_TELEGRAM_ENABLED` | `false`; fail closed when disabled |
| `DAILY_CHALLENGE_TELEGRAM_BOT_TOKEN` | Optional `SecretStr`; required and format-checked only when an operation is invoked while enabled |
| `DAILY_CHALLENGE_TELEGRAM_TIMEOUT_SECONDS` | Default `10`, validated within `1..30` seconds |

The client supports `getMe`, registration verification, `sendPoll`, `stopPoll`, and `sendMessage` through JSON POSTs to the fixed `https://api.telegram.org` host, verified TLS, a bounded timeout, and disabled redirects. It does not accept an API base URL. Telegram's token is part of the request URL format, so never log the complete URL, request details, or raw exception. Do not put the token in source control, frontend configuration, database rows, poll references, command arguments, or user-visible errors. Confirmed non-delivery failures are distinguishable from ambiguous outcomes; a timeout or malformed successful response is never safe for automatic retry.

Connectivity validation is the explicit `uv run python -m app.modules.messaging.telegram_check` operator command from `apps/api`. It reports only a sanitized success/failure code and the bot's numeric ID. Do not call Telegram at application startup, in ordinary unit tests, or merely because a setting is present. DC-59 tests inject mocked transport and make no live request.

## Telegram group registration and authorization

### Proposed registration workflow

1. A Teacher identifies the intended Telegram group for a learning group and adds the bot to that Telegram group.
2. The Teacher submits the intended internal group and Telegram group to an Admin through a future staff flow. Teacher ownership of the internal learning group is checked server-side.
3. An Admin independently confirms that the external chat is the intended recipient for that internal group. A Teacher cannot self-approve a destination.
4. The server uses `getMe`, `getChat`, and `getChatMember` to validate the configured bot identity, ensure the target is a group or supergroup, confirm the bot is currently a member, and check the permissions needed to send polls. Reject channels, private chats, unknown groups, left/kicked bots, and insufficient permissions.
5. The service persists the mapping as active and records the confirming Admin. Bot membership by itself proves neither teacher ownership nor that the group is the correct recipient.

Admins can confirm, deactivate, and change mappings. Teachers can view mapping status only for owned learning groups; they cannot approve or redirect one. Students and unauthenticated callers cannot manage or read mappings. Every route must use a verified Supabase JWT, active profile, stored role, and resource-level authorization.

### Implemented schema and management API

The implemented mapping table and ERD are in [Database Design](04-Database-Design.md) and [Database ERD](05-Database-ERD.md). Revision `0011_telegram_group_mappings` stores a UUID, restrictive group and registering-profile FKs, unique internal group and Telegram chat IDs, signed 64-bit chat ID, active/inactive status and audit timestamps. It enables RLS, adds no browser policies, revokes direct browser-role grants, and applies the audit trigger.

DC-60 exposes Admin-only PUT/DELETE and Admin or owner-Teacher GET at `/api/v1/groups/{group_id}/telegram-mapping`. The PUT body accepts only `telegram_chat_id`; the API rejects zero, booleans and values outside signed BIGINT before calling Telegram. It verifies the bot identity, returned chat ID, group/supergroup type, bot membership and effective poll permission. Administrator/creator membership is accepted; ordinary members require chat-level poll permission; restricted members must still be present and have poll permission. Unknown states fail closed. Network calls complete before the database write transaction; the service then locks group, mapping, publication rows and rejects stale source state or unresolved publication work. A bot's membership does not prove Teacher ownership. Telegram permissions can change later; a future dispatcher must check current sendPoll permission again.

### Mapping changes and event routing

Do not allow a mapping change to redirect an already queued publication. DC-62 claims each Telegram publication in one transaction that locks the internal learning-group row first, the mapping row second, and only then the publication outbox row. It rechecks that the challenge is published and before its closing deadline, verifies the group and mapping remain active, captures the approved chat ID, marks the outbox row processing, and commits. Mapping changes use the same group-first ordering and are rejected while publication work is pending, processing, or unresolved after an ambiguous outcome.

The captured destination is handed to the Telegram adapter in an internal, call-scoped `TelegramDispatchContext` alongside the unchanged provider-neutral `PublishPollRequest`. The context contains the resolved chat ID and challenge/group IDs; it is neither serialized into the outbox payload nor added to `PublishPollRequest`. The adapter consumes that already-approved destination for this invocation. After claim commit, it does not query the mapping repository or resolve the destination again. This preserves the public provider-neutral request contract while making the locked destination authoritative for the in-flight delivery.

Run one manual dispatch pass from `apps/api` with the Telegram bot enabled and a valid server-side token:

```powershell
uv run python -m app.modules.messaging.telegram_dispatch
```

The command is not registered at application startup and does not run a worker or scheduler. It validates that integration is enabled and that the token is present and correctly formed before opening a database session or claiming events. Invalid configuration returns a sanitized `configuration_error`, exits nonzero, and leaves outbox state unchanged without making an HTTP call. It claims due work, commits before provider I/O, and records results in a later transaction. Closure discovery joins only successful publications with a reference, scans candidates in deterministic pages, and filters invalid references before applying the dispatch limit. Each candidate is validated again before claim. Missing, malformed, wrong-provider, or mismatched references remain pending for operator resolution and cannot starve later eligible closures. Failed or processing events with unknown outcomes require reconciliation; do not automatically reclaim them or fabricate a poll reference. Dispatch reports sanitized error codes only.

After publication succeeds, the opaque reference is authoritative for poll closure. The current mapping is not consulted for that close. Thus an Admin can move future publications after unresolved publication work is reconciled without redirecting or losing a historical poll.

## Regular poll payload

Map the existing `PublishPollRequest` to `sendPoll` using the following explicit settings:

| Bot API field | Required value |
| --- | --- |
| `type` | `regular` |
| `is_anonymous` | `false` |
| `allows_multiple_answers` | `false` |
| `allows_revoting` | `true` |
| `shuffle_options` | `false` |
| `allow_adding_options` | `false` |

Sort answer options by the contract's `display_order` and pass them in that order as an array of `InputPollOption` objects containing only `text`. Telegram documents a question length of 1–300 characters, option text length of 1–100 characters, and 1–12 poll options; the DailyChallenge question-bank rule requires at least two choices, so the adapter accepts 2–12. Validate before HTTP submission and reject invalid content with a controlled permanent failure. Never silently truncate or reorder content. Do not add `correct_option_id`, explanation, quiz fields, or answer-key metadata. Follow the official [`sendPoll`](https://core.telegram.org/bots/api#sendpoll) and [`InputPollOption`](https://core.telegram.org/bots/api#inputpolloption) specifications.

Keeping option order stable makes the future `PollAnswer.option_ids` indexes map deterministically to the saved `question_options.display_order`. The adapter must not evaluate answers or update response records in DC-58. Telegram can deliver `poll_answer` updates only for non-anonymous polls sent by that bot; webhook authentication, update deduplication, identity association, and response processing remain separate work. See the official [PollAnswer](https://core.telegram.org/bots/api#pollanswer) definition.

Group members can see the poll and, because it is non-anonymous, may see voter identities and selections. The publication-time participant snapshot limits who can submit to the DailyChallenge API later; it cannot limit Telegram group visibility or enforce the Telegram voter roster. The product must disclose these privacy limits before a real group is connected.

## Durable poll reference

Reuse `message_outbox.provider_reference`; do not add a poll-delivery table for Sprint 5. The opaque string should use an explicit version and provider discriminator, for example `tg:v1:<base64url-encoded canonical payload>`. Its internal payload carries:

- Telegram bot numeric user ID from `getMe`;
- original signed 64-bit `chat_id`;
- `message_id` containing the poll;
- Telegram `poll_id`;
- `challenge_id` that was published.

The reference contains no bot token, user credentials, or participant data. It is opaque at the `MessagingProvider` boundary; it is not a bearer credential or authorization token. Before closure, the adapter verifies the version/provider discriminator, challenge ID, and current configured bot identity. A `stopPoll` request uses the stored original `chat_id` and `message_id`; the poll ID is retained for association and reconciliation. It must not look up the current group mapping to close the poll. A fake-provider reference or reference from another bot must fail closed with a sanitized configuration/reference error.

Telegram IDs and poll metadata are limited to the adapter and this durable opaque reference. A separate delivery table is unnecessary while each challenge has one poll, one publication event, one closure event, and one provider reference. Add a child table only if a concrete requirement needs multiple provider deliveries or an auditable delivery history.

## Outbox flow and lifecycle races

DC-57's database behavior remains authoritative: publication, participant snapshot, and publication event commit atomically; closure and close event commit atomically; event keys are unique; dispatcher claim commits before provider I/O; result persistence uses a separate transaction; challenge lifecycle does not depend on delivery success. A close event is claimable only after its publication event is successfully sent and has a valid persisted provider reference. DC-58 adds no code and no schema changes.

Before sending a queued poll, DC-62 performs a locked preflight for `challenge.status = published`, `now() < closes_at`, and an active approved mapping. A challenge already closed or expired is stale and must not create a new poll; record the publication as terminally unsuccessful under the existing outbox contract. The close event remains blocked because DC-57 requires successful publication and a valid persisted provider reference before closure delivery. A stale or terminally unsuccessful publication requires explicit operator resolution; it does not authorize an automatic no-op close, a fabricated reference, or a bypass of the publication gate.

If closure happens while a publication provider call is already in progress, the challenge remains closed in the database and the close outbox event waits. If Telegram accepts the poll, the dispatcher persists the reference and closure can then stop that exact poll. If publication fails with confirmed non-delivery, retry it only under the safe retry policy; the close event remains blocked until a successful publication and valid reference exist. If publication has an unknown outcome, neither publication nor closure is blindly retried; an operator reconciles first. An external Telegram side effect cannot be made atomic with a PostgreSQL transaction. If a close races after preflight, the close event still waits for the publication outcome and persisted reference. If publication is terminally unsuccessful or stale, closure remains blocked for explicit operator resolution; do not mark it delivered as a no-op.

Repeated dispatch skips sent/failed rows; concurrent dispatchers use `FOR UPDATE SKIP LOCKED`. A mapping that becomes inactive before claim prevents publication. Mapping changes cannot affect an already processing request due to the group-first lock and in-memory destination snapshot. Changing the configured token to another bot identity causes a reference identity mismatch and closure must fail closed; restoring the original bot identity is required to close the historical poll. Token rotation for the same Telegram bot identity does not alter the reference's bot ID.

The final group explanation at poll closure remains a separate product requirement and is still required regardless of participation threshold. Stopping the Telegram poll and publishing that explanation are distinct effects; DC-58 does not implement the explanation event or response processing.

## Publication and closure sequences

Publication remains a challenge-service transaction followed by an independent provider call. The dispatcher resolves and locks the approved destination in the documented group → mapping → outbox order, commits the claim, then calls Telegram. The result, including the durable poll reference, is finalized in a separate transaction.

```mermaid
sequenceDiagram
    actor Staff
    participant API as Challenge API
    participant DB as PostgreSQL
    participant D as Manual dispatcher
    participant M as Mapping repository
    participant T as Telegram Bot API
    Staff->>API: Publish challenge
    API->>DB: Lock group/challenge/catalog; stage snapshot and event
    API->>DB: Commit published state + snapshot + outbox atomically
    D->>DB: Lock group → mapping → publication outbox
    DB-->>D: Claimed event + approved destination
    D->>D: Build TelegramDispatchContext
    D->>DB: Mark processing and commit claim
    D->>T: sendPoll(request, dispatch context)
    T-->>D: message_id + poll_id
    D->>DB: Persist sent status + versioned provider_reference
```

Closure records the terminal state and close event atomically. The poll close waits for publication's durable reference and uses the original chat and message IDs even if the group mapping has since changed. DC-57's publication gate remains in force; a stale or terminally unsuccessful publication leaves closure blocked for explicit operator resolution.

```mermaid
sequenceDiagram
    actor Staff
    participant API as Challenge API
    participant DB as PostgreSQL
    participant D as Manual dispatcher
    participant T as Telegram Bot API
    Staff->>API: Close challenge
    API->>DB: Lock group/challenge; set closed and enqueue close event
    API->>DB: Commit closed state + close event atomically
    D->>DB: Check publication sent + valid provider_reference
    alt Gate satisfied
        DB-->>D: Claim close event and return original provider_reference
        D->>D: Validate challenge and configured bot identity
        D->>T: stopPoll(original chat_id, message_id)
        T-->>D: Stopped poll
        D->>DB: Mark close event sent
    else Publication terminally unsuccessful, stale, or ambiguous
        DB-->>D: Keep close event blocked
        D->>D: Require explicit operator resolution; no automatic no-op
    end
    Note over D,DB: Never fabricate a reference or blindly retry ambiguity
```

## Error, retry, and reconciliation policy

| Condition | Proposed provider/outbox behavior |
| --- | --- |
| Integration disabled, missing token, or `getMe` rejected the token | `CONFIGURATION_ERROR`; fail closed, no send |
| Unknown chat, bot removed, insufficient permission, or Telegram rejects a well-formed request | Sanitized `PERMANENT_FAILURE`; do not retry automatically |
| Invalid local poll length/count/content | Reject before request as a permanent payload failure; do not truncate |
| Telegram 429 with valid `retry_after` | `RATE_LIMITED`; return to pending at the specified nonnegative finite delay |
| Confirmed temporary non-delivery | `TEMPORARY_FAILURE`; pending with bounded backoff and same idempotency key |
| Timeout/reset after a request may have reached Telegram, malformed success response, or ambiguous server response | `UNKNOWN_DELIVERY_OUTCOME`; failed/processing for reconciliation, never blind retry |
| Unexpected exception after provider invocation | Leave `processing`; do not claim confirmed non-delivery |
| Telegram success followed by database finalization failure or process interruption | Leave `processing`; delivery may have occurred, so reconcile before recovery |

Use only the existing `pending`, `processing`, `sent`, and `failed` states. There is no external exactly-once guarantee: Telegram does not accept the outbox idempotency key as a sendPoll idempotency token. Do not automatically reclaim processing rows or resend unknown deliveries.

Minimal operator reconciliation: identify the event by internal outbox ID/idempotency key without printing secrets; verify the configured bot identity; inspect the exact intended private test group and time window to establish whether the poll was posted; if present, use the stored original chat/message/poll identity to persist or restore the reference and mark the publication sent; if absence is confirmed, record the operator decision and allow the same event key to return to pending; if the outcome cannot be established, leave it unresolved and escalate. Record who performed the recovery and why. Do not send a duplicate poll to “see if it works.” A future implementation must define a narrowly authorized audited repair command; DC-58 does not create one.

## DC-63 live validation results and reproducible procedure

The controlled end-to-end smoke test completed on 2026-12-24 using the dedicated local Supabase database, revision `0011_telegram_group_mappings`, local Supabase Auth, and a real ES256 JWT verified by the application. An active synthetic Admin and stored Admin role were verified through the authenticated API. The private test supergroup and bot identity, membership, and effective message and poll permissions were verified. The Admin-only mapping API registered and retrieved the mapping. Synthetic Grade 3 students and active memberships were created; a synthetic mathematics question progressed through draft, review, and publication. Challenge publication persisted an immutable snapshot with exactly three participants and exactly one pending publication event. Real Telegram dispatch processed one event; publication was sent in one attempt and its provider reference persisted.

Visual checks confirmed the correct poll content and option order, no correctness flag or explanation, adult participant voting, and exactly one visible poll. Authorized API closure succeeded. A fresh dispatcher process closed the original Telegram poll using the persisted reference, with one closure attempt; the original reference remained unchanged and the poll visibly stopped accepting votes. The final repeat dispatcher invocation processed zero events; publication and closure attempts remained one, delivery timestamps and provider reference remained unchanged, and no outbox events were unresolved. No separate pre-closure repeated-dispatch live test is claimed. Synthetic historical test fixtures remain in the dedicated local database; do not reset it or delete immutable challenge history.

### Minimal reproducible operator procedure

1. Use only the dedicated local Supabase instance. Verify repository/container identity, persistent volume, independently pinned PostgreSQL system identifier, loopback endpoint `127.0.0.1:55322`, and current Alembic revision. Before starting FastAPI and before every manual dispatcher invocation, establish a database connection using that process's database configuration, query the live PostgreSQL system identifier, and compare it with the independently pinned value. Scope the local database URL and local Supabase Auth origin/audience to each process; do not rely on or fall back to the normal remote development settings or modify the normal `.env`.
2. Use local Supabase Auth to create/sign in an authenticated synthetic Admin account, obtain a fresh access token, and verify it through the existing application path. Create the synthetic Admin profile and stored role, Grade 3, a test learning group, and three eligible synthetic student application records through supported procedures. Teacher and student login accounts are not required for this live Admin-driven scenario. Keep credentials and tokens out of command arguments and logs.
3. Verify bot identity and the exact private destination, ensure no active webhook, and verify bot membership and poll permission. After confirming the bot is dedicated to isolated testing, register the destination through the Admin-only `PUT /api/v1/groups/{group_id}/telegram-mapping` API. Verify the response, active local mapping association, and authorized `GET` result.
4. Through authenticated APIs, create/review/publish one synthetic question and challenge. Verify the immutable three-student snapshot and confirm the intended publication is the only unresolved dispatchable event before invoking the one-shot dispatcher. Keep all database-writing and dispatching processes serialized; do not run another dispatcher or any other database writer during the smoke test. Verify sent status, one attempt, and persisted provider reference. Inspect the private poll for the expected content/order, no answer or explanation, adult voting, and exactly one poll.
5. Close the challenge through the authorized API. Before dispatching closure, confirm the intended closure is the only unresolved dispatchable event. Start a fresh Python dispatcher process with process-scoped local database and Supabase Auth configuration, repeat the pinned-identity check through its database connection, and verify the original poll closes, closure is sent once, and the original reference is preserved. For the final repeat, start another fresh dispatcher process, scope the same local configuration again, and verify zero events, unchanged attempts/timestamps, and zero unresolved events. Do not run concurrent dispatch or database-writing processes at any point. Stop the temporary API process.

Codex could not access Docker Engine or the uv cache; the operator performed these checks locally in PowerShell with the existing virtual environment and standard-library diagnostics. Environment troubleshooting included a group spelling mismatch, historical group migration, fresh Admin authentication after an unauthenticated request, and PowerShell error-handling adjustments for Supabase CLI optional-service warnings. No application logic, migration, dependency, or infrastructure changes were needed. Final regression checks are separate from this live smoke test. Automated tests use mocked Telegram transport and never make live Telegram requests. Do not record IDs, credentials, provider references, cluster identifiers, passwords, JWTs, or personal information. On ambiguous delivery or finalization, stop for operator reconciliation; never blindly resend a poll.

Final regression validation after the DC-63 guarded test correction: `uv lock --check` passed; Ruff lint and format checks passed; ordinary pytest passed with 355 passed and 82 skipped; the guarded PostgreSQL suite passed with 81 passed and 356 deselected. Destructive tests remained disabled. The integration regression confirms a post-closure repeat leaves provider calls, delivery state, attempt counts, sent timestamps, and provider references unchanged.

## DC-64 approved inbound response and identity design; DC-65 through DC-68 implemented

The approved design is recorded in [ADR-011](decisions/ADR-011-secure-inbound-responses-and-student-identity-linking.md), [Database Design](04-Database-Design.md#dc-64-inbound-response-schema-implemented-through-dc-68), and the ERD overlay in [Database ERD](05-Database-ERD.md#dc-64-inbound-response-architecture-overlay). DC-65 implements the disabled-by-default authenticated webhook, the `messaging_inbound_updates` table in migration `0012_messaging_inbound_updates`, and an explicit one-shot claim handoff. DC-66 through DC-68 implement the other five ADR-011 tables, student identity linking, poll association, response history, and atomic answer processing.

Identity linking and revocation are Admin-only in the approved POC. Admin independently verifies the intended participant and privately delivers a one-time 15-minute deep-link credential stored as a keyed digest only. Enforce at most five attempts per request and five attempts per provider user per 15 minutes. Private `/start` proves control of the Telegram account; usernames, names, chat titles, or a supplied Telegram ID never establish identity. Identity validity is evaluated at immutable inbox `received_at`: verification must strictly precede receipt, and receipt must strictly precede revocation. Equal timestamps fail closed. A delayed pre-revocation receipt may process after identity revocation; a pre-verification or at/after-revocation poll receipt is rejected. Separately, identity creation requires the link request still be `pending` at consume time. Revoked/superseded, attempt-locked, consumed, and terminally expired requests cannot create or restore an identity, regardless of when proof arrived. Relinking requires fresh proof and a new row. POC policy prohibits assigning a provider identity to a different student, including after revocation. Student Supabase Auth accounts are not required. Teachers do not issue or revoke links in this POC.

The implemented webhook requires the ASGI request scheme to be HTTPS and a dedicated `X-Telegram-Bot-Api-Secret-Token`, compared in constant time. Forwarded headers do not establish HTTPS. Secret material stays in server-side secret configuration, separate from the bot token. Requests are strict JSON with a 16 KiB cap. Only `poll_answer` and private `/start` linking messages are normalized into inbox rows; private-start payloads retain the canonical verified provider user ID and keyed credential digest, never the plaintext credential. Authenticated unsupported kinds and malformed supported events receive HTTP 200 without insertion. A supported valid event samples PostgreSQL `clock_timestamp()` after account-lock waits and immediately before inbox insertion; its `received_at` is durable only if that transaction commits and never changes on redelivery. A database failure returns non-2xx to permit Telegram retry. No raw Telegram body or profile names/usernames are retained. Quarantined events keep their minimized normalized payload until reviewed disposition. Synchronous database intake runs in the thread pool. No setWebhook request is made by DC-65.

An inbound poll answer is correlated by `(provider, original bot account ID, poll ID)` to a normalized association created atomically with the successful publication outbox reference. Closure continues to use the original `message_outbox.provider_reference`; current group mappings are not consulted. The resolver decodes that stored reference and verifies its challenge, bot, poll, chat, and message identifiers against the association. If an answer arrives while a publication is processing, it returns to pending with its receipt and minimized payload intact under bounded backoff; absent, failed, ambiguous, or mismatched references are quarantined after retries or immediately when irrecoverable. The association freezes the exact ordered question-option IDs sent. A verified active external identity plus the existing composite publication participant key `(challenge_id, student_id)` is required. Unsupported anonymous `voter_chat`, unknown identities, and invalid option indexes fail closed. Empty option selections become withdrawal intents. The manual processor writes current response, immutable history, and terminal inbox state in one transaction. DC-83 records validated stale sequences without applying them to current response state, then inserts due finalizations only after relevant pending, processing, quarantined, proof, and sequence-ambiguity evidence is resolved. It exposes no response API.

### Implemented receipt and manual handoff sequence

```mermaid
sequenceDiagram
    participant TG as Telegram Bot API
    participant WH as Implemented webhook adapter
    participant DB as PostgreSQL inbox
    participant OP as Manual one-shot handoff
    TG->>WH: HTTPS Update + secret header
    WH->>WH: Authenticate, bound body, normalize allowlisted fields
    WH->>DB: Insert provider/bot/update dedupe row
    DB-->>WH: Commit durable receipt (or existing duplicate)
    WH-->>TG: Empty 200 after commit
    OP->>DB: Claim bounded rows with SKIP LOCKED
    OP->>DB: Record downstream_not_implemented with claim token
    Note over OP,DB: Leave event processing; no identity or response is finalized
```

### Proposed identity-link sequence

```mermaid
sequenceDiagram
    actor Admin
    participant API as Authenticated staff API
    participant DB as PostgreSQL
    actor Student as Student using Telegram
    participant Bot as Telegram bot
    participant WH as Proposed webhook adapter
    participant OP as One-shot processor
    Admin->>API: Issue link for internal student
    API->>API: Verify JWT, active profile and stored Admin role
    API->>DB: Lock student, retire prior pending request, store digest/expiry
    DB-->>API: Commit request
    API-->>Admin: Return one-time deep link (no-store, not logged)
    Student->>Bot: Open private chat with /start payload
    Bot->>WH: Authenticated webhook Update
    WH->>DB: Durably dedupe minimized private-start event
    DB-->>WH: Commit receipt
    WH-->>Bot: Empty 200 after commit
    OP->>DB: Claim link event
    OP->>DB: Lock student then request; consume once and create verified identity
    Note over Student,Bot: Webhook response exposes no student or roster details; any private confirmation is separate future behavior
```

Telegram's official [`PollAnswer`](https://core.telegram.org/bots/api#pollanswer) contains poll identity, optional `user` or `voter_chat`, zero-based `option_ids`, and persistent `option_persistent_ids`; both are empty on retraction. It contains no vote timestamp. The successful poll response contains each [`PollOption.persistent_id`](https://core.telegram.org/bots/api#polloption). Persist those IDs mapped to the frozen ordered question-option UUID array. At intake, `option_ids` map by position and `option_persistent_ids` map by persistent ID; both arrays must resolve to identical UUIDs in the same order. `Update.update_id` normally increases and supports ordering, but after at least a week without updates Telegram may choose a random next ID. A local seven-day receipt gap is not proof of reset; it raises a sticky account-level ambiguity marker. While a boundary marker remains unresolved in quarantined inbox rows, every subsequent poll-answer receipt for the account is quarantined; higher IDs cannot silently clear it. Only independent evidence and reviewed reconciliation may disposition affected rows, clear the marker, and establish a new epoch. Within a confirmed epoch, ordinary lower/equal out-of-order values are stale only relative to that student's current response; the event may still be eligible for another student's first response. Such stale delivery does not create an ambiguity marker. Missing sequence or an ambiguous boundary quarantines poll answers. Idempotent private identity-link events do not require response ordering. The early-close cutoff compares immutable `received_at` with the database-sampled `closed_at`: a pre-cutoff receipt remains eligible even if committed/processed later, while equality or later receipt is rejected. DC-68 evaluates correctness server-side. The approved POC participation policy is a configurable threshold with a 60% default, distinct current answered-participant counting, withdrawal removal from the numerator, and a required final group explanation at closure. Threshold evaluation/events and explanation delivery remain implementation work beyond DC-69. A database-only processor retries safe transactions; it does not run as a worker.

The proposed cutoff uses `received_at < min(closes_at, closed_at when closed)`. `received_at` is PostgreSQL `clock_timestamp()` sampled immediately before inbox insertion and becomes durable only if the receipt transaction commits. A pre-cutoff sample can be processed after closure; an update sampled at or after deadline/close is rejected, including equality. The database wall-clock ordering of receipt and close samples is authoritative for concurrent early closure. Non-anonymous poll identity and vote selection may be visible to group members; any live validation must use synthetic student records and consenting adults only. DC-68 correctness evaluation is server-side. The approved POC policy uses a configurable 60% default threshold over the immutable publication-participant count, counts distinct current `answered` responses, removes retractions from the numerator, and requires a final group explanation at closure regardless of threshold attainment. Evaluation/events and explanation delivery remain implementation work deferred beyond DC-69.

The design does not change the current Telegram webhook or long-polling configuration. Telegram documents that webhook and `getUpdates` are mutually exclusive; `setWebhook` can specify `secret_token` and `allowed_updates`. Webhook registration is a future explicit operational action. See the [official Bot API Update](https://core.telegram.org/bots/api#update), [PollAnswer](https://core.telegram.org/bots/api#pollanswer), and [setWebhook](https://core.telegram.org/bots/api#setwebhook) definitions.

### DC-67 poll association and answer resolution

Successful `sendPoll` responses provide the original bot, poll, chat, and message identifiers plus persistent option IDs. The outbox result transaction stores those values, the exact `PublishPollRequest` option order, and persistent-ID-to-option UUID mappings in `provider_poll_associations` while it records the existing opaque `provider_reference` and sent status. The provider reference remains the closure source. An incomplete or invalid Telegram success result is treated as an unknown delivery outcome and is not automatically retried.

The one-shot inbound processor looks up an answer by provider, original bot account, and original poll ID. It does not consult a current group mapping and does not invent an association when one is missing. When any publication is still processing and no association is visible, it returns the inbox row to pending with a bounded delay, preserving the original `received_at` and minimized payload. It quarantines an absent association after retry exhaustion or when no publication is in flight. Failed, ambiguous, malformed, or mismatched stored references are quarantined immediately with payload retained. It resolves the provider user through a verified identity valid at immutable `received_at`, requires the challenge's `challenge_participants` snapshot row, checks frozen positional and persistent option mappings, and enforces `received_at < closes_at` and (for early closure) `received_at < closed_at`. Equality fails closed. Empty selections become withdrawal intents. DC-68 revalidates the claim and writes the current response, immutable history, and terminal inbox state atomically. Correctness is derived from the private selected option only inside the server and is not included in the intent, webhook response, or logs.

## Sprint 5 security and test constraints

- Verify Supabase JWTs and stored active Admin/Teacher roles; enforce Admin mapping confirmation and Teacher ownership on every read/write.
- Keep server calls HTTPS-only and redact token-bearing URLs. Store the bot token only in a server-side secret store.
- Enable RLS and revoke direct browser-role grants on the proposed mapping table.
- Do not include correctness, explanations, student lists, user IDs, or unnecessary personal data in open poll content or logs.
- Use explicit test opt-in, private test groups, synthetic data, and adult test participants only. Ordinary unit tests must use the fake and make no Telegram network call.
- Real student onboarding, Telegram identity registration, webhooks, vote processing, scoring, threshold configuration/evaluation, and Quiz mode implementation are out of scope for DC-58. Quiz mode remains a possible future standalone practice/assessment enhancement.

## DC-69 automated validation and DC-70 live gate

The guarded composite regression `test_dc69_link_publication_and_response_flow_uses_mocked_transport` covers synthetic Admin-issued link credentials, private-start receipt and processing, a published challenge with its eligible participant snapshot, Telegram poll publication and persisted association through a mocked Bot API transport, then an answer, changed answer, withdrawal, duplicate receipt, and stale update. It also exercises DC-73's earlier-proof case: the vote defers with minimized payload retained while the matching private proof is pending, then processes after that proof completes. The regression verifies server-side correctness internally, current response/history state, terminal inbox payload clearance, and a fresh dispatcher instance making no repeated publication call. The focused regression `test_dc69_terminal_duplicate_replay_uses_separate_guarded_process` commits isolated synthetic fixtures, processes a poll answer, then starts a separate OS process that independently validates the pinned local database identity, submits the same receipt as a duplicate, and calls the existing inbound dispatch entry point. It compares current response fields and timestamps, derived correctness, every history row and timestamp, and the terminal inbox state before and after replay. These committed synthetic fixtures are retained in the dedicated local database; no append-only history cleanup is attempted. Existing regressions cover Admin authorization, webhook authentication, unknown and ineligible or revoked identities, invalid option mappings, late and expired receipts, sequence ambiguity, and atomic response/history/inbox persistence. DC-73 settlement blocks on in-window processing receipts and atomically writes a scoring-v1 settlement and participant ledger rows after final response/history evidence is valid. Ordinary pytest remains network-free.

Live inbound validation has not been performed. The product owner approved deferring it on 2026-12-28 because a protected HTTPS endpoint, verified dedicated private test bot/group, and recoverable existing webhook configuration were unavailable. DC-70, under Testing, Security & Deployment, is the mandatory live validation gate before the student pilot. Until its prerequisites are verified and the operator explicitly approves the action, stop before `setWebhook`, public ingress, a live Telegram call, or a change to any existing webhook. A tunnel is not an acceptable substitute.

DC-69 automation passed on the verified dedicated local PostgreSQL instance at revision `0016_challenge_responses_history`; metadata consistency passed and destructive tests were disabled. Ordinary pytest reported 408 passed and 123 guarded skips; the guarded PostgreSQL runner reported 122 passed and 409 deselected. Live inbound validation has not been performed, and no Telegram call, webhook registration/change, or public ingress was used. DC-70 tracks the live gate; automated success does not satisfy or waive it.

Before requesting live-smoke approval, an operator must verify all of the following:

1. Use a dedicated private test bot and private test group with no unrelated users or traffic. Use synthetic DailyChallenge students and consenting adult Telegram accounts only.
2. Provide an approved HTTPS endpoint with a valid publicly trusted certificate and a documented TLS proxy configuration that makes the ASGI request scheme `https`. Keep the application webhook disabled until the endpoint and secret are configured.
3. Generate a webhook secret separately from the Bot API token and HMAC pepper. Store it only in protected server configuration; never paste it into a command, PR, test output, or log.
4. Before any webhook change, inspect `getWebhookInfo` and privately record the current URL, allowed update types, connection settings, pending count, and error state. `getWebhookInfo` does not return the current `secret_token`; recover that value and any other omitted setting from the protected operator secret store. If the exact prior configuration cannot be recovered, or pending updates cannot be safely preserved, do not change the webhook.
5. Set `allowed_updates` explicitly to `["poll_answer", "message"]`, use `drop_pending_updates=false`, and keep the test bot's existing state available for restoration. A nonzero or unexplained pending count is a stop condition until an operator reconciles it. Do not switch the bot to `getUpdates` during webhook use.
6. Capture the exact prior webhook configuration and secret securely before the approved test. Restore that configuration after the test with `drop_pending_updates=false`; if the bot had no webhook, remove the temporary one without dropping pending updates. Recheck webhook status and pending count. If restoration or reconciliation is uncertain, stop and escalate instead of retrying a registration.

The test script never performs these Telegram operations. Telegram documents that `setWebhook` can drop pending updates when requested, while `getWebhookInfo` reports the pending count and allowed update types but not the secret. See [setWebhook](https://core.telegram.org/bots/api#setwebhook) and [getWebhookInfo](https://core.telegram.org/bots/api#getwebhookinfo).

DC-78 sends the frozen poll deadline as Telegram `close_date` for new-policy publications. The worker validates the original deadline before claim commit; if fewer than five seconds remain, it does not call Telegram. The poll question includes the revision window and latest-valid-answer instructions. Legacy payloads omit `close_date`. No closure orchestration is included.
