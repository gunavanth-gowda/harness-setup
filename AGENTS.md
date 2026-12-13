# Agent notes for contributors

- `hsetup/` is stdlib-only Python 3.11+. Run `python3 -m unittest discover -s tests` before finishing.
- Tests must never read or write real config: use the env overrides in `tests/test_hsetup.py`.
- Never add user data or real paths to this repo. It is public.
- After editing `skills/`, `hooks/` or `bin/`, bump `version` in both `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json`: installed plugins are cached by version.
