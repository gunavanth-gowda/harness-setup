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


SECRET_WORDS = ("key", "token", "secret", "password", "passwd", "auth", "credential", "bearer")
TOKEN_RE = re.compile(r"^(sk-|sk_|ghp_|gho_|ghs_|github_pat_|xox[abpr]-|glpat-|AKIA|AIza)")


def _secretish(name):
    return any(w in name.lower() for w in SECRET_WORDS)


def redact_args(args):
    """Hide values passed as `--api-key X`, `--token=X`, `KEY=X`, or bare known token shapes."""
    out, hide = [], None
    for a in args or []:
        a = str(a)
        if hide:
            out.append(placeholder(hide))
            hide = None
        elif "=" in a and _secretish(a.split("=", 1)[0]):
            name = a.split("=", 1)[0]
            out.append("%s=%s" % (name, placeholder(name.lstrip("-"))))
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
        netloc = placeholder("URL_CREDENTIALS") + "@" + netloc.rsplit("@", 1)[1]
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def needs_secrets(it):
    blob = json.dumps(it.get("payload"))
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


def normalize_remote(url):
    """git@github.com:o/r.git, https://github.com/o/r -> github.com/o/r"""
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
    return url.lower()


def project_key(remote, folder_name):
    base = normalize_remote(remote) or "local/" + folder_name
    return base.replace("/", "__")


def git_remote(path):
    try:
        r = subprocess.run(["git", "-C", str(path), "remote", "get-url", "origin"],
                           capture_output=True, text=True, timeout=10)
        return (r.stdout.strip() or None) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None
