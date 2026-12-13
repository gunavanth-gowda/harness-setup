#!/usr/bin/env bash
# Protect `main` on the PUBLIC tool repo with two rulesets:
#   main-integrity  : no deletion, no force-push, all CI jobs must pass. Nobody bypasses.
#   main-pr-review  : changes only via PR, and the code owner (.github/CODEOWNERS: the owner) must approve.
#                     Repo admins (the owner) may bypass that, and ONLY when merging a PR,
#                     never by pushing to main directly. So the owner merges their own PRs freely,
#                     and every other PR needs the owner's approval.
# GitHub can't condition on who authored the PR; "admin merges via PR" is the closest it gets.
#
# Safe to re-run: rulesets are updated IN PLACE (never deleted first), protection is verified
# before the old classic rule is removed, and any unexpected error stops the script.
# Usage: scripts/protect-main.sh <owner/repo>      (needs repo admin rights via `gh auth login`)
set -euo pipefail
repo="${1:?usage: $0 <owner/repo>}"
# the rulesets target the default branch, so verify exactly that branch
branch=$(gh api "repos/$repo" --jq .default_branch)

INTEGRITY=$(cat <<'JSON'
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
)

PR_REVIEW=$(cat <<'JSON'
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
)

upsert() {  # <name> <json>  -> create, or update the existing ruleset in place
  local name="$1" body="$2" id
  id=$(gh api "repos/$repo/rulesets" --jq "[.[] | select(.name==\"$name\") | .id][0] // empty")
  if [ -n "$id" ]; then
    gh api -X PUT "repos/$repo/rulesets/$id" --input - <<<"$body" >/dev/null
  else
    gh api -X POST "repos/$repo/rulesets" --input - <<<"$body" >/dev/null
  fi
}

verify_rules() {  # every rule must be in force on the branch, or fail loudly
  local have r
  have=" $(gh api "repos/$repo/rules/branches/$branch" --jq '.[].type' | sort -u | tr '\n' ' ')"
  for r in deletion non_fast_forward pull_request required_status_checks; do
    case "$have" in *" $r "*) ;; *) echo "NOT PROTECTED: rule '$r' is not in force on $branch" >&2; exit 1 ;; esac
  done
}

upsert main-integrity "$INTEGRITY"
upsert main-pr-review "$PR_REVIEW"
verify_rules

# The rulesets replace the old classic rule. Layering would make the stricter one block the owner.
has_classic() {  # prints yes|no; any failure other than HTTP 404 (nothing there) is an error
  local out
  if out=$(gh api "repos/$repo/branches/$branch/protection" 2>&1 >/dev/null); then echo yes
  else
    case "$out" in
      *"HTTP 404"*) echo no ;;   # the status code, not gh's (translatable) message text
      *) echo "could not read classic branch protection: $out" >&2; exit 1 ;;
    esac
  fi
}
# plain assignments, so a failure inside has_classic stops the script (set -e ignores `$(...)` inside tests)
classic=$(has_classic)
if [ "$classic" = yes ]; then
  gh api -X DELETE "repos/$repo/branches/$branch/protection" >/dev/null
  echo "removed the old classic branch protection"
  classic=$(has_classic)
  if [ "$classic" = yes ]; then
    echo "classic branch protection is still active and may block the owner" >&2; exit 1
  fi
fi

verify_rules
echo "$branch is protected on $repo: PRs only (no direct pushes for anyone), owner approval needed for others' PRs, owner merges own PRs, CI required for all."
