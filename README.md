# harness-setup

**Carry your AI coding-agent setup across machines, harnesses and projects. You keep it in your own private GitHub repo.**

You've tuned Claude Code on your laptop with plugins, skills, MCP servers and a carefully written `CLAUDE.md`. Then you open Codex, or sign in on your work laptop with a different account, and none of it is there. harness-setup fixes that:

- **Back up** the setup of whichever harness you're in (Claude Code, Codex) to a **private repo you own**, organised as `machine → harness → project`.
- **Restore** any mix of those backups into the harness you're in now: one machine, one harness, or *everything merged*.
- It installs **only what works there**. Every item is checked against the target harness. Plugins count as viable only when a manifest for that harness or the project's own docs show support.
- It asks for **one approval per batch**, not fifty prompts.
- **Add-on by default.** Nothing you already have is removed unless you choose *Replace*, and Replace backs up first.

> Your data never goes into this repo. This repo is the tool. Your setup lives in a separate **private** repo that the tool creates (or adopts) under your own GitHub account.

---

## How it works

```
 laptop A / Claude Code ──backup──┐                         ┌──restore──▶ laptop B / Codex
 laptop A / Codex      ──backup──┤   your PRIVATE GitHub    ├──restore──▶ laptop B / Claude Code
 laptop B / Claude Code ─backup──┘   repo (harness-setup-   └──status───▶ "what's different?"
                                      data)
```

A restore goes through four stages:

1. **Pick sources.** Any combination of `machine/harness` captures, or `all`.
2. **Merge.** Duplicates collapse into one item. When two captures disagree, the newest wins, and the plan shows what it overrode.
3. **Triage** for *this* harness:

| Bucket | Meaning | What happens |
|---|---|---|
| ✅ **Viable** | A manifest for this harness was found, the format is shared (e.g. `SKILL.md`, MCP stdio/HTTP), or docs say it's supported (quote + URL recorded) | Installed together after **one** "yes" |
| ❓ **Uncertain** | Might work, but nothing documents it (e.g. a Claude-only plugin in Codex) | You pick which to include, in one go |
| ❌ **Not viable** | Known not to work here (e.g. Claude hooks in Codex, memory across harnesses) | Listed with the reason, never installed |
| ↔ **Kept local** | You already have it with different config | Add-on mode keeps yours |

4. **Run.** One batch runs every install command. Results are recorded, and the harness is backed up again so your other machines can see the change.

Compatibility verdicts are cached in your private repo, so your second laptop doesn't re-check the same plugins.

## What gets synced

| | Claude Code | Codex | Across harnesses |
|---|---|---|---|
| Plugins + marketplaces | ✅ | ✅ | ✅ when the plugin supports the target (checked) |
| Your own skills (`SKILL.md`) | `~/.claude/skills` | `~/.codex/skills` | ✅ (uncertain if they name harness-only tools) |
| MCP servers | user + per-project | `config.toml` | ✅ stdio / HTTP, secrets left as placeholders |
| Global instructions | `CLAUDE.md` | `AGENTS.md` | ✅ translated (`@imports` dropped, noted) |
| Settings, hooks, permissions | ✅ | report only | ❌ harness-specific |
| Auto-memory (opt-in) | ✅ | ✅ | ❌ stays within one harness |
| Per-project personal files | `.claude/settings.local.json`, `CLAUDE.local.md`, per-project MCP | — | matched across machines by **git remote**; folders without one are mapped by you with `--project-key` |

**Private by construction:** the tool refuses a data repo that isn't private, re-checks before every backup, and confirms every fetch and push URL of the local clone points at that exact repo. Skills containing symlinks that point outside their folder are skipped and reported, never copied, and a later Replace never deletes an item a backup skipped on purpose.

**Replace is guarded:** it deletes only what every selected source explicitly captured (a missing, partial or old capture never counts as "you removed it"), makes a verified local recovery copy of everything it will delete or overwrite, and rolls a failed step back (files are restored exactly; for plugin/MCP commands the config they own is restored, and busy files like `~/.claude.json` and `settings.json` only by the keys those commands edit, so your live session's changes survive; files a plugin uninstall already deleted are not restored, and the failure message points you at the recovery copy). Compatibility verdicts are bound to the exact marketplace source, ref and version, expire after 30 days, and a plugin never installs through a same-named marketplace registered from somewhere else.

**Projects never get mixed up:** a project's ID is its repo name plus a hash of its full canonical git remote, so different remotes can't collide. If you have several checkouts of one repository, none is chosen for you: they are reported, and you pick one with `--projects <path>`. Folders without a remote get a per-machine, per-path ID and are only linked to a stored project when you say so. Older-format captures are never matched silently.

**Unreadable config is never trusted:** if a config file can't be parsed, a backup stops instead of recording "nothing there", and a restore refuses to plan against it.

**Never stored:** API keys, tokens, env values, headers, URL credentials and secret-looking arguments. They are saved as `<SET-ME:NAME>` placeholders and you fill them in on the target. OAuth sessions, caches and history are never stored either. Account-level connectors (e.g. claude.ai Gmail/Drive) can't be synced, so restore lists them as manual steps.

## Install

Requirements: **Python 3.11+** (stdlib only, nothing to `pip install`), **git**, and the **[GitHub CLI](https://cli.github.com)** (`gh`).

**Claude Code**
```bash
claude plugin marketplace add gunavanth-gowda/harness-setup
claude plugin install harness-setup@harness-setup
```

**Codex**
```bash
codex plugin marketplace add gunavanth-gowda/harness-setup
codex plugin add harness-setup@harness-setup
```

Restart the harness, then ask it to **"set up harness-setup"** (Claude Code: `/harness-setup:setup`).

## First run

The `setup` skill walks you through:

1. **GitHub login.** If `gh` isn't logged in, it asks you to run `gh auth login`. It never handles your credentials.
2. **New or existing?** Do you already have a harness-setup repo? Paste it. If not, it suggests `<you>/harness-setup-data` (private).
   - **Name already taken?** If the repo is already a harness-setup repo, you can **use it**. If it's unrelated, you can **pick another name** or **wipe it**. Wiping is destructive and asks you to confirm twice.
3. **Name this machine.** It suggests a name from your computer's name (e.g. `gunas-macbook-pro`), which you can accept or change. Every harness on this machine shares that identity.
4. **What to back up:** plugins, skills, MCP, instructions, settings, memory, hooks/permissions, and which projects.
5. **Back up**, or for an existing repo, **restore** from it.

## Day to day

| Ask your agent | Skill | What it does |
|---|---|---|
| "back up my setup" | `backup` | Captures this harness on this machine and pushes to your repo |
| "restore my setup", "make Codex match my Claude" | `restore` | Pick sources → add-on/replace → triage → one approval → batch install |
| "what's different?" | `status` | Read-only: missing here, only here, differs, not viable |
| "set up harness-setup" | `setup` | First run, or change scope / repo |

A start-of-session hook prints one line when your setup has changed since the last backup.

### Common recipes

- **New work laptop:** install the plugin → `setup` (point at your existing repo) → restore `all` → back up. The work laptop's extras now show up for your personal machine too.
- **Make Codex match Claude on the same laptop:** in Codex, restore from `<this-machine>/claude`.
- **Mix and match:** restore from `home/codex,work/claude`.
- **One project:** in that project's folder, restore with the project option. Projects match across machines by git remote, even when the paths differ.

## Your private data repo layout

```
harness-setup.json                       marker: identifies the repo as harness-setup data
projects.json                            project key → git remote, name
compat/<harness>.json                    cached compatibility verdicts (+ evidence)
machines/<machine-id>/
  machine.json                           nickname, OS, harnesses
  <harness>/global/inventory.json        everything captured (secrets redacted)
  <harness>/global/files/skill/<name>/   mirrored skill folders (and memory, if chosen)
  <harness>/projects/<project-key>/      per-project personal setup
```

Every backup is a git commit, so your history is your change log, and anything can be rolled back.

## The `hsetup` CLI

The skills are thin wrappers around a stdlib Python CLI that you can also run directly:

```bash
python3 bin/hsetup doctor                               # gh / harness / state check
python3 bin/hsetup backup --harness claude
python3 bin/hsetup sources
python3 bin/hsetup plan --harness codex --from home/claude --mode add
python3 bin/hsetup show ~/.harness-setup/runs/<ts> --actions
python3 bin/hsetup apply ~/.harness-setup/runs/<ts> --uncertain none
python3 bin/hsetup status --harness codex --from all
```

Local state lives in `~/.harness-setup/` (machine ID, clone of your data repo, run logs). Override it with `HSETUP_HOME`.

## Adding another harness

Each harness is one module in `hsetup/adapters/` with the same small surface: `capture_global`, `project_candidates`, `capture_project`, `supports`, `install_actions`, `remove_actions`, `known_marketplaces`, `HARNESS_MARKERS`. Add a module, register it in `adapters/__init__.py`, add fixture tests, and every command picks it up. Antigravity and Gemini CLI are welcome contributions.

## Related tools

[rulesync](https://github.com/dyoshikawa/rulesync) and [Ruler](https://github.com/intellectronica/ruler) generate rule, MCP and command files for many agents from one project-level source. harness-setup focuses on what they don't do:
- installing **plugins and marketplaces**;
- **documentation-backed** compatibility checks;
- merging setups from **many machines and harnesses**;
- **user-level** setup synced through your own private repo.

## Contributing & security

See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) and the [Code of Conduct](CODE_OF_CONDUCT.md). `main` is protected: changes land through reviewed pull requests from forks or branches.

## License

[MIT](LICENSE)
