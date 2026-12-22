# Telegram Integration

## Status and scope

DC-56 implements the provider-independent `MessagingProvider` contracts. DC-57 implements the transactional outbox and manually invoked dispatcher. DC-58 proposes the Telegram adapter, secure configuration, and Admin-approved group mapping; it adds documentation only. No Telegram adapter, bot configuration, mapping table, endpoint, migration, webhook, scheduler, or live provider call is implemented.

Regular Poll mode is the only challenge poll mode for Sprint 5. Telegram Quiz mode is a possible future enhancement for standalone practice and assessments, with a separate product and privacy review. Do not send correctness identifiers or explanations to Telegram for Sprint 5 challenges.

## Proposed component boundary

`ChallengeService` continues to call only provider-independent challenge and outbox repositories. Publication commits the challenge state, complete participant snapshot, and provider-neutral outbox event together. Closure commits the lifecycle transition and close event together. The manual dispatcher claims and commits work, then injects `TelegramMessagingProvider`; no Telegram request occurs inside either lifecycle transaction.

The adapter owns Telegram HTTP transport, signed 64-bit chat IDs, Bot API response types, Bot API errors, mapping resolution, and parsing of the opaque provider reference. A proposed `TelegramGroupMappingRepository` supplies only an Admin-confirmed active destination. Challenge services and the provider-neutral `PublishPollRequest` never receive Telegram IDs.

```mermaid
graph LR
    Staff[Admin or Teacher] --> ChallengeService[Challenge service]
    ChallengeService -->|atomic transaction| Outbox[(message_outbox)]
    Operator[Explicit manual operator] --> Dispatcher[Outbox dispatcher]
    Dispatcher -->|claim and commit first| Provider[MessagingProvider]
    Provider --> Adapter[TelegramMessagingProvider - proposed]
    Adapter --> MappingRepo[Telegram mapping repository - proposed]
    MappingRepo --> Mapping[(telegram_group_mappings - proposed)]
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
  providers/telegram.py       # proposed TelegramMessagingProvider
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

Follow the existing Pydantic settings conventions in `app.core.config`, but add these settings only in a later implementation story:

| Proposed setting | Default and rule |
| --- | --- |
| `DAILY_CHALLENGE_TELEGRAM_ENABLED` | `false`; fail closed when disabled |
| `DAILY_CHALLENGE_TELEGRAM_BOT_TOKEN` | Required only when enabled; server-side secret storage only |
| `DAILY_CHALLENGE_TELEGRAM_TIMEOUT_SECONDS` | Proposed default `10`, validated within `1..30` seconds |

Use Telegram's official HTTPS Bot API endpoint and POST JSON bodies. Telegram's token is part of the request URL format, so redact the complete URL from HTTP client logs, traces, exceptions, and metrics. Disable request/response body logging and avoid redirects that could forward a credential-bearing URL. Do not put the token in source control, frontend configuration, database rows, poll references, or user-visible errors.

Connectivity validation is an explicit operator action that calls `getMe` and reports only a sanitized success or failure and the bot's nonsecret numeric identity. Do not call Telegram at application startup, in ordinary unit tests, or merely because a setting is present. Real-provider tests need explicit opt-in and private test groups only.

## Telegram group registration and authorization

### Proposed registration workflow

1. A Teacher identifies the intended Telegram group for a learning group and adds the bot to that Telegram group.
2. The Teacher submits the intended internal group and Telegram group to an Admin through a future staff flow. Teacher ownership of the internal learning group is checked server-side.
3. An Admin independently confirms that the external chat is the intended recipient for that internal group. A Teacher cannot self-approve a destination.
4. The server uses `getMe`, `getChat`, and `getChatMember` to validate the configured bot identity, ensure the target is a group or supergroup, confirm the bot is currently a member, and check the permissions needed to send polls. Reject channels, private chats, unknown groups, left/kicked bots, and insufficient permissions.
5. The service persists the mapping as active and records the confirming Admin. Bot membership by itself proves neither teacher ownership nor that the group is the correct recipient.

Admins can confirm, deactivate, and change mappings. Teachers can view mapping status only for owned learning groups; they cannot approve or redirect one. Students and unauthenticated callers cannot manage or read mappings. Every route must use a verified Supabase JWT, active profile, stored role, and resource-level authorization.

### Proposed schema

The complete proposed table and ERD are in [Database Design](04-Database-Design.md) and [Database ERD](05-Database-ERD.md). The table is messaging-owned and includes a UUID primary key, restrictive FK to `learning_groups`, unique internal group and Telegram chat IDs, signed 64-bit Telegram chat ID, active/inactive status, confirming Admin profile FK, and created/updated audit timestamps. Enable RLS, add no browser policies, and revoke direct `PUBLIC`, `anon`, and `authenticated` privileges. DC-58 does not create a SQLAlchemy model or migration.

### Mapping changes and event routing

Do not allow a mapping change to redirect an already queued publication. A future dispatcher integration must claim a Telegram-bound event using a transaction that locks the internal group first, the mapping second, and the outbox row third. It checks the challenge is still publishable and the mapping is active, snapshots the chosen chat ID into the in-memory claimed request, marks the outbox row processing, then commits before Bot API I/O. Mapping changes use the same group-first lock order and are rejected while a publication event is pending, processing, or has an unresolved ambiguous outcome. This serializes destination selection with mapping edits without storing Telegram IDs in the provider-neutral event payload.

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

Sort answer options by the contract's `display_order` and pass them in that order. Telegram documents a question length of 1–300 characters, option text length of 1–100 characters, and 1–12 poll options; the DailyChallenge question-bank rule requires at least two choices, so the proposed adapter accepts 2–12. Validate before HTTP submission and reject invalid content with a controlled permanent failure. Never silently truncate or reorder content. Do not add `correct_option_id`, explanation, quiz fields, or answer-key metadata. The [official `sendPoll` specification](https://core.telegram.org/bots/api#sendpoll) is authoritative for API fields and limits.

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

DC-57's database behavior remains authoritative: publication, participant snapshot, and publication event commit atomically; closure and close event commit atomically; event keys are unique; dispatcher claim commits before provider I/O; result persistence uses a separate transaction; challenge lifecycle does not depend on delivery success. DC-58 adds no code and no schema changes.

Before sending a queued poll, future code performs a read/lock preflight for `challenge.status = published`, `now() < closes_at`, and an active approved mapping. A challenge already closed or expired is known stale and must not create a new poll. Mark a confirmed stale publication as a terminal safe failure; never send it merely because the outbox row is pending. A close event can call `stopPoll` only after its publication event is sent with a valid reference. If no poll was ever delivered, the close event is a no-op requiring a known no-poll outcome; it must not invent a reference.

If closure happens while a publication provider call is already in progress, the challenge remains closed in the database and the close outbox event waits. If Telegram accepts the poll, the dispatcher persists the reference and closure can then stop that exact poll. If publication fails with a confirmed non-delivery, it may be retried only under the safe retry policy; the close event remains blocked until success. If publication has an unknown outcome, neither publication nor closure is blindly retried; an operator reconciles first. Known stale publication is prevented by preflight, but an external Telegram side effect cannot be made atomic with a PostgreSQL transaction. A closure can race after preflight and before `sendPoll`; the close event still waits for the resulting reference and attempts to stop the poll.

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
    D->>DB: Lock group → mapping → outbox; verify current state and destination
    D->>DB: Mark processing and commit claim
    D->>T: sendPoll (regular, nonanonymous)
    T-->>D: message_id + poll_id
    D->>DB: Persist sent status + versioned provider_reference
```

Closure records the terminal state and close event atomically. The poll close waits for publication's durable reference and uses the original chat and message IDs even if the group mapping has since changed.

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
    D->>DB: Claim close event after publication reference is available
    DB-->>D: Original versioned provider_reference
    D->>D: Validate challenge and configured bot identity
    D->>T: stopPoll(original chat_id, message_id)
    T-->>D: Stopped poll
    D->>DB: Mark close event sent
    Note over D,DB: Unknown remote outcome stays unresolved for operator reconciliation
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

## Sprint 5 security and test constraints

- Verify Supabase JWTs and stored active Admin/Teacher roles; enforce Admin mapping confirmation and Teacher ownership on every read/write.
- Keep server calls HTTPS-only and redact token-bearing URLs. Store the bot token only in a server-side secret store.
- Enable RLS and revoke direct browser-role grants on the proposed mapping table.
- Do not include correctness, explanations, student lists, user IDs, or unnecessary personal data in open poll content or logs.
- Use explicit test opt-in, private test groups, synthetic data, and adult test participants only. Ordinary unit tests must use the fake and make no Telegram network call.
- Real student onboarding, Telegram identity registration, webhooks, vote processing, scoring, threshold configuration/evaluation, and Quiz mode implementation are out of scope for DC-58. Quiz mode remains a possible future standalone practice/assessment enhancement.
