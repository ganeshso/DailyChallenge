---
name: daily-challenge-development
description: Common development workflow and engineering standards for the Daily Challenge project. Use when planning, implementing, testing, documenting, reviewing, or preparing a pull request for Jira work or standalone project maintenance and developer-experience tasks.
---

# Daily Challenge Development

## Purpose

Apply the project's shared engineering practices consistently across Jira work and standalone project maintenance or developer-experience tasks. This skill supplements the repository's `AGENTS.md`, Cursor rules, and technical documentation; it does not replace them.

## 1. Establish project context before changing files

1. Read the repository's `AGENTS.md` and follow all applicable instructions.
2. Read the root `README.md` and identify the relevant architecture, setup, API, frontend, database, security, Git workflow, and CI documentation.
3. Inspect the existing implementation before proposing or changing its structure. Prefer extending established patterns over introducing competing patterns.
4. For Jira-linked work, identify the Epic, Story, subtasks, acceptance criteria, dependencies, and out-of-scope items. Use connected Jira tools when available. For standalone work, use the scope and constraints supplied by the user without inventing a Jira issue.
5. Check the current Git branch, working tree, and recent history before making changes. Do not overwrite or discard existing user changes.

## 2. Jira and work-item discipline

- Treat the Jira Story as the unit of implementation and pull-request delivery.
- Read and satisfy the Story's acceptance criteria. Use subtasks to organise work, not to create separate feature branches or pull requests.
- Keep implementation within the Story's scope. Identify missing or contradictory requirements before making assumptions that materially affect behaviour or architecture.
- Do not mark Jira issues complete or change their status unless explicitly asked and the relevant Jira action is available.
- Do not claim that a Jira issue, pull request, branch, or remote setting was changed unless the action was actually completed and verified.

## 3. Git and pull-request workflow

Follow `docs/11-Git-Workflow.md` as the authoritative detailed Git policy.

The standard Story workflow is:

1. Start from an up-to-date `develop` branch.
2. Create one branch per Story using:
   `feature/<jira-key>-<short-name>`
3. All subtasks belonging to that Story use the same branch.
4. Keep commits focused. Include the Jira key for Jira-linked changes; for standalone maintenance or developer-experience work, use a conventional type and concise scope without inventing a Jira key.
5. Create one pull request from the Story branch into `develop`.
6. Keep the pull request Draft until implementation and self-review are complete and the user is ready for review.
7. Do not merge, push, commit, or create a pull request unless the user has requested that action.
8. Do not make direct commits to shared branches (`main`, `develop`, or release branches).
9. Do not commit machine-specific configuration, local environment files, credentials, tokens, or secrets.

If the working tree contains unrelated or uncommitted changes, preserve them. Do not reset, clean, stash, or amend user work without permission.

## 4. Architecture and implementation standards

- Follow the modular-monolith architecture and the established boundaries between the Next.js frontend, FastAPI backend, database, and messaging integrations.
- Keep business logic out of route handlers and UI components where the existing architecture provides service or domain layers.
- Keep core challenge, scoring, and participation logic independent of Telegram or any future messaging provider.
- Reuse existing libraries, abstractions, naming conventions, configuration patterns, and error-handling approaches.
- Prefer the simplest maintainable solution that satisfies the Story. Avoid speculative abstractions, premature optimisation, unnecessary dependencies, and infrastructure outside the agreed POC scope.
- Do not introduce Redis, Celery, Kubernetes, paid services, or other deferred technologies unless an approved requirement or decision calls for them.
- Keep frontend and backend responsibilities clear. Validate data at trust boundaries and enforce authorization on the server.
- Use database migrations for schema changes. Do not rely on manual database changes as the only record of a schema update.
- Preserve API compatibility unless the Story explicitly requires a breaking change; document relevant API changes.

### Technology conventions

Use the versions and conventions already established by the repository rather than upgrading dependencies opportunistically.

- Frontend: Next.js App Router, TypeScript, React, Tailwind CSS, ESLint, and Prettier.
- Backend: Python 3.11+, FastAPI, Pydantic v2, SQLAlchemy 2.x, Alembic, Ruff, and pytest.
- Database: Supabase PostgreSQL.
- Authentication: Supabase Auth with server-side JWT validation and authorization.
- Messaging: provider abstraction with Telegram as the initial adapter.
- Background processing: database-backed outbox for the POC; follow the existing design and idempotency rules.

## 5. Security and privacy

- Never add secrets, access tokens, passwords, private keys, real credentials, or populated `.env` files to source control.
- Use placeholder-only environment examples and document required variables without revealing values.
- Never trust client-supplied identity, role, group membership, scoring, or correctness information. Enforce relevant checks on the backend.
- Do not expose correct-answer flags or other answer-key data through student-facing APIs.
- Validate and authorise every sensitive operation at the server boundary.
- Avoid logging credentials, tokens, personal data, or sensitive message payloads.
- Use least-privilege permissions for workflows and integrations. Do not expose production secrets to pull-request workflows.
- Review new dependencies and external integrations for necessity, maintenance, licensing, and security implications.

## 6. Testing and validation

For each change:

1. Add or update tests for changed behaviour, including relevant edge cases and failure paths.
2. Run the checks relevant to the files changed.
3. Run the broader application checks when practical and report any checks not run.
4. Do not weaken, skip, or delete tests merely to make a check pass. Explain any justified test limitation.

Use the repository's current scripts and documented commands. Common checks include:

### Frontend (`apps/web`)

- `npm ci`
- `npm run lint`
- `npm run format:check`
- `npm run typecheck`
- `npm run build`
- Run the configured test command if a test framework is present.

### Backend (`apps/api`)

- `uv sync --locked --python 3.11`
- `uv run ruff check .`
- `uv run ruff format --check .`
- `uv run pytest`

Also run `git diff --check` and inspect the final diff for accidental files, generated artefacts, secrets, unrelated changes, and incomplete implementation.

Do not report a check as passed unless it was actually run and passed. Distinguish local checks from GitHub Actions results.

## 7. Documentation is part of the deliverable

Update documentation in the same Story branch whenever implementation changes affect behaviour, setup, architecture, APIs, data, security, operations, or developer workflow.

As applicable, update:

- Root `README.md`
- Relevant app setup/readme documentation
- Architecture documentation
- API documentation
- Database ERD or schema documentation
- Setup and configuration instructions
- Relevant ADRs under the project's decisions documentation
- `docs/11-Git-Workflow.md` when Git policy changes
- `docs/changelog/CHANGELOG.md`

Always update `docs/changelog/CHANGELOG.md` for a completed implementation Story. Add the entry under the appropriate section (normally `Unreleased`) and describe the user-visible or developer-relevant change. Do not create a second changelog in another location.

Do not update unrelated documentation just for the sake of changing files. Keep documentation accurate and consistent with the implementation.

## 8. Scope and dependency management

- Implement only what is needed for the current Story and its acceptance criteria.
- Do not silently expand scope to adjacent Stories or subtasks.
- Do not add a dependency when the standard library or an existing project dependency is sufficient.
- Keep lockfiles consistent with dependency manifest changes.
- Do not perform broad dependency upgrades as part of an unrelated Story.
- If a required change belongs in another Story, describe the dependency and recommend the appropriate Jira follow-up rather than implementing it without approval.

## 9. Self-review before handoff

Before reporting completion:

1. Review the complete diff, not only the files you remember editing.
2. Check acceptance criteria against the implementation and tests.
3. Check for security, authorization, privacy, data-integrity, idempotency, and error-handling issues relevant to the change.
4. Check documentation and changelog updates.
5. Check formatting, linting, typing, tests, and build results as applicable.
6. Confirm no secrets, local-only files, or unrelated changes are included.
7. Identify remaining risks, manual steps, and work intentionally deferred.

Do not describe the work as production-ready unless production-readiness requirements have actually been met.

## 10. Required implementation report

At the end of the task, provide a concise report containing:

- Jira Story and subtasks addressed, when applicable.
- Summary of implementation and key design decisions.
- Files created, modified, or removed.
- Tests and validation commands actually run, with results.
- Documentation and changelog updates.
- Any failures, limitations, assumptions, risks, or manual steps remaining.
- Suggested commit message containing the Jira key for Jira-linked work, or a conventional type and scope for standalone work.
- Suggested pull-request title and summary when a PR is appropriate.

Clearly state whether changes are only local, committed, pushed, or included in a pull request. Never imply a remote action occurred if it did not.

## 11. Handling conflicts

If this skill conflicts with repository `AGENTS.md`, a more specific instruction in the relevant directory, an approved ADR, or an explicit user instruction, do not blindly follow this skill. Apply the more specific or higher-priority instruction and explain any material conflict.

When requirements are ambiguous and the choice could affect security, data integrity, architecture, cost, or user-visible behaviour, ask one focused clarification before proceeding. For low-risk details, follow existing repository conventions and record the assumption in the handoff report.
