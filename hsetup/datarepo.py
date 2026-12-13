"""The user's PRIVATE data repo: layout, GitHub/git plumbing, local machine state."""
import json
import platform
import re
import secrets
import shutil
import subprocess
from pathlib import Path

from .core import IGNORED_NAMES, dump_json, hsetup_home, item_id, load_json, normalize_remote, now

MARKER = "harness-setup.json"
SCHEMA = 1
CATEGORIES = {
    "plugins": ("plugin",), "skills": ("skill",), "mcp": ("mcp",),
    "instructions": ("instructions",), "settings": ("setting",), "memory": ("memory",),
    "hooks-permissions": ("hook", "permission"),
}
DEFAULT_SCOPE = ["plugins", "skills", "mcp", "instructions", "settings"]


# ---------- local machine state (shared by every harness on this machine) ----------

def state_path():
    return hsetup_home() / "state.json"


def load_state():
    return load_json(state_path())


def save_state(state):
    dump_json(state_path(), state)


def data_dir():
    return hsetup_home() / "data"


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "machine"


def suggest_name():
    name = ""
    if platform.system() == "Darwin":
        name = _out(["scutil", "--get", "ComputerName"])
    return slug(name or platform.node().split(".")[0] or "machine")


def ensure_machine(nickname=None):
    state = load_state()
    if not state.get("machine_id"):
        nick = slug(nickname or suggest_name())
        state.update(machine_id="%s-%s" % (nick, secrets.token_hex(2)), nickname=nick,
                     os=platform.system(), created=now())
        save_state(state)
    return state


def kinds_for(scope):
    return {k for cat in scope for k in CATEGORIES.get(cat, ())}


# ---------- shell helpers ----------

def _out(cmd, cwd=None):
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=120)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def run(cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("command failed: %s\n%s" % (" ".join(cmd), (r.stderr or r.stdout).strip()))
    return r.stdout.strip()


def gh_ready():
    if not shutil.which("gh"):
        return "missing"
    r = subprocess.run(["gh", "auth", "status"], capture_output=True, text=True)
    return "ok" if r.returncode == 0 else "logged-out"


def gh_user():
    return _out(["gh", "api", "user", "--jq", ".login"])


# ---------- repo lifecycle ----------

def repo_check(repo):
    """missing | empty | ours | foreign"""
    info = _out(["gh", "repo", "view", repo, "--json", "isEmpty,isPrivate"])
    if not info:
        return {"status": "missing"}
    info = json.loads(info)
    if info.get("isEmpty"):
        return {"status": "empty", "private": info.get("isPrivate")}
    has_marker = bool(_out(["gh", "api", "repos/%s/contents/%s" % (repo, MARKER), "--jq", ".name"]))
    return {"status": "ours" if has_marker else "foreign", "private": info.get("isPrivate")}


def verify_destination(repo=None, clone=None):
    """Refuse to read from / write to anything but a PRIVATE repo that is really the push target.
    Fails closed: if visibility can't be confirmed, nothing is written or pushed."""
    repo = repo or load_state().get("repo")
    if not repo:
        raise SystemExit("not connected to a data repo yet")
    info = repo_check(repo)
    if info["status"] == "missing":
        raise SystemExit("cannot confirm %s is private (unreachable or deleted); refusing to back up" % repo)
    if info.get("private") is not True:
        raise SystemExit("%s is PUBLIC; a setup repo holds personal config. Make it private "
                         "(gh repo edit %s --visibility private) or pick another repo." % (repo, repo))
    d = Path(clone) if clone else data_dir()
    if (d / ".git").is_dir():
        # `git push` uses the PUSH urls (pushurl / pushInsteadOf), which can differ from the fetch url
        urls = []
        for extra in ([], ["--push"]):
            out = _out(["git", "remote", "get-url", *extra, "--all", "origin"], cwd=d)
            urls += [u.strip() for u in out.splitlines() if u.strip()]
        want = "github.com/%s" % repo.lower()
        bad = sorted({normalize_remote(u) or u for u in urls if normalize_remote(u) != want})
        if not urls or bad:
            raise SystemExit("the local data clone pushes to %s, not %s; run the setup skill again"
                             % (", ".join(bad) or "nowhere (no origin)", repo))


def connect(repo, create=False, wipe=False):
    info = repo_check(repo)
    status = info["status"]
    if status != "missing" and info.get("private") is not True:
        raise SystemExit("%s is PUBLIC; refusing to use it for personal config. Make it private "
                         "(gh repo edit %s --visibility private) or pick another name." % (repo, repo))
    if status == "missing":
        if not create:
            raise SystemExit("repo %s does not exist (pass --create)" % repo)
        run(["gh", "repo", "create", repo, "--private",
             "--description", "My AI-harness setup (managed by harness-setup)"])
    elif status == "foreign" and not wipe:
        raise SystemExit("repo %s has unrelated content; pick another name or pass --wipe" % repo)
    d = data_dir()
    d.parent.mkdir(parents=True, exist_ok=True)
    fresh = d.with_name(d.name + ".new")  # clone aside, verify, and only then replace the old clone
    if fresh.exists():
        shutil.rmtree(fresh)
    try:
        run(["gh", "repo", "clone", repo, str(fresh)])
        verify_destination(repo, clone=fresh)
    except BaseException:
        shutil.rmtree(fresh, ignore_errors=True)
        raise
    if d.exists():
        shutil.rmtree(d)
    fresh.rename(d)
    if status in ("missing", "empty"):
        run(["git", "checkout", "-B", "main"], cwd=d)
    if wipe:
        for p in d.iterdir():
            if p.name != ".git":
                shutil.rmtree(p) if p.is_dir() else p.unlink()
    if not (d / MARKER).exists():
        dump_json(d / MARKER, {"tool": "harness-setup", "schema": SCHEMA, "created": now()})
        (d / "README.md").write_text(
            "# My harness setup\n\nPrivate backup managed by "
            "[harness-setup](https://github.com/gunavanth-gowda/harness-setup). "
            "Layout: `machines/<machine>/<harness>/{global,projects/<project>}`.\n")
        commit_push("harness-setup: initialise data repo", repo=repo)
    state = load_state()
    state["repo"] = repo
    save_state(state)
    return status


def pull():
    d = data_dir()
    if not (d / ".git").is_dir():
        return
    r = subprocess.run(["git", "pull", "--rebase", "--autostash", "--quiet"], cwd=d,
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("could not update the data repo at %s:\n%s\nResolve it there "
                         "(git status), then retry." % (d, (r.stderr or r.stdout).strip()))


def _identity():
    """A fresh machine may have no git identity; fall back to the GitHub noreply one."""
    if _out(["git", "config", "user.email"], cwd=data_dir()):
        return []
    login = gh_user() or "harness-setup"
    return ["-c", "user.name=%s" % login, "-c", "user.email=%s@users.noreply.github.com" % login]


def commit_push(message, push=True, repo=None):
    d = data_dir()
    if push:  # refuse before committing, so nothing from a refused destination is left in the clone
        target = repo or load_state().get("repo")
        if target:
            verify_destination(target)
    run(["git", "add", "-A"], cwd=d)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=d).returncode == 0:
        return False
    run(["git"] + _identity() + ["commit", "-q", "-m", message], cwd=d)
    if not push:
        return True
    push = subprocess.run(["git", "push", "-q", "-u", "origin", "HEAD"], cwd=d,
                          capture_output=True, text=True)
    if push.returncode != 0:
        hint = ("someone else pushed first; run the command again" if "fetch first" in push.stderr
                or "non-fast-forward" in push.stderr else "try `gh auth setup-git`")
        raise SystemExit("committed locally but push failed (%s):\n%s" % (hint, push.stderr.strip()))
    return True


# ---------- capture layout ----------

def _write_items(dst, items, meta):
    if dst.exists():
        shutil.rmtree(dst)
    files = dst / "files"
    clean = []
    for it in items:
        it = dict(it)
        src = it.pop("_path", None)
        if src:
            shutil.copytree(src, files / it["kind"] / it["key"], symlinks=True,
                            ignore=shutil.ignore_patterns(*IGNORED_NAMES))
        clean.append(it)
    dump_json(dst / "inventory.json", dict(meta, items=clean))


def write_capture(root, machine, harness, global_items, projects=None, kinds=None, skipped=None):
    """projects: {key: {"name", "remote", "items"}}. Projects not passed are kept as-is.
    `kinds` = the item kinds this capture covers. A restore may only treat an item as
    deleted when the capture explicitly covered its kind; unknown coverage means no deletes."""
    root = Path(root)
    base = root / "machines" / machine["machine_id"] / harness
    covered = sorted(set(kinds) if kinds is not None else {i["kind"] for i in global_items})
    # items the capture deliberately left out (e.g. a skill with an escaping symlink): a restore
    # must never read their absence as "the user removed it"
    left_out = sorted("%s:%s" % (s["kind"], s["key"]) for s in (skipped or []) if s["kind"] != "project")
    meta = {"harness": harness, "machine": machine["machine_id"], "captured_at": now(),
            "kinds": covered, "skipped": left_out}
    index = load_json(root / "projects.json")
    for key, proj in (projects or {}).items():  # check everything first so a refusal writes nothing
        known = index.get(key)
        if known and known.get("remote") != proj.get("remote"):
            raise SystemExit("project key %s already belongs to a different project (%s vs %s); "
                             "refusing to overwrite it" % (key, known.get("remote"), proj.get("remote")))
    _write_items(base / "global", global_items, meta)
    for key, proj in (projects or {}).items():
        _write_items(base / "projects" / key, proj["items"], dict(meta, project=key))
        index[key] = {"name": proj["name"], "remote": proj.get("remote")}
        if not proj.get("remote"):
            index[key]["machine"] = machine["machine_id"]  # remote-less: belongs to this machine only
    if index:
        dump_json(root / "projects.json", index)
    mfile = root / "machines" / machine["machine_id"] / "machine.json"
    m = load_json(mfile)
    m.update(nickname=machine.get("nickname"), os=machine.get("os"))
    m["harnesses"] = sorted(set(m.get("harnesses", [])) | {harness})
    dump_json(mfile, m)


def list_sources(root):
    root = Path(root)
    out = []
    for inv in sorted(root.glob("machines/*/*/global/inventory.json")):
        data = load_json(inv)
        hdir = inv.parent.parent
        out.append({
            "machine": hdir.parent.name,
            "nickname": load_json(hdir.parent / "machine.json").get("nickname"),
            "harness": hdir.name,
            "captured_at": data.get("captured_at"),
            "items": len(data.get("items", [])),
            "projects": sorted(p.name for p in (hdir / "projects").glob("*") if p.is_dir()),
        })
    return out


def load_capture(root, machine, harness, project=None):
    base = Path(root) / "machines" / machine / harness
    base = base / "projects" / project if project else base / "global"
    data = load_json(base / "inventory.json")
    items = []
    for it in data.get("items", []):
        it = dict(it, origin={"machine": machine, "harness": harness, "project": project},
                  captured_at=data.get("captured_at"))
        f = base / "files" / it["kind"] / it["key"]
        if f.exists():
            it["_files"] = str(f)
        items.append(it)
    return items


def captured_project_keys(root, machine, harness):
    """Project keys this machine/harness has already captured."""
    return {p.name for p in Path(root).glob("machines/%s/%s/projects/*" % (machine, harness)) if p.is_dir()}


def load_meta(root, machine, harness, project=None):
    """{"exists", "kinds": set | None, "skipped": set}  (kinds None = legacy/unreadable, coverage unknown)"""
    base = Path(root) / "machines" / machine / harness
    base = base / "projects" / project if project else base / "global"
    inv = base / "inventory.json"
    if not inv.is_file():
        return {"exists": False, "kinds": None, "skipped": set()}
    data = load_json(inv)
    kinds = data.get("kinds")
    return {"exists": bool(data), "kinds": set(kinds) if isinstance(kinds, list) else None,
            "skipped": set(data.get("skipped") or [])}


def project_captures(root, key):
    """Every (machine, harness) that has a capture for this project key."""
    return [(p.parents[3].name, p.parents[2].name)  # machines/<m>/<h>/projects/<key>/inventory.json
            for p in sorted(Path(root).glob("machines/*/*/projects/%s/inventory.json" % key))]


def project_index(root):
    """key -> {name, remote, machine?, captures: [machine/harness, ...]} for the whole repo."""
    out = {}
    for key, info in load_json(Path(root) / "projects.json").items():
        out[key] = dict(info, captures=["%s/%s" % c for c in project_captures(root, key)])
    return out


def resolve_sources(root, spec):
    """spec: 'all' | 'machine' | 'machine/harness' (comma-separated; nicknames accepted)."""
    available = list_sources(root)
    if spec in ("all", "*", ""):
        return [(s["machine"], s["harness"]) for s in available]
    picked = []
    for part in spec.split(","):
        m, _, h = part.strip().partition("/")
        hits = [(s["machine"], s["harness"]) for s in available
                if m in (s["machine"], s["nickname"]) and (not h or h == s["harness"])]
        if not hits:
            raise SystemExit("no capture matches %r; run `hsetup sources`" % part)
        picked += [x for x in hits if x not in picked]
    return picked


# ---------- compatibility cache ----------

def compat_path(root, harness):
    return Path(root) / "compat" / ("%s.json" % harness)


def compat_load(root, harness):
    return load_json(compat_path(root, harness))


def compat_record(root, harness, it_or_id, verdict, reason, evidence=None, version=None):
    cache = compat_load(root, harness)
    key = it_or_id if isinstance(it_or_id, str) else item_id(it_or_id)
    cache[key] = {"verdict": verdict, "reason": reason, "evidence": evidence,
                  "version": version, "checked_at": now()}
    dump_json(compat_path(root, harness), cache)
