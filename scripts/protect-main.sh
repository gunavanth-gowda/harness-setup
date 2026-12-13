#!/usr/bin/env bash
# Protect `main` on the PUBLIC tool repo with two rulesets:
#   main-integrity  : no deletion, no force-push, all CI jobs must pass. Nobody bypasses.
#   main-pr-review  : changes only via PR, and the code owner (.github/CODEOWNERS: the owner) must approve.
#                     Repo admins (the owner) may bypass that, and ONLY when merging a PR,
#                     never by pushing to main directly. So the owner merges their own PRs freely,
#                     and every other PR needs the owner's approval.
# GitHub can't condition on who authored the PR; "admin merges via PR" is the closest it gets.
# Usage: scripts/protect-main.sh <owner/repo>      (needs repo admin rights via `gh auth login`)
set -euo pipefail
repo="${1:?usage: $0 <owner/repo>}"

# idempotent: replace our rulesets, and drop the older classic protection if present
for name in main-integrity main-pr-review; do
  id=$(gh api "repos/$repo/rulesets" --jq ".[] | select(.name==\"$name\") | .id" || true)
  [ -n "$id" ] && gh api -X DELETE "repos/$repo/rulesets/$id" >/dev/null
done

gh api -X POST "repos/$repo/rulesets" --input - >/dev/null <<JSON
{
  "name": "main-integrity", "target": "branch", "enforcement": "active",
  "conditions": { "ref_name": { "include": ["~DEFAULT_BRANCH"], "exclude": [] } },
  "bypass_actors": [],
  "rules": [
    { "type": "deletion" },
    { "type": "non_fast_forward" },
    { "type": "required_status_checks", "parameters": {
        "strict_required_status_checks_policy": true,
        "required_status_checks": [
          { "context": "test (ubuntu-latest, 3.11)" }, { "context": "test (ubuntu-latest, 3.13)" },
          { "context": "test (macos-latest, 3.11)" },  { "context": "test (macos-latest, 3.13)" },
          { "context": "test (windows-latest, 3.11)" }, { "context": "test (windows-latest, 3.13)" }
        ] } }
  ]
}
JSON

gh api -X POST "repos/$repo/rulesets" --input - >/dev/null <<JSON
{
  "name": "main-pr-review", "target": "branch", "enforcement": "active",
  "conditions": { "ref_name": { "include": ["~DEFAULT_BRANCH"], "exclude": [] } },
  "bypass_actors": [ { "actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "pull_request" } ],
  "rules": [
    { "type": "pull_request", "parameters": {
        "required_approving_review_count": 1,
        "dismiss_stale_reviews_on_push": true,
        "require_code_owner_review": true,
        "require_last_push_approval": false,
        "required_review_thread_resolution": true } }
  ]
}
JSON

# the rulesets replace the old classic rule (if both exist, the stricter one wins and blocks the owner)
gh api -X DELETE "repos/$repo/branches/main/protection" >/dev/null 2>&1 || true
echo "main is protected on $repo: PRs only (no direct pushes for anyone), owner approval needed for others' PRs, owner merges own PRs, CI required for all."
