# CI and CD Setup

## Scope and architecture

DC-33 establishes continuous integration (CI) for the existing frontend and backend. Deployment and continuous delivery (CD) are explicitly out of scope: these workflows do not publish artifacts, deploy applications, or access production environments.

Two independent workflows run project checks:

- `Frontend CI` installs and validates `apps/web`.
- `Backend CI` installs and validates `apps/api`.

Both workflows use GitHub-hosted Ubuntu runners, read-only repository permissions, and no application or production secrets. The frontend uses Node.js 24 LTS and the committed npm lockfile. The backend uses Python 3.11, uv, and the committed `uv.lock`.

## Triggers and Draft pull requests

Both workflows run for:

- Pull requests targeting `develop`, `main`, or `release/*`.
- Pushes to `develop`, `main`, `release/*`, or `hotfix/*`.
- Manual runs started with `workflow_dispatch` in GitHub Actions.

Draft pull requests use the normal `pull_request` event and receive the same applicable checks. The workflow does not exclude drafts.

## Path filtering

Each workflow has an always-running change-detection job. The project job has a job-level `if` condition, so the workflow and its stable check names remain present on every eligible pull request rather than disappearing due to workflow-level path filters.

`.github/scripts/detect-project-changes.sh` is a repository-local Bash script; no third-party path-filter action is used. For pull requests it calculates the merge base of the target branch SHA and PR head SHA, then compares the merge base to the PR head. For pushes it compares the event's `before` and `after` SHAs. The detector checkout uses full history so those commits are available. Changes under `apps/web/` run frontend checks; changes under `apps/api/` run backend checks. Workflow/shared CI files and root agent or tool configuration changes run both. Unrelated documentation-only changes skip both project jobs.

Both detection jobs run `.github/scripts/test-detect-project-changes.sh` to smoke-test PR merge-base comparisons, push and manual-run behavior, and conservative error handling.

For manual runs, missing comparison data, new branch pushes with an all-zero `before` SHA, branch deletion/zero `after` SHA, or a failed merge-base calculation or Git diff, the detector conservatively selects both projects. This avoids silently skipping validation when the changed-file list cannot be trusted. An unaffected project job is skipped and reports as skipped; GitHub treats skipped jobs as successful for branch protection.

## Checks performed

### Frontend

Run in `apps/web` using `npm ci` and `apps/web/package-lock.json`:

```bash
npm run lint
npm run format:check
npm run typecheck
npm run build
```

The frontend currently has no test framework or test script, so no frontend test command is configured.

### Backend

Run in `apps/api` with Python 3.11 and the committed lockfile:

```bash
uv sync --locked --python 3.11
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

No live Supabase database or application credentials are required. A type checker is not configured in the backend project, so CI does not run one.

## Dependabot

`.github/dependabot.yml` checks npm dependencies in `/apps/web`, uv dependencies in `/apps/api`, and GitHub Actions references at the repository root weekly. Production and development npm/uv updates group compatible minor and patch updates. GitHub Actions minor and patch updates are grouped. Each ecosystem is limited to five open version-update PRs to keep review manageable. Major updates remain separate. Dependabot only opens update PRs; no auto-merge is configured. GitHub currently documents the `uv` ecosystem as supported for uv 0.11; Dependabot will require the project lockfile and configuration to meet its supported format.

## Security and permissions

The workflows grant `contents: read` only. They do not use `pull_request_target`, write permissions, repository secrets, Supabase credentials, or deployment credentials. Actions are pinned to full commit SHAs and include their release tags in comments. Dependabot is configured to propose updates to these pins.

Dependency review is not part of required CI because its availability depends on repository visibility and GitHub plan features. CI does not depend on optional GitHub security products.

## GitHub repository settings

These settings are recommendations for a repository administrator to configure manually. DC-33 does not change remote repository settings.

### Branch protection

Create rulesets or branch protection rules for `main`, `develop`, and `release/*` that:

- Require pull requests before merging and restrict direct pushes.
- Require the applicable frontend and backend CI checks to pass.
- Prevent force pushes and branch deletion.
- Require at least one independent approval when multiple developers are available; preserve the agreed solo-developer exception, where the author reviews the changes and all available checks pass.
- Require approval of the latest revision and resolution of review conversations when those options are available.

The relevant check jobs are named:

- `Frontend checks`
- `Backend checks`

GitHub may display or qualify check names differently in the branch protection interface. Administrators must select the actual check names shown by GitHub on a representative pull request, rather than assuming the workflow/job naming format. Since path filtering is at job level, the unrelated project's check may appear as skipped and is treated as successful by GitHub. Confirm this behavior when setting up the ruleset; always require the check relevant to the changed project. Push and manual runs also execute both checks when filtering is unavailable.

### Secret scanning and push protection

Enable secret scanning and push protection in the repository's GitHub security settings when available for the repository's visibility and plan. These are additional repository safeguards, not prerequisites for CI. Continue to keep secrets out of workflow files and pull request workflows.

## Local validation

From `apps/web`:

```bash
npm ci
npm run lint
npm run format:check
npm run typecheck
npm run build
```

From `apps/api`:

```bash
uv sync --locked --python 3.11
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

## Troubleshooting

- If a workflow fails during checkout or setup, check that the pinned action is available and the GitHub-hosted runner supports its runtime.
- If the detector reports a Git diff error, confirm the checkout has full history and that both event commits are available. The script selects both applications if it cannot establish a reliable diff.
- If an application job is unexpectedly skipped, inspect the detector job outputs and check that the changed paths match the rules above.
- If `npm ci` fails, confirm `package.json` and `package-lock.json` are consistent; regenerate the lockfile locally only when dependencies intentionally change.
- If `uv sync --locked` fails, resolve the manifest/lock mismatch locally and commit the corresponding `uv.lock` update.
- If a required status check is missing, open a representative pull request or run the workflow manually, then choose the exact check name shown by GitHub.
- Dependabot's uv support depends on the lockfile format it supports; review Dependabot logs if it cannot parse `uv.lock`.
