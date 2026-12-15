# Telegram Integration

## Initial approach

- Use Telegram Bot API through a dedicated adapter.
- Create non-anonymous polls when voter identity is required.
- Disable multiple answers; allow revoting while the poll is open.
- Process poll-answer updates idempotently.
- Validate the webhook secret token.

## Student private messages

A student must first initiate a private conversation with the bot. Use a short-lived, single-use registration token in a deep link to associate the Telegram identity with the student record.

## Group registration

A teacher adds the bot to a group and completes an explicit group-registration flow. Store the external group identifier separately from the internal application group.
