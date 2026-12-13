#!/usr/bin/env bash
# Protect `main` on the PUBLIC tool repo: PRs only, CI green, owner review, no force-push/delete.
# Usage: scripts/protect-main.sh <owner/repo>      (needs repo admin rights via `gh auth login`)
set -euo pipefail
repo="${1:?usage: $0 <owner/repo>}"

gh api -X PUT "repos/$repo/branches/main/protection" --input - <<JSON
{
  "required_status_checks": { "strict": true, "contexts": [] , "checks": [] },
  "enforce_admins": true,
  "required_pull_request_reviews": {
    "required_approving_review_count": 1,
    "require_code_owner_reviews": true,
    "dismiss_stale_reviews": true
  },
  "restrictions": null,
  "allow_force_pushes": false,
  "allow_deletions": false,
  "required_conversation_resolution": true
}
JSON

echo "main is protected on $repo. Add the CI job names as required checks once CI has run once:"
echo "  Settings → Branches → main → Require status checks → test (...)"
