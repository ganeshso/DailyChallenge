# Messaging Abstraction

## Provider boundary

DC-56 implements `app.modules.messaging.provider.MessagingProvider`, a provider-neutral asynchronous `Protocol` with `publish_poll`, `close_poll`, `send_group_message`, and `send_private_message`. Each accepts a validated Pydantic request contract and returns a typed result. The requests use logical challenge, group, question, option, and student UUIDs, while provider poll/message references are opaque strings. No provider registry or production provider is configured by this story.

`PublishPollRequest` is an allowlisted student-visible projection: question text and ordered option IDs, text, and display order only. Pydantic rejects extra fields at the top level and on nested options, including correctness flags and explanations. Callers must construct this projection explicitly; they must not serialize staff question responses or ORM objects. Group/private message requests accept rendered text; deciding when explanation text may be sent remains business-layer responsibility.

## Failure and retry semantics

`MessagingProviderError` exposes a stable code and sanitized message. Temporary failures and rate limits are retryable; rate limits may include a nonnegative retry delay. Permanent and configuration failures are not retryable. `unknown_delivery_outcome` is deliberately not marked safe to retry: a timeout or lost response may follow successful delivery. A future outbox worker must reuse the same idempotency key and apply provider-specific reconciliation policy; the abstraction cannot promise exactly-once remote delivery.

## Fake provider

`FakeMessagingProvider` implements the interface without network access, credentials, or additional dependencies. Its state and call records are local to each instance. References are deterministic for the same operation and idempotency key. Equivalent requests with the same key return the original result marked deduplicated; conflicting reuse raises a sanitized idempotency conflict. Controlled failures can be queued with `fail_next`; an ambiguous outcome records a possible delivery, and a same-instance retry with the same key returns the recorded result without another logical delivery. Poll close is repeatable with the same key; an unknown reference is a controlled permanent error. All in-memory state is lost when the instance exits, so this is not durable outbox storage or a claim about Telegram/WhatsApp guarantees.

The fake is a test seam, not an automatic production transport. DC-57 is responsible for explicit local provider wiring and for coupling outbox events to challenge publication/closure transactions. Until then, challenge publication and first-time closure remain fail-closed with HTTP 503.

## Deferred work

Telegram and WhatsApp adapters, credentials and identity mapping, webhook normalization, inbound processing, durable outbox persistence, workers, retry scheduling, and explanation-release rules are not implemented here. See [Telegram Integration](08-Telegram-Integration.md) for the proposed initial adapter design.
