#!/usr/bin/env bash
set -euo pipefail

event_name="${1:-}"
push_before="${2:-}"
push_after="${3:-}"
pr_base="${4:-}"
pr_head="${5:-}"

frontend=false
backend=false
changed_files_file="$(mktemp)"
trap 'rm -f "$changed_files_file"' EXIT

mark_all() {
  frontend=true
  backend=true
}

all_zero_sha() {
  [[ -n "$1" && "$1" =~ ^0+$ ]]
}

if [[ "$event_name" == "workflow_dispatch" ]]; then
  mark_all
elif [[ "$event_name" == "pull_request" ]]; then
  if [[ -z "$pr_base" || -z "$pr_head" ]] || all_zero_sha "$pr_base" || all_zero_sha "$pr_head"; then
    mark_all
  else
    if ! merge_base="$(git merge-base "$pr_base" "$pr_head")" || [[ -z "$merge_base" ]]; then
      mark_all
    elif ! git diff --name-only -z "$merge_base" "$pr_head" > "$changed_files_file"; then
      mark_all
    fi
  fi
elif [[ "$event_name" == "push" ]]; then
  if [[ -z "$push_before" || -z "$push_after" ]] || all_zero_sha "$push_before" || all_zero_sha "$push_after"; then
    mark_all
  elif ! git diff --name-only -z "$push_before" "$push_after" > "$changed_files_file"; then
    mark_all
  fi
else
  mark_all
fi

if [[ "$frontend" == false && "$backend" == false ]]; then
  while IFS= read -r -d '' path; do
    case "$path" in
      apps/web/*) frontend=true ;;
      apps/api/*) backend=true ;;
      .github/*|AGENTS.md|.agents/*|.cursor/rules/*|.editorconfig|.gitattributes|.gitignore|.npmrc|uv.toml|package.json|package-lock.json|pyproject.toml|uv.lock)
        mark_all
        ;;
    esac
  done < "$changed_files_file"
fi

{
  printf 'frontend=%s\n' "$frontend"
  printf 'backend=%s\n' "$backend"
} >> "$GITHUB_OUTPUT"
