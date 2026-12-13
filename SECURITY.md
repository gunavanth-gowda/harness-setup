# Security policy

harness-setup reads your local agent configuration and writes it to a private GitHub repo you own, so we take leaks seriously.

## Reporting a vulnerability

Please **do not open a public issue**. Use GitHub's private reporting instead: **Security → Report a vulnerability** on this repository. We aim to acknowledge reports within 7 days.

Especially relevant:
- a secret (token, API key, env value, header) that ends up in a capture unredacted;
- anything that could write outside the harness config directories, or delete without the documented confirmation;
- command injection through captured data (plugin names, MCP args, marketplace URLs).

## Design guarantees

- Env values, headers and credential helpers are replaced with `<SET-ME:NAME>` before anything is written.
- The tool never handles your GitHub credentials. Authentication is `gh auth login`, run by you.
- Install commands run as argument lists, never through a shell.
- Your data repo is created **private**. The tool warns if it isn't.
