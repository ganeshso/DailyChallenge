# ADR-002: Isolate Messaging Providers

- Status: Accepted
- Decision: Core challenge and scoring logic depends on an internal messaging interface, not a vendor SDK.
- Context: Telegram is first, while WhatsApp may be added later.
- Consequences: Provider-specific identifiers, payloads, and webhooks remain in integration adapters.
