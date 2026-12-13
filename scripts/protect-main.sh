#!/usr/bin/env bash
# Protect `main` on the PUBLIC tool repo: PRs only, CI green, owner review, no force-push/delete.
# Usage: scripts/protect-main.sh <owner/repo>      (needs repo admin rights via `gh auth login`)
set -euo pipefail
repo="${1:?usage: $0 <owner/repo>}"

gh api -X PUT "repos/$repo/branches/main/protection" --input - <<JSON
{
  "required_status_checks": {
    "strict": true,
    "checks": [
      { "context": "test (ubuntu-latest, 3.11)" }, { "context": "test (ubuntu-latest, 3.13)" },
      { "context": "test (macos-latest, 3.11)" },  { "context": "test (macos-latest, 3.13)" },
      { "context": "test (windows-latest, 3.11)" }, { "context": "test (windows-latest, 3.13)" }
    ]
  },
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

echo "main is protected on $repo: PRs only, 1 owner review, all 6 CI jobs must pass."
