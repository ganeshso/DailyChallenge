#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
detector="$script_dir/detect-project-changes.sh"
test_dir="$(mktemp -d)"
trap 'rm -rf "$test_dir"' EXIT

repo="$test_dir/repo"
output="$test_dir/github-output"
mock_bin="$test_dir/mock-bin"
mkdir -p "$mock_bin"
git init -q -b main "$repo"
git -C "$repo" config user.name "CI smoke test"
git -C "$repo" config user.email "ci-smoke@example.invalid"

mkdir -p "$repo/apps/web" "$repo/apps/api"
printf 'base\n' > "$repo/README.md"
git -C "$repo" add README.md
git -C "$repo" commit -qm "base"
common_ancestor="$(git -C "$repo" rev-parse HEAD)"

git -C "$repo" checkout -qb feature
printf 'page\n' > "$repo/apps/web/page.tsx"
git -C "$repo" add apps/web/page.tsx
git -C "$repo" commit -qm "frontend change"
pr_head="$(git -C "$repo" rev-parse HEAD)"

git -C "$repo" checkout -q main
printf 'base-only backend file\n' > "$repo/apps/api/base-only.py"
git -C "$repo" add apps/api/base-only.py
git -C "$repo" commit -qm "base branch backend change"
pr_base="$(git -C "$repo" rev-parse HEAD)"

assert_output() {
  local expected="$1"
  local label="$2"
  local actual
  actual="$(cat "$output")"
  if [[ "$actual" != "$expected" ]]; then
    printf 'FAIL: %s\nExpected:\n%s\nActual:\n%s\n' "$label" "$expected" "$actual" >&2
    exit 1
  fi
  printf 'PASS: %s\n' "$label"
}

: > "$output"
(
  cd "$repo"
  GITHUB_OUTPUT="$output" bash "$detector" pull_request "" "" "$pr_base" "$pr_head"
)
assert_output $'frontend=true\nbackend=false' "pull request compares merge base to PR head"

: > "$output"
(
  cd "$repo"
  GITHUB_OUTPUT="$output" bash "$detector" push "$common_ancestor" "$pr_head" "" ""
)
assert_output $'frontend=true\nbackend=false' "push diff behavior is preserved"

: > "$output"
GITHUB_OUTPUT="$output" bash "$detector" push "0000000000000000000000000000000000000000" "$pr_head" "" ""
assert_output $'frontend=true\nbackend=true' "new branch push runs both projects"

: > "$output"
GITHUB_OUTPUT="$output" bash "$detector" workflow_dispatch "" "" "" ""
assert_output $'frontend=true\nbackend=true' "manual dispatch runs both projects"

: > "$output"
(
  cd "$repo"
  GITHUB_OUTPUT="$output" bash "$detector" pull_request "" "" "missing-base-sha" "$pr_head" 2>/dev/null
)
assert_output $'frontend=true\nbackend=true' "merge-base failure runs both projects"

real_git="$(command -v git)"
cat > "$mock_bin/git" <<'MOCK_GIT'
#!/usr/bin/env bash
if [[ "${1:-}" == "diff" ]]; then
  exit 1
fi
exec "$DETECTOR_TEST_REAL_GIT" "$@"
MOCK_GIT
chmod +x "$mock_bin/git"

: > "$output"
(
  cd "$repo"
  PATH="$mock_bin:$PATH" \
    DETECTOR_TEST_REAL_GIT="$real_git" \
    GITHUB_OUTPUT="$output" \
    bash "$detector" pull_request "" "" "$pr_base" "$pr_head"
)
assert_output $'frontend=true\nbackend=true' "pull request diff failure runs both projects"
