#!/bin/bash
# already-checked.sh REPOSITORY COMMIT: succeed when a pull request's check.yml run
# already passed on exactly the files of COMMIT, a commit just pushed to main.
#
# main accepts only up-to-date pull requests, so a squash merge normally has the
# same Git tree as the pull request's last commit. Any doubt (a direct push, a
# different tree, a run that failed or was cancelled, an API error) fails, and
# the caller then runs the checks.
set -euo pipefail

repository="$1" commit="$2"

tree_of() {
  gh api "repos/${repository}/git/commits/$1" --jq .tree.sha
}

head="$(gh api "repos/${repository}/commits/${commit}/pulls" \
  --jq "[.[] | select(.merge_commit_sha == \"${commit}\")][0].head.sha // empty")"
if ! [[ "$head" =~ ^[0-9a-f]{40}$ ]]; then
  echo "No merged pull request for ${commit}; running the checks." >&2
  exit 1
fi
merged_tree="$(tree_of "$commit")"
tested_tree="$(tree_of "$head")"
if ! [[ "$merged_tree" =~ ^[0-9a-f]{40}$ ]] || test "$merged_tree" != "$tested_tree"; then
  echo "${commit} differs from its pull request head ${head}; running the checks." >&2
  exit 1
fi
passed="$(gh api "repos/${repository}/actions/workflows/check.yml/runs?head_sha=${head}&event=pull_request&status=success" \
  --jq .total_count)"
if ! [[ "$passed" =~ ^[1-9][0-9]*$ ]]; then
  echo "No passed run for pull request head ${head}; running the checks." >&2
  exit 1
fi
echo "${commit} has the files of ${head}, which already passed." >&2
