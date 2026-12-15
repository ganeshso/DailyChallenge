# Messaging Abstraction

## Goal

Keep challenge workflows independent of any messaging vendor.

## Initial interface responsibilities

A provider adapter should support the operations needed to publish polls, send private messages, publish group explanations, close polls, and normalize incoming events.

## Initial provider

Telegram is the first provider. WhatsApp is a future provider and must not influence core domain logic.

## Reliability

- Validate webhook authenticity.
- Deduplicate inbound updates.
- Persist outbound work in a transactional outbox.
- Retry transient delivery failures safely.
- Use idempotency keys for outbound notifications.
