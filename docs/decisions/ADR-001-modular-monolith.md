# ADR-001: Use a Modular Monolith

- Status: Accepted
- Decision: Implement the backend as a modular monolith.
- Context: The POC has a small team and a focused domain. Microservices would add operational overhead before scale requires them.
- Consequences: Clear module boundaries are required; modules can be extracted later if justified by measured needs.
