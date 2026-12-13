"""Claude Code adapter: read ~/.claude + ~/.claude.json, emit install/remove actions."""
import json
import os
import re
import shutil
from pathlib import Path

from ..core import (SELF_MARKETPLACE, git_remote, item, load_json_checked as load_json, normalize_remote,
                    project_key, redact_args, redact_url, redact_values, skip, source_id,
                    tree_digest, unsafe_links)

NAME = "claude"
CLI = "claude"
PLUGIN_SETTING_KEYS = ("enabledPlugins", "extraKnownMarketplaces")
REDACT_SETTING_KEYS = ("env", "apiKeyHelper", "awsAuthRefresh", "awsCredentialExport")
# Words in a SKILL.md that only make sense inside Claude Code.
HARNESS_MARKERS = ("AskUserQuestion", "TodoWrite", "TaskCreate", "Task tool", "Skill tool",
                   "CLAUDE_PLUGIN_ROOT", "ExitPlanMode", "mcp__")


def home():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def claude_json():
    return Path(os.environ.get("HSETUP_CLAUDE_JSON") or Path.home() / ".claude.json")


def detect():
    return home().is_dir() or shutil.which(CLI) is not None


def memory_dir():
    """Claude's auto-memory folder for the home-directory 'project'."""
    encoded = re.sub(r"[^A-Za-z0-9]", "-", str(Path.home()))
    return home() / "projects" / encoded / "memory"


# ---------- sources & MCP specs in neutral form ----------

def neutral_source(src):
    src = src or {}
    kind = src.get("source")
    if kind == "github":
        return {"type": "github", "repo": src.get("repo"), "ref": src.get("ref")}
    if kind in ("git", "url"):
        return {"type": "git", "url": redact_url(src["url"]) if src.get("url") else None, "ref": src.get("ref")}
    if kind in ("directory", "file"):
        return {"type": "local", "path": src.get("path")}
    return {"type": "unknown", "raw": src} if src else None


def neutral_mcp(spec):
    spec = dict(spec)
    kind = spec.get("type") or ("stdio" if "command" in spec else "http")
    out = {"type": kind}
    for key in ("command", "args", "url"):
        if spec.get(key) is not None:
            out[key] = spec[key]
    if "args" in out:
        out["args"] = redact_args(out["args"])
    if "url" in out:
        out["url"] = redact_url(out["url"])
    if spec.get("env"):
        out["env"] = redact_values(spec["env"])
    if spec.get("headers"):
        out["headers"] = redact_values(spec["headers"])
    return out


def native_mcp(neutral):
    spec = {k: v for k, v in neutral.items() if k in ("type", "command", "args", "url", "env", "headers")}
    if neutral.get("bearer_token_env_var"):
        spec.setdefault("headers", {})["Authorization"] = "Bearer ${%s}" % neutral["bearer_token_env_var"]
    return spec


# ---------- capture ----------

def _plugins(settings):
    known = load_json(home() / "plugins" / "known_marketplaces.json")
    sources = {name: m.get("source") for name, m in known.items() if isinstance(m, dict)}
    for name, m in (settings.get("extraKnownMarketplaces") or {}).items():
        sources[name] = (m or {}).get("source", sources.get(name))
    installed = load_json(home() / "plugins" / "installed_plugins.json").get("plugins", {})
    out = []
    for pid, enabled in sorted((settings.get("enabledPlugins") or {}).items()):
        if not enabled or "@" not in pid or pid.endswith("@" + SELF_MARKETPLACE):
            continue
        mkt = pid.split("@", 1)[1]
        entries = installed.get(pid) or [{}]
        out.append(item("plugin", pid, source=neutral_source(sources.get(mkt)),
                        version=entries[0].get("version")))
    return out


def _setting_items(path_label, settings):
    out = []
    for key, value in sorted(settings.items()):
        if key in PLUGIN_SETTING_KEYS:
            continue
        if key in REDACT_SETTING_KEYS:
            value = redact_values(value) if isinstance(value, dict) else "<SET-ME:%s>" % key
        kind = {"hooks": "hook", "permissions": "permission"}.get(key, "setting")
        out.append(item(kind, "%s#%s" % (path_label, key),
                        payload={"file": path_label, "key": key, "value": value}))
    return out


def capture_global():
    settings = load_json(home() / "settings.json")
    items = _plugins(settings)
    for name, spec in sorted((load_json(claude_json()).get("mcpServers") or {}).items()):
        items.append(item("mcp", name, payload=neutral_mcp(spec)))
    skills = home() / "skills"
    if skills.is_dir():
        for d in sorted(p for p in skills.iterdir() if (p / "SKILL.md").is_file()):
            bad = unsafe_links(d)
            if bad:
                skip("skill", d.name, "symlink leaves the skill folder: " + "; ".join(bad[:3]))
                continue
            it = item("skill", d.name, payload={"digest": tree_digest(d)})
            it["_path"] = str(d)
            items.append(it)
    md = home() / "CLAUDE.md"
    if md.is_file():
        items.append(item("instructions", "global", payload={"text": md.read_text(encoding="utf-8")}))
    mem = memory_dir()
    if mem.is_dir() and any(mem.iterdir()):
        bad = unsafe_links(mem)
        if bad:
            skip("memory", "home", "symlink leaves the memory folder: " + "; ".join(bad[:3]))
        else:
            it = item("memory", "home", payload={"digest": tree_digest(mem)})
            it["_path"] = str(mem)
            items.append(it)
    items += _setting_items("settings.json", settings)
    local = load_json(home() / "settings.local.json")
    items += _setting_items("settings.local.json", local)
    return items


def project_candidates():
    out = []
    for path, cfg in sorted((load_json(claude_json()).get("projects") or {}).items()):
        p = Path(path)
        if not p.is_dir() or p == Path.home():
            continue
        remote = git_remote(p)
        out.append({"path": str(p), "name": p.name, "remote": normalize_remote(remote),
                    "key": project_key(remote, p.name, path=str(p))})
    return out


def capture_project(path):
    """Only personal/local files: things the project's own git does NOT carry."""
    p = Path(path)
    cfg = (load_json(claude_json()).get("projects") or {}).get(str(p), {})
    items = [item("mcp", name, payload=neutral_mcp(spec))
             for name, spec in sorted((cfg.get("mcpServers") or {}).items())]
    local_settings = p / ".claude" / "settings.local.json"
    if local_settings.is_file():
        items += _setting_items(".claude/settings.local.json", load_json(local_settings))
    local_md = p / "CLAUDE.local.md"
    if local_md.is_file():
        items.append(item("instructions", "CLAUDE.local.md",
                          payload={"text": local_md.read_text(encoding="utf-8")}))
    return items


# ---------- install / remove ----------

def supports(it, project=False):
    """Kind-level limits of this harness. None = no objection."""
    if it["kind"] == "mcp" and it["payload"].get("type") not in ("stdio", "http", "sse", "ws"):
        return "unknown MCP transport %r" % it["payload"].get("type")
    if project and it["kind"] in ("plugin", "skill", "memory"):
        return "project-level %s is not captured" % it["kind"]
    return None


def instructions_path(it, project_path=None):
    if project_path:
        return Path(project_path) / "CLAUDE.local.md"
    return home() / "CLAUDE.md"


def marketplace_add_arg(source):
    if not source:
        return None
    if source["type"] == "github":
        return source["repo"]
    if source["type"] == "git":
        return source["url"]
    return None


def install_actions(it, files_dir=None, project_path=None, known_marketplaces=()):
    kind, key, payload = it["kind"], it["key"], it.get("payload") or {}
    if kind == "plugin":
        acts = []
        mkt = key.split("@", 1)[1]
        if mkt not in known_marketplaces:
            arg = marketplace_add_arg(it.get("source"))
            if arg and "<SET-ME:" not in arg:
                acts.append({"run": [CLI, "plugin", "marketplace", "add", arg]})
        acts.append({"run": [CLI, "plugin", "install", key]})
        return acts
    if kind == "mcp":
        scope = "local" if project_path else "user"
        act = {"run": [CLI, "mcp", "add-json", "-s", scope, key, json.dumps(native_mcp(payload))]}
        if project_path:
            act["cwd"] = str(project_path)
        return [act]
    if kind == "skill":
        return [{"copy_dir": str(files_dir), "dst": str(home() / "skills" / key)}]
    if kind == "memory":
        return [{"copy_dir": str(files_dir), "dst": str(memory_dir())}]
    if kind == "instructions":
        return [{"write": str(instructions_path(it, project_path)), "text": payload["text"]}]
    if kind in ("setting", "hook", "permission"):
        base = Path(project_path) if project_path else home()
        return [{"json_set": str(base / payload["file"]), "key": payload["key"],
                 "value": payload["value"]}]
    return None


def remove_actions(it, project_path=None):
    kind, key = it["kind"], it["key"]
    if kind == "plugin":
        return [{"run": [CLI, "plugin", "uninstall", key]}]
    if kind == "mcp":
        act = {"run": [CLI, "mcp", "remove", "-s", "local" if project_path else "user", key]}
        if project_path:
            act["cwd"] = str(project_path)
        return [act]
    if kind == "skill":
        return [{"rmtree": str(home() / "skills" / key)}]
    if kind in ("setting", "hook", "permission"):
        base = Path(project_path) if project_path else home()
        p = it["payload"]
        return [{"json_del": str(base / p["file"]), "key": p["key"]}]
    return None  # instructions / memory are never deleted, only replaced


def known_marketplaces():
    """name -> where it really comes from (None if it can't be told)."""
    known = {name: source_id(neutral_source((m or {}).get("source")))
             for name, m in load_json(home() / "plugins" / "known_marketplaces.json").items()}
    for name, m in (load_json(home() / "settings.json").get("extraKnownMarketplaces") or {}).items():
        known.setdefault(name, source_id(neutral_source((m or {}).get("source"))))
    return known


def recovery_paths(project_path=None):
    """Config files a plugin/MCP command can change. Everything is copied for recovery; on a failed
    step only what the commands themselves own is rolled back, and busy files only by key
    (the running session rewrites ~/.claude.json and settings.json constantly)."""
    plugins = home() / "plugins"
    out = [{"path": str(plugins / "installed_plugins.json")}, {"path": str(plugins / "known_marketplaces.json")},
           {"path": str(home() / "settings.json"), "keys": [["enabledPlugins"], ["extraKnownMarketplaces"]]},
           {"path": str(home() / "settings.local.json"), "rollback": False},
           {"path": str(claude_json()), "keys": [["mcpServers"]] + (
               [["projects", str(project_path), "mcpServers"]] if project_path else [])}]
    if project_path:
        out.append({"path": str(Path(project_path) / ".claude" / "settings.local.json"), "rollback": False})
    return out
