"""Codex adapter: read ~/.codex/config.toml, skills, AGENTS.md, memories."""
import os
import shutil
import tomllib
from pathlib import Path

from ..core import (SELF_MARKETPLACE, UNREADABLE, item, redact_args, redact_url, redact_values, skip, source_id,
                    tree_digest, unsafe_links)

NAME = "codex"
CLI = "codex"
SKIP_SETTINGS = ("notify",)  # machine-specific paths
HARNESS_MARKERS = ("request_user_input", "update_plan", "apply_patch", "PLUGIN_ROOT",
                   "CODEX_HOME", "spawn_agent")


def home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def detect():
    return home().is_dir() or shutil.which(CLI) is not None


def config():
    path = home() / "config.toml"
    if not path.exists():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        UNREADABLE.append(str(path))  # present but unparsable: callers must not treat it as empty
        return {}


def neutral_source(m):
    m = m or {}
    if m.get("source_type") == "git":
        url = redact_url(m["source"]) if m.get("source") else None
        return {"type": "git", "url": url, "ref": m.get("ref")}
    if m.get("source_type") == "local":
        return {"type": "local", "path": m.get("source")}
    return None


def neutral_mcp(spec):
    out = {"type": "http" if spec.get("url") else "stdio"}
    for key in ("command", "args", "url", "bearer_token_env_var"):
        if spec.get(key) is not None:
            out[key] = spec[key]
    if "args" in out:
        out["args"] = redact_args(out["args"])
    if "url" in out:
        out["url"] = redact_url(out["url"])
    if spec.get("env"):
        out["env"] = redact_values(spec["env"])
    if spec.get("http_headers"):
        out["headers"] = redact_values(spec["http_headers"])
    return out


def capture_global():
    cfg = config()
    mkts = cfg.get("marketplaces") or {}
    items = []
    for pid, p in sorted((cfg.get("plugins") or {}).items()):
        if not (p or {}).get("enabled", True) or "@" not in pid or pid.endswith("@" + SELF_MARKETPLACE):
            continue
        mkt = pid.split("@", 1)[1]
        items.append(item("plugin", pid, source=neutral_source(mkts.get(mkt))))
    for name, spec in sorted((cfg.get("mcp_servers") or {}).items()):
        items.append(item("mcp", name, payload=neutral_mcp(spec)))
    skills = home() / "skills"
    if skills.is_dir():
        for d in sorted(p for p in skills.iterdir()
                        if not p.name.startswith(".") and (p / "SKILL.md").is_file()):
            bad = unsafe_links(d)
            if bad:
                skip("skill", d.name, "symlink leaves the skill folder: " + "; ".join(bad[:3]))
                continue
            it = item("skill", d.name, payload={"digest": tree_digest(d)})
            it["_path"] = str(d)
            items.append(it)
    md = home() / "AGENTS.md"
    if md.is_file():
        items.append(item("instructions", "global", payload={"text": md.read_text(encoding="utf-8")}))
    mem = home() / "memories"
    if mem.is_dir() and any(mem.iterdir()):
        bad = unsafe_links(mem)
        if bad:
            skip("memory", "home", "symlink leaves the memory folder: " + "; ".join(bad[:3]))
        else:
            it = item("memory", "home", payload={"digest": tree_digest(mem)})
            it["_path"] = str(mem)
            items.append(it)
    for key, value in sorted(cfg.items()):
        if not isinstance(value, (dict, list)) and key not in SKIP_SETTINGS:
            items.append(item("setting", "config.toml#" + key,
                              payload={"file": "config.toml", "key": key, "value": value}))
    return items


def project_candidates():
    # ponytail: Codex keeps no personal per-project files besides trust flags; add when it does.
    return []


def capture_project(path):
    return []


def supports(it, project=False):
    kind, payload = it["kind"], it.get("payload") or {}
    if project:
        return "Codex has no personal per-project setup to restore into"
    if kind == "mcp":
        if payload.get("type") not in ("stdio", "http"):
            return "Codex supports stdio and streamable-HTTP MCP servers only"
    if kind in ("setting", "hook", "permission"):
        # ponytail: no TOML writer in stdlib; edit config.toml by hand until one is worth adding.
        return "set by hand in ~/.codex/config.toml (%s)" % (payload.get("key") or it["key"])
    return None


def extra_header_problem(payload):
    """Codex HTTP MCP can only send a bearer token from an env var."""
    headers = payload.get("headers") or {}
    others = [h for h in headers if h.lower() != "authorization"]
    return "headers %s can't be expressed in Codex" % others if others else None


def marketplace_add_args(source):
    if not source:
        return None
    if source["type"] == "github":
        args = [source["repo"]]
    elif source["type"] == "git":
        args = [source["url"]]
    else:
        return None
    if source.get("ref"):
        args += ["--ref", source["ref"]]
    return args


def install_actions(it, files_dir=None, project_path=None, known_marketplaces=()):
    kind, key, payload = it["kind"], it["key"], it.get("payload") or {}
    if kind == "plugin":
        acts = []
        mkt = key.split("@", 1)[1]
        if mkt not in known_marketplaces:
            args = marketplace_add_args(it.get("source"))
            if args and not any("<SET-ME:" in a for a in args):
                acts.append({"run": [CLI, "plugin", "marketplace", "add"] + args})
        acts.append({"run": [CLI, "plugin", "add", key]})
        return acts
    if kind == "mcp":
        cmd = [CLI, "mcp", "add", key]
        if payload.get("type") == "http":
            cmd += ["--url", payload["url"]]
            env_var = payload.get("bearer_token_env_var")
            if env_var:
                cmd += ["--bearer-token-env-var", env_var]
            return [{"run": cmd}]
        for k, v in sorted((payload.get("env") or {}).items()):
            cmd += ["--env", "%s=%s" % (k, v)]
        return [{"run": cmd + ["--", payload["command"]] + list(payload.get("args") or [])}]
    if kind == "skill":
        return [{"copy_dir": str(files_dir), "dst": str(home() / "skills" / key)}]
    if kind == "memory":
        return [{"copy_dir": str(files_dir), "dst": str(home() / "memories")}]
    if kind == "instructions":
        return [{"write": str(home() / "AGENTS.md"), "text": payload["text"]}]
    return None


def remove_actions(it, project_path=None):
    kind, key = it["kind"], it["key"]
    if kind == "plugin":
        return [{"run": [CLI, "plugin", "remove", key]}]
    if kind == "mcp":
        return [{"run": [CLI, "mcp", "remove", key]}]
    if kind == "skill":
        return [{"rmtree": str(home() / "skills" / key)}]
    return None


def known_marketplaces():
    """name -> where it really comes from (None if it can't be told)."""
    known = {name: source_id(neutral_source(m)) for name, m in (config().get("marketplaces") or {}).items()}
    for bundled in ("openai-bundled", "openai-curated", "openai-primary-runtime"):
        known[bundled] = "bundled:" + bundled  # always the harness's own, wherever this machine keeps it
    return known


def recovery_paths(project_path=None):
    return [str(home() / "config.toml")]
