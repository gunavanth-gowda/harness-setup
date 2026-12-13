"""Shared helpers: paths, JSON IO, the item model, secret redaction."""
import hashlib
import json
import os
import re
import subprocess
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from pathlib import Path

KINDS = ("plugin", "mcp", "skill", "instructions", "memory", "setting", "hook", "permission")
SELF_MARKETPLACE = "harness-setup"


def hsetup_home():
    return Path(os.environ.get("HSETUP_HOME") or Path.home() / ".harness-setup")


UNREADABLE = []  # config files that exist but couldn't be parsed; a capture must not trust them


def load_json_checked(path):
    """Like load_json, but remembers a file that exists and fails to parse, so callers can refuse
    to treat 'unreadable' as 'empty'."""
    p = Path(path)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        UNREADABLE.append(str(p))
        return {}


def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {} if default is None else default


def dump_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def item(kind, key, payload=None, source=None, version=None):
    """One unit of setup. `payload` must already be redacted."""
    assert kind in KINDS, kind
    return {"kind": kind, "key": key, "source": source, "version": version, "payload": payload}


def item_id(it):
    return "%s:%s" % (it["kind"], it["key"])


def fingerprint(it):
    """Content identity. Source is metadata: the same plugin added from 'o/r' or
    'https://github.com/o/r.git' is still the same installed plugin."""
    blob = json.dumps(it.get("payload"), sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def placeholder(name):
    return "<SET-ME:%s>" % name


def redact_values(mapping):
    """Replace every value of a dict (env vars, headers) with a placeholder."""
    if not isinstance(mapping, dict):
        return mapping
    return {k: placeholder(k) for k in mapping}


SAFE_USERS = ("git", "ssh", "hg", "svn")  # public login names that carry no secret
SECRET_WORDS = ("key", "token", "secret", "password", "passwd", "auth", "credential", "bearer")
TOKEN_RE = re.compile(r"^(sk-|sk_|ghp_|gho_|ghs_|github_pat_|xox[abpr]-|glpat-|AKIA|AIza)")


def _secretish(name):
    return any(w in name.lower() for w in SECRET_WORDS)


def redact_args(args):
    """Hide values passed as `--api-key X`, `--token=X`, `KEY=X`, URLs with credentials,
    or bare known token shapes."""
    out, hide = [], None
    for a in args or []:
        a = str(a)
        head, _, value = a.partition("=")
        if hide:
            out.append(placeholder(hide))
            hide = None
        elif "://" in head:  # the argument is itself a URL
            out.append(redact_url(a))
        elif "=" in a and _secretish(head):
            out.append("%s=%s" % (head, placeholder(head.lstrip("-"))))
        elif "=" in a and "://" in value:
            out.append("%s=%s" % (head, redact_url(value)))
        elif a.startswith("-") and _secretish(a):
            out.append(a)
            hide = a.lstrip("-")
        elif TOKEN_RE.match(a):
            out.append(placeholder("TOKEN"))
        else:
            out.append(a)
    return out


def redact_url(url):
    """Hide secret-looking query parameters and any password in the URL."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    query = urlencode([(k, placeholder(k) if _secretish(k) or TOKEN_RE.match(v) else v)
                       for k, v in parse_qsl(parts.query, keep_blank_values=True)], safe="<>:")
    netloc = parts.netloc
    if "@" in netloc:
        userinfo, host = netloc.rsplit("@", 1)
        if userinfo not in SAFE_USERS:  # user:password, a bare token, or any other login
            netloc = placeholder("URL_CREDENTIALS") + "@" + host
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def needs_secrets(it):
    blob = json.dumps([it.get("payload"), it.get("source")])
    return sorted({part.split(">", 1)[0] for part in blob.split("<SET-ME:")[1:]})


def tree_digest(root):
    """Stable digest of a directory's files (for drift detection)."""
    h = hashlib.sha256()
    root = Path(root)
    if root.is_dir():
        for p in sorted(root.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and p.name != ".DS_Store":
                h.update(p.relative_to(root).as_posix().encode())
                h.update(p.read_bytes())
    return h.hexdigest()[:16]


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


CASE_INSENSITIVE_HOSTS = ("github.com", "gitlab.com", "bitbucket.org")


def normalize_remote(url):
    """git@github.com:o/r.git, https://github.com/o/r -> github.com/o/r.
    The host is always lower-cased; the path only on hosts known to ignore case (a self-hosted
    server may treat Team/App and team/app as different repositories)."""
    url = (url or "").strip()
    if not url:
        return None
    if url.startswith("git@"):
        url = url[4:].replace(":", "/", 1)
    for prefix in ("https://", "http://", "ssh://", "git://"):
        if url.startswith(prefix):
            url = url[len(prefix):]
    url = url.split("@", 1)[-1] if "@" in url.split("/", 1)[0] else url
    url = url.rstrip("/")
    if url.endswith(".git"):
        url = url[:-4]
    host, _, path = url.partition("/")
    host = host.lower()
    if host in CASE_INSENSITIVE_HOSTS:
        path = path.lower()
    return host + ("/" + path if path else "")


def machine_id():
    return load_json(hsetup_home() / "state.json").get("machine_id")


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "project"


def project_key(remote, folder_name, path=None, machine=None):
    """A stable, collision-resistant ID for a project.

    With a git remote: `<repo-name>-<hash of the canonical remote>`, so the same project matches
    across machines whatever the local path, and distinct remotes can never alias (the hash covers
    the whole remote, not a lossy rewrite of it).
    Without one: `local-<name>-<hash of machine+path>`. That is unique per checkout and is NEVER
    matched across machines automatically; the user maps it explicitly with --project-key."""
    rem = normalize_remote(remote)
    if rem:
        ident, name, prefix = "remote:" + rem, rem.rsplit("/", 1)[-1], ""
    else:
        ident, name, prefix = "local:%s:%s" % (machine or machine_id() or "?", path or folder_name), folder_name, "local-"
    return "%s%s-%s" % (prefix, _slug(name), hashlib.sha256(ident.encode()).hexdigest()[:10])


def legacy_project_key(remote, folder_name):
    """The pre-hash format. Only used to recognise old captures and ask the user to confirm them."""
    base = normalize_remote(remote) or "local/" + folder_name
    return base.replace("/", "__")


def git_remote(path):
    try:
        r = subprocess.run(["git", "-C", str(path), "remote", "get-url", "origin"],
                           capture_output=True, text=True, timeout=10)
        return (r.stdout.strip() or None) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


# ---------- source identity & verdict-cache keys ----------

def source_id(src):
    """Where a marketplace really comes from, comparable across harnesses
    (Claude's github 'o/r' and Codex's 'https://github.com/o/r.git' are the same place)."""
    if not src:
        return None
    kind = src.get("type")
    if kind == "github" and src.get("repo"):
        return normalize_remote("github.com/%s" % src["repo"])
    if kind == "git" and src.get("url"):  # a redacted login is dropped, host + path still identify it
        return normalize_remote(src["url"])
    if kind == "local" and src.get("path"):
        return "local:%s" % src["path"]
    return None


def cache_key(item_id_, sid, ref=None):
    """A compat verdict is only valid for this item from this exact source and ref."""
    return "%s|%s|%s" % (item_id_, sid or "?", ref or "")


def it_cache_key(it):
    src = it.get("source") or {}
    return cache_key(item_id(it), source_id(src), src.get("ref"))


# ---------- files that must not leave the item they belong to ----------

SKIPPED = []  # (kind, key, reason) for things a capture refused; the CLI reports them


def skip(kind, key, reason):
    SKIPPED.append({"kind": kind, "key": key, "reason": reason})


IGNORED_NAMES = (".DS_Store", "__pycache__", ".git")  # never copied, so never scanned either


def unsafe_links(root):
    """Symlinks under `root` that are absolute or point outside it. Copying those
    (or restoring them elsewhere) would pull in or expose unrelated files."""
    root = Path(root)
    base = root.resolve()
    bad = []
    for p in root.rglob("*"):
        if not p.is_symlink() or any(part in IGNORED_NAMES for part in p.relative_to(root).parts):
            continue
        target = os.readlink(p)
        try:
            inside = not os.path.isabs(target) and (p.parent / target).resolve().relative_to(base) is not None
        except ValueError:
            inside = False
        if not inside:
            bad.append("%s -> %s" % (p.relative_to(root).as_posix(), target))
    return bad
