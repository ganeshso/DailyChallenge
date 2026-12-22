# Telegram Integration

## Initial approach

- DC-56 defines the provider-independent interface and typed contracts. A Telegram adapter should implement that interface without exposing Telegram transport types to challenge services. No adapter or credential configuration is implemented yet.
- Use Telegram Bot API through a dedicated adapter.
- Create non-anonymous polls when voter identity is required.
- Disable multiple answers; allow revoting while the poll is open.
- Process poll-answer updates idempotently.
- Validate the webhook secret token.

The generic poll request is an allowlisted student-visible projection. A future adapter must not receive staff question responses, answer correctness, or explanations as poll metadata. Delivery errors must map into the provider-independent failure contract. An unknown delivery outcome cannot be treated as a guaranteed failure; retry reconciliation and durable idempotency belong to DC-57 and adapter-specific behavior.

## Student private messages

A student must first initiate a private conversation with the bot. Use a short-lived, single-use registration token in a deep link to associate the Telegram identity with the student record.

## Group registration

A teacher adds the bot to a group and completes an explicit group-registration flow. Store the external group identifier separately from the internal application group.
