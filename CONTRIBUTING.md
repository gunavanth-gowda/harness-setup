# Contributing

Thanks for helping! harness-setup is small on purpose. Please keep it that way.

## Ground rules

- **Fork and open a pull request.** Nobody pushes to `main` directly, not even maintainers. Every PR needs passing CI and a maintainer review.
- **Python stdlib only** in `hsetup/`. No third-party packages, so the plugin runs anywhere with Python 3.11+.
- **No user data, ever.** Fixtures in `tests/` must be synthetic. Never commit a real `~/.claude`, `~/.codex`, token or path.
- **Tests never touch real config.** Point `CLAUDE_CONFIG_DIR`, `HSETUP_CLAUDE_JSON`, `CODEX_HOME` and `HSETUP_HOME` at temp dirs (see `tests/test_hsetup.py`).
- **Safety rules are features.** Add-on never deletes, Replace backs up first, not-viable items are never installed, and secrets are placeholders. A PR that weakens any of these needs an issue and discussion first.

## Development

```bash
python3 -m unittest discover -s tests -v
python3 bin/hsetup -h
```

Try the plugin locally without publishing:

```bash
claude plugin marketplace add /path/to/your/clone
claude plugin install harness-setup@harness-setup
```

The installed plugin is cached by version. After changing `skills/`, `hooks/` or `bin/`, bump `version` in **both** `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json`.

## Adding a harness

1. Copy `hsetup/adapters/codex.py` as a template and implement the same functions.
2. Register it in `hsetup/adapters/__init__.py`.
3. If the harness has plugins, add its manifest and marketplace paths to `MANIFEST` / `MARKETPLACES` in `hsetup/compat.py`.
4. Add fixture tests for capture and triage.
5. Link the harness's official docs in the PR for every capability you claim, because the tool's promise is "only what's documented".

## Commit messages

Use a short imperative subject (`fix: ...`, `feat: ...`, `docs: ...`), then a body that explains *why*.
