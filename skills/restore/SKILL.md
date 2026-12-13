---
name: restore
description: Bring setup from the user's harness-setup repo into THIS harness - pick any mix of machines/harnesses/projects, add-on or replace, sort items into viable / uncertain / not viable, then install everything approved in one batch. Use when the user says "restore my setup", "pull my setup", "make Codex match my Claude setup", "sync from my work laptop", or "install what I have elsewhere".
---

# harness-setup: restore

`hsetup` = `python3 <this skill's directory>/../../bin/hsetup`. Use `--harness claude` in
Claude Code, `--harness codex` in Codex. Ask questions with your harness's question tool if it
has one, otherwise in chat. If `hsetup` says "not connected", run the `setup` skill first.

**Codex sandbox:** `hsetup` writes outside the workspace (`~/.codex`, `~/.harness-setup`) and
needs the network (git, gh). In Codex, run each `hsetup` command with escalated / full-access
approval so it is one approval, not a sandbox failure.

## 1. Pick the source

Run `hsetup sources` and show a short table (nickname, harness, captured_at, item count, projects).
Ask which setup to bring in:
- one machine + harness (e.g. `home/claude`)
- all harnesses on one machine (`home`)
- **everything** (`all`): every machine and harness, merged and deduplicated
- a custom mix (e.g. `home/codex,work/claude`)

This becomes `--from`. Overlaps are merged by item; when two captures disagree, the newest wins
and the plan lists what was overridden.

## 2. Scope, project, mode

- Scope: default is what this harness backs up; offer to change it (`--scope`, same values as setup).
- Project: if the current directory is a project the user cares about, ask whether to also bring in
  that project's personal setup (`--project <path>`). Projects with a git remote are matched across
  machines by that remote. A folder with no remote is never matched automatically: if `plan` asks for
  `--project-key`, run `hsetup project-captures --name <folder>`, show the user the candidates
  (name, machine, captures), and let THEM pick the one that is the same project. Same for an
  "older-format capture" message: confirm with the user before passing that key.
- Mode:
  - **Add-on (recommended)**: install only what's missing; never removes anything.
  - **Replace**: also removes local items, within the chosen scope only, that aren't in the
    incoming setup, and overwrites items whose config differs. It only deletes what every
    selected source explicitly captured, and refuses sources with no capture or an old capture
    format. Before anything is deleted or overwritten it makes a verified local recovery copy
    (printed as `recovery` in the result) and rolls back a step that fails part-way.

## 3. Build the plan

`hsetup plan --harness <h> --from <spec> --mode <add|replace> [--scope ..] [--project ..]`

It prints `run_dir`, counts per bucket, and the uncertain items. Buckets:
- **viable**: known to work here (manifest for this harness found, shared format, or documented)
- **uncertain**: might work, nothing documents it
- **not_viable**: documented or known not to work here; reported only, never installed
- **kept_local**: same item exists here with different config; add-on mode keeps yours

## 4. Check documentation for uncertain plugins

For each uncertain **plugin** (skip if there are none): find its repository from the plan's
evidence or the marketplace, read its README/docs (`gh api repos/<o>/<r>/readme -H "Accept: application/vnd.github.raw"`
or a web fetch), and look for an explicit statement about this harness.
- Explicitly supported -> `hsetup verdict --harness <h> --item <id> --source-id <source_id> [--ref <ref>] [--version <version>] --verdict viable --reason "README says it supports <harness>" --url <url> --quote "<exact sentence>"`
- Explicitly not supported -> same with `--verdict not_viable`
- `source_id` / `ref` / `version` come from the plan's uncertain list; pass them verbatim
  (`source_id` is `?` when the source can't be identified; `version` may be null: omit the flag then).
  A verdict is bound to that exact marketplace source and version, so it never carries over to a
  same-named plugin from somewhere else.
- Nothing explicit -> leave it uncertain. **Never invent or paraphrase a quote**; it must be verbatim.

If you recorded any verdicts, re-run the same `hsetup plan` command (verdicts are cached and shared
with the user's other machines).

## 5. One approval

Run `hsetup show <run_dir>` and present:
1. **Will be removed** (replace mode only)
2. **Viable**: all of these install together
3. **Uncertain**: with reasons; the user picks which (if any) to include
4. **Not viable**: with reasons; nothing to do

Ask **once**: install all viable items (and confirm the removals, if any)? Then, if there are
uncertain items, one multi-select (or "all" / "none" / a list of ids if there are too many options).
Use `hsetup show <run_dir> --actions` if the user wants the exact commands.

## 6. Run the batch

`hsetup apply <run_dir> --uncertain <none|all|id1,id2>`

This one command does everything: backs up first (replace mode), removes, installs, records
what worked, and backs up again. Do not run per-item commands yourself.

If `apply` exits with code 3, the restore DID happen and its results were printed; only the backup
afterwards failed (offline?), so tell the user to run the `backup` skill later.

Report: installed, failed (with each error and any `rollback_errors`), not viable. For MCP servers with `<SET-ME:NAME>`
values, list which secrets the user must fill in and where. Tell them to restart the harness so
new plugins load.
