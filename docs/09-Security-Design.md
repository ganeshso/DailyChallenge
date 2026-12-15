# Security Design

- Keep all secrets in local environment variables or a managed secret store; never commit them.
- Validate Supabase Auth JWTs in the API.
- Enforce role-based and resource-level authorization in backend services.
- Treat students as minors: collect only necessary data and avoid exposing student information publicly.
- Never return correct-answer flags to student-facing endpoints.
- Validate webhook authenticity and deduplicate incoming updates.
- Apply rate limits to authentication-sensitive and webhook-facing endpoints.
- Avoid logging tokens, passwords, or unnecessary student personal data.
