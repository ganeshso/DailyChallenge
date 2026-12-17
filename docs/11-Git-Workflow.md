# Git Workflow

This repository uses a simplified GitFlow strategy. `main` contains production-ready code, and `develop` is the integration branch for the next release. Work is done on short-lived branches and integrated through pull requests.

## Branches

| Branch | Purpose | Created from | Merge destination |
|---|---|---|---|
| `main` | Production-ready releases | — | — |
| `develop` | Integration for the next release | `main` (initially) | — |
| `feature/<jira-key>-<description>` | New functionality | `develop` | `develop` |
| `bugfix/<jira-key>-<description>` | Regular, non-critical fixes | `develop` | `develop` |
| `release/<version>` | Release stabilization and metadata | `develop` | `main` and `develop` |
| `hotfix/<version>` | Critical production fixes | `main` | `main` and `develop` |

Use lowercase branch names, the Jira issue key, and a short kebab-case description for feature and bugfix branches. For example: `feature/DC-42-daily-streaks`. Use the release version in release and hotfix branch names, such as `release/1.2.0` or `hotfix/1.2.1`.

## Story branches and pull requests

- Create exactly one feature branch per Jira Story from `develop`, using the parent Story key in the branch name. Do not create a separate feature branch for each subtask.
- Implement all subtasks belonging to that Story on its feature branch.
- Open one pull request per Story into `develop`. The PR should contain the completed Story and its subtasks, and link the parent Story and related subtasks.
- For example, `feature/DC-16-nextjs-frontend` carries both DC-23 and DC-24; they are delivered together in one PR for DC-16.

## Feature development and regular bug fixes

1. Update local `develop` and create a feature or bugfix branch from it.
2. Keep the branch focused on one Jira issue. Commit related code and documentation together, and update the changelog when the change merits a user-visible or project-history entry.
3. Open a pull request back to `develop`. Include the Jira key, purpose, relevant testing, and any migration or documentation impact in the description.
4. Address review feedback and keep the branch current with `develop`.
5. Merge using **Squash and Merge** after approval and required checks pass. Delete the short-lived branch after merging.

Do not commit directly to `main` or `develop`, and do not force-push shared branches.

## Pull requests and merge policy

- `main` and `develop` accept changes only through pull requests. Protect both branches against direct pushes, force pushes, and deletion in the repository hosting settings.
- Require at least one approval from someone other than the author, require approval of the latest revision after new commits, and resolve review conversations before merging.
- When the team has only one developer, PR approval from another person is not mandatory. The author must still review the changes and ensure all available automated checks pass.
- Require all applicable automated checks to pass. Add checks as they become available; do not merge while a required check is failing.
- Keep pull requests focused and link them to their Jira issue. Reviewers should check behavior, tests, security implications, documentation, and changelog impact as applicable.
- Use **Squash and Merge** for feature and bugfix pull requests into `develop`. Use a merge commit for release and hotfix integration so the same prepared branch can be merged into both long-lived branches with clear ancestry.
- Remove merged short-lived branches. Never rewrite the history of `main` or `develop`.

## Release preparation

1. Create `release/<version>` from `develop` when the feature set is ready to stabilize.
2. On the release branch, make only release-scope changes: finalize the changelog, update the version where the project records it, and fix release-blocking defects. Route any such fix back to `develop` as well.
3. Open a pull request from the release branch to `main`. After review and checks pass, merge it with a merge commit.
4. Tag the resulting `main` commit with the version (for example, `v1.2.0`) and publish the release according to the project's release process.
5. Merge the release branch into `develop` with a merge commit, resolving any conflicts so release-only fixes and metadata are retained. Then close the release branch.

The release must be integrated into both `main` and `develop`; do not rely on one branch automatically containing changes from the other.

## Hotfixes

1. Create `hotfix/<version>` from the current production `main` branch.
2. Make the smallest safe production fix, update the changelog and version as appropriate, and open a pull request to `main`.
3. After review and checks pass, merge to `main` with a merge commit and tag the resulting commit (for example, `v1.2.1`).
4. Open and merge a pull request from the same hotfix branch into `develop` with a merge commit. Resolve conflicts to preserve the fix in the next release.
5. Close the hotfix branch after both merges.
6. Delete the short-lived branch after merging.

Every hotfix must reach both `main` and `develop` so the production correction is not lost in future releases.

## Versioning

Use Semantic Versioning (`MAJOR.MINOR.PATCH`) for release numbers and prefix Git tags with `v`.

- Increment **MAJOR** for incompatible changes to a published interface or behavior.
- Increment **MINOR** for backward-compatible functionality.
- Increment **PATCH** for backward-compatible fixes.

Use the intended release version for `release/<version>` and the next patch version for `hotfix/<version>`. Record the release date and notable changes in `docs/changelog/CHANGELOG.md`. Keep unreleased work under `Unreleased`; move it into a versioned section as part of release preparation.
