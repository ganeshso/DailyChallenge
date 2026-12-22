# ADR-002: Isolate Messaging Providers

- Status: Accepted; provider-neutral contracts, interface, and in-memory fake implemented by DC-56. Live adapters and outbox wiring remain deferred.
- Decision: Core challenge and scoring logic depends on an internal provider interface, not a vendor SDK. The interface uses typed requests/results and controlled provider-independent errors.
- Context: Telegram is the intended first adapter, while WhatsApp may be added later. Challenge and scoring behavior must not inherit vendor identifiers, payloads, or transport behavior.
- Consequences: The DC-56 interface supports poll publish/close and group/private messages. Open poll contracts allowlist student-visible content and reject answer-key fields. Provider references are opaque. Callers supply stable idempotency keys. The fake provider supports deterministic unit tests but has instance-local, non-durable idempotency and makes no exactly-once claim for remote delivery. DC-57 will integrate explicit provider wiring with the transactional outbox; no live provider is registered by default.
