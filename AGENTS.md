# Project Guidelines
## Reusable Development Skill

- Use the `daily-challenge-development` skill for planning, implementing, testing, documenting, and reviewing Jira work and standalone project maintenance or developer-experience tasks.
- Skill location: `.agents/skills/daily-challenge-development/SKILL.md`.
- Read the skill when a task matches its description or when explicitly requested.
- Follow the skill's common development workflow in addition to the project-specific instructions in this file.
- Treat this `AGENTS.md`, more specific directory-level instructions, approved ADRs, and explicit user instructions as authoritative when resolving conflicts.
- Keep the skill updated when common development practices or project-wide workflows change.

## Architecture
- Use modular monolith architecture.
- Frontend: Next.js with TypeScript.
- Backend: Python with FastAPI.
- Database: Supabase PostgreSQL.
- ORM: SQLAlchemy 2.x.
- Migrations: Alembic.

## Coding Standards
- Follow clean code principles.
- Keep business logic separate from API routes.
- Use dependency injection where appropriate.
- Use Pydantic v2 for API validation.
- Write unit tests for business logic.
- Follow secure coding practices.

## Important Rules
- Keep messaging providers independent.
- Telegram is the first messaging provider.
- Never expose correct answers through student APIs.
- Never commit secrets or credentials.
- Avoid unnecessary dependencies and paid services.

## Documentation
- Update relevant documentation whenever functionality changes.
- Update CHANGELOG.md.
- Update database and API documentation when applicable.
- Record significant architectural decisions in ADR documents.

## Git Workflow

- Follow `docs/11-Git-Workflow.md` and the simplified GitFlow strategy documented there.
- Keep `main` production-ready and `develop` as the integration branch.
- Create `feature/<jira-key>-<description>` and `bugfix/<jira-key>-<description>` from `develop`; create `release/<version>` from `develop` and `hotfix/<version>` from `main`.
- Create one feature branch per Jira Story using the parent Story key. Put all of that Story's subtasks on the same branch, and open one PR for the Story containing the Story and its subtasks.
- Example: `feature/DC-16-nextjs-frontend` carries DC-23 and DC-24 and is delivered in one PR for DC-16.
- Protect `main` and `develop`: integrate changes only through reviewed pull requests. Do not push directly, force-push, or delete these branches.
- Use Squash and Merge for feature and bugfix pull requests into `develop`.
- Merge release and hotfix branches into both `main` and `develop` using merge commits, following the documented order and review process.
- Require at least one independent approval when multiple developers are available. For solo development, independent approval is not mandatory, but the author must review the changes and ensure all available automated checks pass.
- Delete short-lived feature, bugfix, release, and hotfix branches after successful merging.
- Use Semantic Versioning for releases and `v`-prefixed Git tags.

## Project architecture and boundaries
- Keep the application as a modular monolith; do not introduce microservices for the POC.
- Keep feature module routes, schemas, services, repositories, and models within their module boundaries.
- Keep challenge and scoring logic independent of messaging providers. Depend on the messaging abstraction; do not call Telegram SDK methods from core business logic.
- Use the database-backed transactional outbox for initial background work. Avoid adding a scheduler, Redis, Celery, or other infrastructure until a concrete need exists.
- See `docs/03-System-Architecture.md` and the relevant ADRs before changing architectural boundaries or dependencies.

## Security and student data
- Validate Supabase Auth JWTs in the API and enforce role-based and resource-level authorization in backend services.
- Treat students as minors: collect only necessary data and do not expose student information publicly.
- Never return correct-answer flags through student-facing APIs.
- Validate webhook authenticity, deduplicate incoming updates, and rate-limit authentication-sensitive and webhook-facing endpoints.
- Never log tokens, passwords, or unnecessary student personal data. Keep secrets in local environment variables or a managed secret store; never commit them.
- Follow `docs/09-Security-Design.md` when implementing or changing security-sensitive behavior.

## Documentation and change history
- Treat documentation as part of each deliverable. Update relevant requirements, architecture, API, database, security, integration, or deployment docs when the corresponding behavior or decision changes.
- Update `docs/changelog/CHANGELOG.md` for project decisions and implementation changes. Keep unreleased items under `Unreleased`; record release dates and notable changes in versioned sections during release preparation.
- Record significant architecture decisions in `docs/decisions/` as ADRs.
- Keep `README.md` and repository layout references accurate when setup, project structure, or contributor workflows change.
