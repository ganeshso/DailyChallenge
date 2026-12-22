# ADR-010: Telegram Integration and External Identity Mapping

- Status: Accepted; bot connectivity, Admin-confirmed group mapping, Telegram messaging provider, and manually invoked locked outbox dispatch are implemented by DC-59 through DC-62.
- Date: 2026-12-22
- Depends on: [ADR-002](ADR-002-messaging-abstraction.md), [ADR-009](ADR-009-challenge-lifecycle-and-outbox.md), DC-56 provider contracts, and DC-57 transactional outbox.

## Context

Daily Challenge has a provider-independent poll/message contract and a manually invoked transactional outbox dispatcher. Telegram is the proposed first real messaging provider for outbound poll publication and closure. The challenge domain must not acquire Telegram identifiers or transport behavior, and a PostgreSQL transaction cannot atomically commit a Telegram side effect.

DC-58 recorded the adapter, bot configuration, mapping, delivery rules, and security limits. DC-59 implements disabled-by-default bot settings and explicit `getMe` connectivity. DC-60 adds Admin-confirmed group mapping and registration verification in revision `0011_telegram_group_mappings`. DC-61 implements poll publication, poll closure, and approved group messages behind the existing provider contract. DC-62 implements one-shot manual dispatch with group-first destination capture and the existing DC-57 outbox transaction boundaries.

## Decisions

### Provider boundary and bot configuration

- `TelegramMessagingProvider` implements the existing provider-independent `MessagingProvider` protocol in `app.modules.messaging.providers.telegram`. Keep Bot API IDs, HTTP requests/responses, and error decoding inside `app.modules.messaging`; challenge services continue to write logical provider-neutral outbox events. Its optional internal `TelegramDispatchContext` does not alter the protocol request or outbox payload. DC-62 supplies this context after capturing the active destination under group → mapping → publication outbox locks; the provider uses the captured chat ID without a second mapping lookup. Direct provider calls resolve an active mapping in a short read session closed before HTTP I/O.
- Keep the bot disabled by default. DC-59 implements `DAILY_CHALLENGE_TELEGRAM_ENABLED=false`, optional `DAILY_CHALLENGE_TELEGRAM_BOT_TOKEN` as `SecretStr`, and bounded `DAILY_CHALLENGE_TELEGRAM_TIMEOUT_SECONDS` (default 10 seconds, accepted range 1–30 seconds). Token presence and format are checked at the explicit Telegram operation boundary so disabled integration does not block core application startup.
- DC-59 provides the manual command `uv run python -m app.modules.messaging.telegram_check` from `apps/api`. It accepts no arguments and reports only a numeric bot ID or a sanitized error code. DC-61 uses the same HTTPS host, verified TLS, disabled redirects and configured timeout for `sendPoll`, `stopPoll`, and `sendMessage`. Do not call Telegram at application startup or in ordinary automated tests. Sanitize all errors. Confirmed non-delivery failures may be retried through the outbox policy; timeouts, malformed success responses and uncertain server outcomes are `unknown_delivery_outcome` and must not be blindly retried.

### Group mapping and approval

- Implement one API-owned `telegram_group_mappings` row per internal learning group and one row per Telegram group/supergroup in DC-60. Store a UUID, restrictive learning-group FK, signed 64-bit Telegram chat ID, active/inactive registration status, confirming Admin profile FK, and created/updated timestamps. Named unique constraints cover internal group and Telegram chat; the status check, audit trigger, RLS, and revoked `PUBLIC`, `anon`, and `authenticated` grants are in revision `0011_telegram_group_mappings`. See [Database Design](../04-Database-Design.md) and [Database ERD](../05-Database-ERD.md).
- A Teacher may identify the target and add the bot, but an Admin independently confirms that it is the intended recipient. The backend verifies group/supergroup type, bot identity, current membership, and poll-send permission before persisting an active mapping. Bot membership is not proof of teacher ownership.
- Admins manage mappings. Teachers may view mappings only for groups they own. Students and unauthenticated users have no mapping access.
- DC-60 provides `GET`, `PUT`, and `DELETE /api/v1/groups/{group_id}/telegram-mapping`. PUT is Admin-only and verifies getMe, getChat and getChatMember before writing; the registering profile comes from the authenticated active profile. DELETE soft-deactivates. No automated Teacher ownership verification is provided.
- Mapping writes perform Telegram calls outside a write transaction, then acquire the learning-group, mapping, and publication-outbox locks in that order. They compare pre-verification state and reject stale changes. Pending, processing, and failed `unknown_delivery_outcome` publication rows block mapping changes. Telegram permissions can change after verification; future dispatch must fail closed when sendPoll is no longer permitted.
- Serialize destination selection and mapping edits with the order learning group → mapping → publication outbox. DC-62 must acquire the group and mapping locks before it locks and claims the publication outbox row. It captures the approved destination in an internal, call-scoped `TelegramDispatchContext` and passes that context alongside the unchanged provider-neutral `PublishPollRequest`. The destination is not added to the request or persisted event payload. After claim commit, the adapter must use the captured context and must not re-resolve the mapping. Mapping edits are rejected while the group's publication event is pending, processing, or unresolved after an ambiguous outcome. A later closure always uses the original persisted poll reference, never the current mapping.

### Poll type, eligibility, and privacy

- Sprint 5 uses Telegram Regular Poll mode only, with `is_anonymous=false`, `allows_multiple_answers=false`, `allows_revoting=true`, `shuffle_options=false`, and `allow_adding_options=false`. Preserve option order. Validate Telegram limits and reject incompatible content without truncation. Never send answer keys, explanations, student lists, or unnecessary personal information.
- Non-anonymous polls can expose voter identity and selections to group members. The publication-time participant snapshot constrains future DailyChallenge response eligibility but cannot limit Telegram visibility or voters. Disclose that limitation before connecting a group. Real Sprint 5 testing is explicitly opted in and limited to private test groups, synthetic data, and adults.
- Telegram Quiz mode is a potential future enhancement for standalone practice and assessments. It is not used for Daily Challenge in Sprint 5 and does not justify transmitting answer keys in the current integration.
- Group explanation participation is configurable with a 60% default. Future response processing counts distinct eligible students in the frozen publication-time participant snapshot who have a valid current response. Required count rounds upward: `ceil(snapshot_count * configured_threshold)`. This decision changes only the threshold explanation; the final group explanation at poll closure remains required regardless of threshold. Threshold configuration/evaluation and explanation processing are not implemented by DC-58.

### Durable reference and outbox

- Reuse nullable `message_outbox.provider_reference`. Proposed reference is versioned/provider-discriminated and carries original bot identity, chat ID, message ID, poll ID, and challenge ID. It contains no credential and is opaque to the provider-neutral interface. Validate its challenge and bot association before closure.
- Telegram `stopPoll` uses the stored original chat and message IDs. Do not resolve the current group mapping when closing a historical poll. A separate poll-delivery table is not needed while a challenge has one publish event, one close event, and one durable reference.
- Preserve DC-57 transaction boundaries: publication plus snapshot plus event are atomic; closure plus event are atomic; claim commits before provider I/O; results save in a separate transaction. No Telegram call occurs inside a lifecycle transaction.
- Preflight a queued publication against current challenge state, deadline, and active mapping. Do not publish a challenge known to be closed or expired; treat that publication as stale/terminally unsuccessful. Preserve DC-57's gate: a close event is claimable only after successful publication with a valid persisted provider reference. If publication is terminally unsuccessful or stale, keep closure blocked for explicit operator resolution. Do not automatically treat closure as a no-op or bypass this gate. Concurrent closure during a Telegram call leaves closure queued until publication is reconciled and the reference is persisted.
- An external Telegram side effect cannot be made atomic with PostgreSQL and Telegram does not accept the outbox idempotency key for `sendPoll`; do not claim exactly-once delivery. Unknown outcomes, unexpected exceptions, and database failure after Telegram success must not be blindly retried. Never fabricate a provider reference to release closure.

### Errors and operator reconciliation

- Missing/disabled credentials and confirmed invalid bot identity map to sanitized `CONFIGURATION_ERROR`; invalid chat, permissions, or request rejected by Telegram map to a permanent failure; 429 `retry_after` maps to `RATE_LIMITED` with the validated delay; only confirmed temporary non-delivery may return to pending.
- A timeout or transport exception after Telegram may have accepted `sendPoll`, an unexpected exception after invocation, or failure to persist a successful response is ambiguous. Leave the event processing or in an explicitly nonretryable unknown state for manual reconciliation. Do not treat uncertainty as confirmed non-delivery.
- A minimal operator procedure verifies the correct bot, examines the exact intended private test group and time window, then either records the discovered poll reference or requeues the same event only after absence is established. If the outcome remains unknown, leave it unresolved and escalate. A later implementation must provide a narrowly authorized, audited repair operation; DC-58 does not implement one.

## Consequences

- Telegram-specific identity and transport remain behind the messaging boundary while existing provider-neutral challenge/outbox behavior remains intact.
- The proposed mapping protects recipient authorization and makes destination changes explicit. The persisted provider reference preserves closure even after the current mapping changes.
- Non-anonymous group polls have inherent identity and visibility exposure; product consent and restricted test groups are required.
- There is no exactly-once remote-delivery guarantee. Processing events may need operator reconciliation after uncertain outcomes.
- Quiz mode, webhooks, response processing, scoring, threshold implementation, explanation delivery, schedulers, and worker services remain future implementation work. The dispatcher is explicitly invoked once per command; no background process is configured. Automated checks use synthetic identifiers and mocked Telegram responses; no live Telegram calls are performed by tests.

## Official API reference

The fields, limits, and operation semantics follow Telegram's [Bot API documentation](https://core.telegram.org/bots/api), including [`sendPoll`](https://core.telegram.org/bots/api#sendpoll), whose `options` value is an array of [`InputPollOption`](https://core.telegram.org/bots/api#inputpolloption) objects carrying only `text` for this integration, [`stopPoll`](https://core.telegram.org/bots/api#stoppoll), [`getMe`](https://core.telegram.org/bots/api#getme), and [`PollAnswer`](https://core.telegram.org/bots/api#pollanswer).
