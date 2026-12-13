"""Viability triage: is an item documented/known to work in the target harness?

Buckets: viable | uncertain | not_viable. Every verdict carries a human reason.
Order: harness kind limits -> same-harness -> cached verdict -> deterministic repo check.
Documentation reading for 'uncertain' plugins is done by the agent (skills/restore) and
recorded with `hsetup verdict`, which lands in the same cache.
"""
import calendar
import json
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import quote

from . import adapters
from .core import it_cache_key, needs_secrets

VIABLE, UNCERTAIN, NOT_VIABLE = "viable", "uncertain", "not_viable"
CACHE_MAX_AGE_DAYS = 30  # a verdict is a snapshot of upstream; re-check it periodically
MANIFEST = {"claude": ".claude-plugin/plugin.json", "codex": ".codex-plugin/plugin.json"}
MARKETPLACES = {"claude": [".claude-plugin/marketplace.json"],
                # Codex reads its own marketplace file and also Claude-format marketplaces.
                "codex": [".agents/plugins/marketplace.json", ".claude-plugin/marketplace.json"]}


def gh_fetch(repo, path, ref=None):
    """Return file text from a GitHub repo (at `ref` if given), or None if it doesn't exist / can't be read."""
    endpoint = "repos/%s/contents/%s" % (repo, path)
    if ref:
        endpoint += "?ref=" + quote(ref, safe="")
    try:
        r = subprocess.run(["gh", "api", endpoint,
                            "-H", "Accept: application/vnd.github.raw"],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def github_repo(source):
    if not source:
        return None
    if source.get("type") == "github":
        return source.get("repo")
    m = re.match(r"(?:https?://|git@)github\.com[/:]([^/]+/[^/.]+)", source.get("url") or "")
    return m.group(1) if m else None


def _join(*parts):
    clean = []
    for p in parts:
        p = (p or "").strip("/")
        while p.startswith("./"):
            p = p[2:]
        if p and p != ".":
            clean.append(p)
    return "/".join(clean)


def check_plugin(it, target, fetch=gh_fetch):
    name = it["key"].split("@", 1)[0]
    repo = github_repo(it.get("source"))
    if not repo:
        return UNCERTAIN, "marketplace is not on GitHub; check its docs", None
    ref = (it.get("source") or {}).get("ref")

    def fetch_(repo_, path_):  # the verdict must describe the ref that will actually be installed
        return fetch(repo_, path_, ref) if ref and repo_ == repo else fetch(repo_, path_)

    for mpath in MARKETPLACES[target]:
        text = fetch_(repo, mpath)
        if not text:
            continue
        try:
            entries = json.loads(text).get("plugins", [])
        except ValueError:
            continue
        entry = next((e for e in entries if e.get("name") == name), None)
        if not entry:
            continue
        src = entry.get("source")
        sub_repo, sub_path = repo, ""
        if isinstance(src, str):
            sub_path = src
        elif isinstance(src, dict):
            sub_path = src.get("path") or ""
            if src.get("source") == "github" and src.get("repo"):
                sub_repo, sub_path = src["repo"], src.get("path") or ""
        url = "https://github.com/%s" % sub_repo
        if fetch_(sub_repo, _join(sub_path, MANIFEST[target])):
            return VIABLE, "%s manifest found" % target, {"url": url, "quote": _join(sub_path, MANIFEST[target])}
        if target == "codex" and mpath.startswith(".claude-plugin"):
            return (UNCERTAIN, "Claude-format plugin only; Codex loads its skills but hooks/agents may not work",
                    {"url": url, "quote": mpath})
        if target == "claude":
            return VIABLE, "listed in Claude marketplace", {"url": url, "quote": mpath}
    if target == "claude":
        return NOT_VIABLE, "no Claude marketplace manifest in %s" % repo, {"url": "https://github.com/%s" % repo}
    return UNCERTAIN, "no %s manifest found in %s; check its README" % (target, repo), None


def fresh(cached, now=None):
    """True if a cached verdict is younger than CACHE_MAX_AGE_DAYS. Missing/unreadable dates = stale."""
    try:
        checked = calendar.timegm(time.strptime(cached["checked_at"], "%Y-%m-%dT%H:%M:%SZ"))
    except (KeyError, TypeError, ValueError):
        return False
    return (now if now is not None else time.time()) - checked < CACHE_MAX_AGE_DAYS * 86400


def _skill_text(it):
    f = it.get("_files")
    p = Path(f) / "SKILL.md" if f else None
    return p.read_text(encoding="utf-8", errors="replace") if p and p.is_file() else ""


def triage(it, target, project=False, cache=None, fetch=gh_fetch):
    """-> (bucket, reason, evidence)"""
    adapter = adapters.get(target)
    origin = (it.get("origin") or {}).get("harness", target)
    same = origin == target
    kind = it["kind"]

    if kind in ("setting", "hook", "permission") and not same:
        return NOT_VIABLE, "%s settings are specific to %s" % (origin, origin), None
    if kind == "memory" and not same:
        return NOT_VIABLE, "memory stays within one harness", None
    limit = adapter.supports(it, project=project)
    if limit:
        return NOT_VIABLE, limit, None
    if kind in ("setting", "hook", "permission", "memory"):
        return VIABLE, "same harness", None

    if kind == "instructions":
        return VIABLE, "same harness" if same else "translated %s -> %s instructions" % (origin, target), None
    if kind == "mcp":
        missing = needs_secrets(it)
        if target == "codex":
            problem = adapters.codex.extra_header_problem(it["payload"])
            if problem:
                return UNCERTAIN, problem, None
        if missing:
            return UNCERTAIN, "needs secret values after install: %s" % ", ".join(missing), None
        return VIABLE, "MCP %s server" % it["payload"].get("type"), None
    if kind == "skill":
        if same:
            return VIABLE, "same harness", None
        markers = [m for m in adapters.get(origin).HARNESS_MARKERS if m in _skill_text(it)]
        if markers:
            return UNCERTAIN, "SKILL.md mentions %s-only tools: %s" % (origin, ", ".join(markers)), None
        return VIABLE, "SKILL.md is a shared format", None
    if kind == "plugin":
        source = it.get("source") or {}
        if source.get("type") == "local" and not same:
            return NOT_VIABLE, "comes from a local/bundled %s marketplace" % origin, None
        if source.get("type") == "local" and it["key"].split("@", 1)[1] not in adapter.known_marketplaces():
            return UNCERTAIN, "local marketplace folder from another machine; may not exist here", None
        missing = needs_secrets(it)
        if same:
            if missing and it["key"].split("@", 1)[1] not in adapter.known_marketplaces():
                return UNCERTAIN, "marketplace URL carries credentials (%s); add it here by hand" % ", ".join(missing), None
            return VIABLE, "same harness", None  # an already-registered marketplace needs no credentials from us
        if missing:
            return UNCERTAIN, "marketplace URL carries credentials (%s); add it here by hand" % ", ".join(missing), None
        # A cached verdict only counts for this plugin from this exact source, ref and version.
        cached = (cache or {}).get(it_cache_key(it))
        if cached and cached.get("version") == it.get("version") and fresh(cached):
            return cached["verdict"], cached["reason"] + " (cached)", cached.get("evidence")
        return check_plugin(it, target, fetch)
    return UNCERTAIN, "no rule for %s" % kind, None
