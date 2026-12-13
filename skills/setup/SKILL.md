---
name: setup
description: First-time harness-setup on this machine/harness - log in to GitHub, create or connect the user's PRIVATE setup repo, name this machine, choose what to back up, then back up (new repo) or offer a restore (existing repo). Use when the user says "set up harness-setup", "connect my setup repo", "back up my setup for the first time", or just installed this plugin.
---

# harness-setup: setup

All logic lives in a stdlib Python CLI next to this skill. Call it as:

```
python3 <this skill's directory>/../../bin/hsetup <command> ...
```

Below, `hsetup` means that full command. Pass `--harness claude` if you are Claude Code and
`--harness codex` if you are Codex. Every command prints JSON; read it, don't guess.

**Asking the user:** use your harness's structured question tool if it has one (Claude Code:
AskUserQuestion; Codex: request_user_input), otherwise ask in chat and wait. Never answer for them.

**Codex sandbox:** `hsetup` writes outside the workspace (`~/.codex`, `~/.harness-setup`) and
needs the network (git, gh). In Codex, run each `hsetup` command with escalated / full-access
approval so it is one approval, not a sandbox failure.

## 1. Environment

Run `hsetup doctor`.
- `gh: missing` -> give the install command for their OS (macOS `brew install gh`,
  Windows `winget install GitHub.cli`, Debian/Ubuntu `sudo apt install gh`) and stop until installed.
- `gh: logged-out` -> GitHub login is interactive and must be done by the user. Tell them to run
  `gh auth login` (in Claude Code they can type `! gh auth login`), then re-run doctor.
- `state.repo` already set -> this machine is connected. Say which repo and machine ID, and offer:
  change what gets backed up (go to step 5), or restore (use the `restore` skill). Stop here otherwise.

## 2. New or existing?

Ask: **"Do you already have a harness-setup repo?"**
- **Yes** -> ask for it (`owner/repo` or a GitHub URL; turn a URL into `owner/repo`).
- **No, start fresh** -> suggest `<github_user>/harness-setup-data` (from doctor) and let them edit it.

## 3. Check the repo name

Run `hsetup repo-check <owner/repo>` and act on `status`:

| status | User said "existing" | User said "new" |
|---|---|---|
| `ours` | use it | tell them it's already a harness-setup repo; ask: **use it** or **pick another name** |
| `empty` | use it (it will be initialised) | use it |
| `missing` | ask: re-type the name, or **create it new** | create it (`--create`) |
| `foreign` | refuse to use it as-is | ask: **pick another name** (default) or **wipe and reuse** |

**Wipe** deletes everything in that repo's working tree (git history keeps it). Only offer it
for `foreign`, and only after a *second* confirmation that repeats the exact repo name. Then pass `--wipe`.

`hsetup` refuses any repo that is not private, now and before every backup, and checks that the
local clone really pushes to it. If it says the repo is PUBLIC, tell the user to make it private
(`gh repo edit <owner/repo> --visibility private`) or pick another name. Never work around this.

## 4. Name this machine

If doctor's `state.machine_id` exists, reuse it and tell the user (another harness on this
machine already set it up). Otherwise suggest doctor's `suggested_name` and let them accept or edit
it (e.g. `work-laptop`). A short random suffix is added to make the ID unique.

Then run: `hsetup connect <owner/repo> --nickname <name> [--create] [--wipe]`

## 5. What to back up

Ask with multi-select (defaults in **bold**). Map answers to `--scope` values:
**plugins** (plugins + their marketplaces), **skills** (your own skills), **mcp** (MCP servers),
**instructions** (CLAUDE.md / AGENTS.md), **settings**, memory (auto-memory; personal - off by
default), hooks-permissions.

Projects: run `hsetup projects --harness <h>`. If the list is non-empty, ask: none / all /
pick some (show names). Only personal, uncommitted project files are stored (local settings,
`CLAUDE.local.md`, per-project MCP servers) - say so.

## 6. Back up

`hsetup backup --harness <h> --scope <a,b,c> --projects <none|all|path1,path2>`

Secrets are never stored: env values and headers become `<SET-ME:NAME>` placeholders. Report
item counts, projects, and the repo link `https://github.com/<owner/repo>`.

If the push fails with an auth error, tell the user to run `gh auth setup-git` and retry.

## 7. Existing repo -> offer restore

If the repo already had captures from other machines/harnesses, ask whether to pull them into
this harness now. If yes, follow the `restore` skill.
