---
name: backup
description: Back up this harness's current setup on this machine to the user's private harness-setup repo. Use when the user says "back up my setup", "save my setup", "push my setup", or after the harness-setup drift reminder.
---

# harness-setup: backup

`hsetup` = `python3 <this skill's directory>/../../bin/hsetup`; `--harness claude` in Claude Code,
`--harness codex` in Codex. If it says "not connected", run the `setup` skill instead.

**Codex sandbox:** `hsetup` writes outside the workspace (`~/.codex`, `~/.harness-setup`) and
needs the network (git, gh). In Codex, run each `hsetup` command with escalated / full-access
approval so it is one approval, not a sandbox failure.

1. Run `hsetup backup --harness <h>`. It uses the scope and projects chosen during setup.
   - If the user wants to change what's included, ask (same choices as setup step 5) and pass
     `--scope a,b,c` and/or `--projects none|all|path1,path2`. Those choices are remembered.
2. Report anything in `skipped` (for example several checkouts of one repository: ask which path to keep
   and re-run with `--projects <path>`; or a skill that contains a symlink pointing outside its
   folder is never copied) so the user knows what was left out.
3. Report: item count, projects, whether anything changed (`pushed: false` = nothing new), and
   the repo link. Secrets are stored only as `<SET-ME:NAME>` placeholders.
4. If the push fails with an auth error, tell the user to run `gh auth setup-git` and retry.
