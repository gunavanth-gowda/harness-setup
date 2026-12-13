---
name: status
description: Compare this harness's setup with the user's harness-setup repo - what is missing here, what only exists here, what differs, and what can't work here. Read-only. Use when the user asks "what's different", "am I in sync", or "what would restore install".
---

# harness-setup: status

`hsetup` = `python3 <this skill's directory>/../../bin/hsetup`; `--harness claude` in Claude Code,
`--harness codex` in Codex.

1. Default source is everything (`--from all`). If the user named a machine or harness, use
   `--from <nickname>` or `--from <nickname>/<harness>`; `hsetup sources` lists them.
2. Run `hsetup status --harness <h> --from <spec>`. It changes nothing.
3. Summarise briefly:
   - **missing here**: restore would offer these
   - **only here**: not backed up yet; suggest the `backup` skill
   - **differs**: same item, different config
   - **not viable here**: with reasons
