"""Merge captures -> triage against this harness -> one plan -> one approved batch run."""
import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path

from . import adapters, compat, core
from .core import (fingerprint, hsetup_home, item_id, it_cache_key, load_json, dump_json, now, source_id,
                   unsafe_links)
from .datarepo import compat_load, compat_record, load_capture, load_meta

REMOVABLE = ("plugin", "mcp", "skill", "setting", "hook", "permission")
HARNESS_SPECIFIC = ("setting", "hook", "permission", "memory")


def merge(captures):
    """captures: lists of items. Same id -> newest captured_at wins; losers reported."""
    merged, overridden = {}, []
    for items in captures:
        for it in items:
            key = item_id(it)
            cur = merged.get(key)
            if cur is None or (it.get("captured_at") or "") > (cur.get("captured_at") or ""):
                if cur is not None and fingerprint(cur) != fingerprint(it):
                    overridden.append({"id": key, "dropped": cur["origin"], "kept": it["origin"]})
                merged[key] = it
            elif fingerprint(cur) != fingerprint(it):
                overridden.append({"id": key, "dropped": it["origin"], "kept": cur["origin"]})
    return merged, overridden


def translate(it, target):
    """Cross-harness payload tweaks that are always safe."""
    origin = (it.get("origin") or {}).get("harness")
    if it["kind"] == "instructions" and origin and origin != target:
        lines = it["payload"]["text"].splitlines()
        kept = [l for l in lines if not l.lstrip().startswith("@")]
        note = "" if len(kept) == len(lines) else (
            "\n<!-- harness-setup: dropped %d %s-only @import line(s) -->\n" % (len(lines) - len(kept), origin))
        it = dict(it, payload=dict(it["payload"], text="\n".join(kept) + "\n" + note))
    return it


def coverage(root, sources, project, mode):
    """Item kinds that EVERY selected source explicitly captured. Replace may delete a local
    item only when it is absent from a capture that covered its kind; a missing, legacy or
    partial capture never counts as 'the user removed it'."""
    covered = None
    for machine, harness in sources:
        meta = load_meta(root, machine, harness, project)
        where = "%s/%s%s" % (machine, harness, " (project %s)" % project if project else "")
        if not meta["exists"]:
            if mode == "replace":
                raise SystemExit("replace refused: %s has no capture. Use add-on mode, or back it up first." % where)
            continue
        if meta["kinds"] is None:
            if mode == "replace":
                raise SystemExit("replace refused: %s was captured by an older version without scope info. "
                                 "Back it up again, or use add-on mode." % where)
            continue
        covered = set(meta["kinds"]) if covered is None else covered & meta["kinds"]
    return covered or set()


def build(root, target, sources, kinds, mode="add", project=None, project_path=None,
          fetch=compat.gh_fetch):
    """sources: [(machine, harness)]. project: project key (with project_path the local repo)."""
    adapter = adapters.get(target)
    covered = coverage(root, sources, project, mode)
    left_out = set().union(*[load_meta(root, m, h, project)["skipped"] for m, h in sources]) if sources else set()
    merged, overridden = merge([load_capture(root, m, h, project) for m, h in sources])
    merged = {k: v for k, v in merged.items() if v["kind"] in kinds}
    core.SKIPPED.clear()
    core.UNREADABLE.clear()
    local_items = adapter.capture_project(project_path) if project else adapter.capture_global()
    if core.UNREADABLE:
        raise SystemExit("can't read local config (%s); fix or restore it first. Nothing was changed."
                         % ", ".join(sorted(set(core.UNREADABLE))))
    # local items that exist but were skipped as unsafe still occupy their name: never copy over them
    local_skipped = {"%s:%s" % (s["kind"], s["key"]) for s in core.SKIPPED if s["kind"] != "project"}
    local = {item_id(it): it for it in local_items if it["kind"] in kinds}
    known = adapter.known_marketplaces()
    cache = compat_load(root, target)

    entries, present = [], []
    for key, it in sorted(merged.items()):
        it = translate(it, target)
        if key in local_skipped:
            entries.append(_entry(it, "kept_local", "a local item with this name exists but couldn't be "
                                                    "read safely; leaving it alone"))
            continue
        have = local.get(key)
        if have and fingerprint(have) == fingerprint(it):
            present.append(key)
            continue
        if have and mode == "add":
            entries.append(_entry(it, "kept_local", "differs from incoming; add-on mode keeps yours"))
            continue
        bucket, reason, evidence = compat.triage(it, target, project=bool(project), cache=cache, fetch=fetch)
        if it["kind"] == "plugin" and "(cached)" not in reason and evidence:
            # shared across machines: record the verdict itself, never one shaped by local state below
            compat_record(root, target, it_cache_key(it), bucket, reason, evidence, it.get("version"))
        if it["kind"] == "plugin" and bucket != compat.NOT_VIABLE:
            bucket, reason = _marketplace_identity(it, known, bucket, reason)
        e = _entry(it, bucket, reason, evidence)
        if bucket != compat.NOT_VIABLE:
            acts = adapter.install_actions(it, it.get("_files"), project_path, known)
            if have:  # replace mode, conflicting config: remove first, and mark the step destructive
                acts = (adapter.remove_actions(have, project_path) or []) + (acts or [])
                e["replaces"] = True
            e["actions"] = acts or []
            if not acts:
                e.update(bucket=compat.NOT_VIABLE, reason="no install method for this kind")
        entries.append(e)

    removals, notes = [], []
    same_harness_source = any(h == target for _, h in sources)
    if mode == "replace":
        for key, it in sorted(local.items()):
            if it["kind"] in HARNESS_SPECIFIC and not same_harness_source:
                continue  # a Codex capture can never stand in for Claude settings, and vice versa
            if key in merged or it["kind"] not in REMOVABLE or key in left_out:
                continue  # `left_out`: a capture skipped it on purpose; absence proves nothing
            if it["kind"] not in covered:
                continue  # no source explicitly captured this kind: absence proves nothing
            acts = adapter.remove_actions(it, project_path)
            if acts:
                removals.append({"id": key, "kind": it["kind"], "actions": acts})
        skipped = sorted({it["kind"] for it in local.values()
                          if it["kind"] in REMOVABLE and it["kind"] not in covered})
        if skipped:
            notes.append("not removing %s: not every source captured them" % ", ".join(skipped))

    destructive = bool(removals) or any(e.get("replaces") and e["bucket"] != compat.NOT_VIABLE
                                        for e in entries)
    extra_local = sorted(k for k in local if k not in merged)
    return {"target": target, "mode": mode, "sources": ["%s/%s" % s for s in sources],
            "project": project, "project_path": project_path, "created": now(),
            "items": entries, "present": present, "removals": removals, "destructive": destructive,
            "notes": notes, "extra_local": extra_local, "overridden": overridden}


def _marketplace_identity(it, known, bucket, reason):
    """Never let a verdict for one marketplace install from another that shares its name."""
    src = it.get("source") or {}
    mkt = it["key"].split("@", 1)[1]
    if mkt not in known:
        return bucket, reason
    incoming, local_id = source_id(src), known[mkt]
    if local_id and local_id.startswith("bundled:") and (not incoming or incoming.startswith("local:")):
        return bucket, reason  # the harness's own built-in marketplace; it is always registered here
    if src.get("type") == "local":
        # one marketplace legitimately lives in different folders on different machines, so a different
        # folder is never blocked, but it is only trusted when it is the same place
        if incoming != local_id and bucket == compat.VIABLE:
            return compat.UNCERTAIN, ("marketplace %r is registered here from a different place than the "
                                      "one this plugin came from" % mkt)
        return bucket, reason
    if incoming and local_id and incoming != local_id:
        return compat.NOT_VIABLE, ("marketplace %r is already registered here from %s, not %s; "
                                   "remove or rename it first" % (mkt, local_id, incoming))
    if not (incoming and local_id) and bucket == compat.VIABLE:  # at least one side can't be identified
        return compat.UNCERTAIN, ("can't confirm marketplace %r here is the same source as the one "
                                  "this plugin came from" % mkt)
    return bucket, reason


def _entry(it, bucket, reason, evidence=None):
    src = it.get("source") or {}
    return {"id": item_id(it), "kind": it["kind"], "key": it["key"], "bucket": bucket,
            "reason": reason, "evidence": evidence, "origin": it.get("origin"), "actions": [],
            "source_id": source_id(src), "ref": src.get("ref"), "cache_key": it_cache_key(it),
            "version": it.get("version")}


def write_run(plan):
    run_dir = hsetup_home() / "runs" / time.strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    dump_json(run_dir / "plan.json", plan)
    (run_dir / "plan.txt").write_text(render(plan), encoding="utf-8")
    return run_dir


def describe(act):
    if "run" in act:
        cmd = " ".join(json.dumps(a) if (" " in a or "{" in a) else a for a in act["run"])
        return ("(cd %s) " % act["cwd"] if act.get("cwd") else "") + cmd
    if "copy_dir" in act:
        return "copy %s -> %s" % (act["copy_dir"], act["dst"])
    if "write" in act:
        return "write %s (%d chars)" % (act["write"], len(act["text"]))
    if "json_set" in act:
        return "set %s in %s" % (act["key"], act["json_set"])
    if "json_del" in act:
        return "remove %s from %s" % (act["key"], act["json_del"])
    if "rmtree" in act:
        return "delete %s" % act["rmtree"]
    return json.dumps(act)


def summary(plan):
    by = {}
    for e in plan["items"]:
        by.setdefault(e["bucket"], []).append(e)
    return by


def render(plan):
    by = summary(plan)
    out = ["harness-setup plan -> %s (%s mode)" % (plan["target"], plan["mode"]),
           "sources: %s%s" % (", ".join(plan["sources"]),
                              "  project: %s" % plan["project"] if plan["project"] else ""), ""]
    if plan["removals"]:
        out.append("REMOVE (replace mode; current setup is backed up first):")
        out += ["  - %s" % r["id"] for r in plan["removals"]] + [""]
    titles = [("viable", "VIABLE - installed with one approval"),
              ("uncertain", "UNCERTAIN - pick which to include"),
              ("not_viable", "NOT VIABLE - reported only"),
              ("kept_local", "KEPT LOCAL - differs, add-on mode keeps yours")]
    for bucket, title in titles:
        rows = by.get(bucket, [])
        if rows:
            out.append("%s (%d):" % (title, len(rows)))
            out += ["  - %-45s %s" % (e["id"], e["reason"]) for e in rows]
            out.append("")
    out += ["NOTE: " + n for n in plan.get("notes", [])]
    out.append("already present: %d   only on this machine: %d" % (len(plan["present"]),
                                                                    len(plan["extra_local"])))
    return "\n".join(out) + "\n"


# ---------- execution ----------

def action_paths(act):
    """Local files/dirs an action creates, overwrites or deletes (`run` actions return none)."""
    for k in ("rmtree", "write", "json_set", "json_del"):
        if k in act:
            return [act[k]]
    return [act["dst"]] if "copy_dir" in act else []


def _snapshot(rec, paths):
    """Copy every existing target into `rec` BEFORE it is changed, and verify the copies.
    Returns {path: {"existed", "is_dir", "backup"}}; raises RuntimeError if a copy fails."""
    rec = Path(rec)
    manifest = {}
    for i, p in enumerate(sorted(set(paths))):
        src = Path(p)
        entry = {"existed": src.exists() or src.is_symlink(), "is_dir": src.is_dir() and not src.is_symlink()}
        if entry["existed"]:
            dst = rec / str(i) / (src.name or "root")
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copytree(src, dst, symlinks=True) if entry["is_dir"] else shutil.copy2(src, dst, follow_symlinks=False)
            except OSError as exc:
                raise RuntimeError("could not make a recovery copy of %s (%s)" % (p, exc))
            if not (dst.exists() or dst.is_symlink()):
                raise RuntimeError("recovery copy of %s is missing" % p)
            entry["backup"] = str(dst)
        manifest[p] = entry
    dump_json(rec / "manifest.json", manifest)
    return manifest


def _restore(manifest, path):
    entry = manifest.get(path)
    if entry is None:
        return False
    cur = Path(path)
    if cur.is_dir() and not cur.is_symlink():
        shutil.rmtree(cur, ignore_errors=True)
    elif cur.exists() or cur.is_symlink():
        cur.unlink()
    if entry["existed"]:
        cur.parent.mkdir(parents=True, exist_ok=True)
        if entry["is_dir"]:
            shutil.copytree(entry["backup"], cur, symlinks=True)
        else:
            shutil.copy2(entry["backup"], cur, follow_symlinks=False)
    return True


def _read_json_strict(path):
    """{} if the file doesn't exist; RAISES if it exists but isn't valid JSON (e.g. caught mid-write
    by the running session). Never treat unreadable as empty: writing back would wipe it."""
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _write_json_atomic(path, data):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".hsetup-tmp")
    if tmp.exists() or tmp.is_symlink():
        tmp.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # private until proven otherwise
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, indent=2) + "\n")
    if p.exists():
        os.chmod(tmp, stat.S_IMODE(p.stat().st_mode))  # keep the file's own permissions
    os.replace(tmp, p)


def _nested(data, keys):
    for k in keys[:-1]:
        data = data.get(k) if isinstance(data, dict) else None
        if data is None:
            return None, False
    return (data, True) if isinstance(data, dict) else (None, False)


def _restore_keys(backup, path, keys_list):
    """Put back only the named (nested) keys of a JSON file, leaving everything else as it is now."""
    before, now_ = (_read_json_strict(backup) if backup else {}), _read_json_strict(path)
    for keys in keys_list:
        src, found = _nested(before, keys)
        had = found and keys[-1] in src
        dst, ok = _nested(now_, keys)
        if had:
            if not ok:  # rebuild the parents
                dst = now_
                for k in keys[:-1]:
                    dst = dst.setdefault(k, {})
            dst[keys[-1]] = src[keys[-1]]
        elif ok:
            dst.pop(keys[-1], None)
    _write_json_atomic(path, now_)


def _do(act):
    if "run" in act:
        r = subprocess.run(act["run"], cwd=act.get("cwd"), capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[-500:] or "exit %d" % r.returncode)
    elif "copy_dir" in act:
        shutil.copytree(act["copy_dir"], act["dst"], dirs_exist_ok=True, symlinks=True)
    elif "write" in act:
        Path(act["write"]).parent.mkdir(parents=True, exist_ok=True)
        Path(act["write"]).write_text(act["text"], encoding="utf-8")
    elif "json_set" in act or "json_del" in act:
        path = Path(act.get("json_set") or act["json_del"])
        data = _read_json_strict(path)
        if "json_set" in act:
            data[act["key"]] = act["value"]
        else:
            data.pop(act["key"], None)
        _write_json_atomic(path, data)
    elif "rmtree" in act:
        shutil.rmtree(act["rmtree"], ignore_errors=True)


def execute(run_dir, uncertain=(), backup=None, root=None, recovery_paths=()):
    """Run removals, then viable items, then the chosen uncertain ones. One call = one approval.

    Anything that deletes or overwrites (removals AND replaced items) first needs `backup()`
    to succeed and a verified local recovery copy of the exact files it will touch
    (plus `recovery_paths`, the config files that plugin/MCP commands edit). A destructive step
    that fails part-way is rolled back from that copy; failures never stop the rest."""
    run_dir = Path(run_dir)
    plan = load_json(run_dir / "plan.json")
    if load_json(run_dir / "results.json"):
        raise SystemExit("this plan was already applied; build a new one")
    chosen = set(uncertain)
    if "all" in chosen:
        chosen = {e["id"] for e in plan["items"] if e["bucket"] == "uncertain"}
    steps = [(r["id"], r["actions"], "removed", None) for r in plan["removals"]]
    steps += [(e["id"], e["actions"], "installed", e) for e in plan["items"]
              if e["bucket"] == "viable" or (e["bucket"] == "uncertain" and e["id"] in chosen)]
    destructive = [s for s in steps if s[2] == "removed" or (s[3] or {}).get("replaces")]
    results = {"started": now(), "removed": [], "installed": [], "failed": [], "backup": None,
               "recovery": None}
    # recovery_paths entries: a path (restored whole on rollback), or {"path", "keys"?, "rollback"?}:
    # `keys` = restore only those (nested) JSON keys, `rollback: False` = copy for recovery only
    entries = [r if isinstance(r, dict) else {"path": r} for r in recovery_paths]
    partial = {r["path"]: r["keys"] for r in entries if r.get("keys")}
    no_rollback = {r["path"] for r in entries if r.get("rollback") is False}
    recovery_paths = [r["path"] for r in entries]
    if destructive:
        if backup is None:
            raise SystemExit("this plan deletes or overwrites local setup; a backup step is required first")
        staged = run_dir / "staged"  # the backup below rewrites the very capture folders the sources live in
        try:
            for n, (_, acts, _, _) in enumerate(steps):
                for j, act in enumerate(acts):
                    if "copy_dir" in act and Path(act["copy_dir"]).is_dir():
                        dst = staged / ("%d-%d" % (n, j))
                        shutil.copytree(act["copy_dir"], dst, symlinks=True)
                        act["copy_dir"] = str(dst)
        except OSError as exc:
            raise SystemExit("could not stage the files to restore (%s); nothing was changed" % exc)
        results["backup"] = backup()
        paths = [p for _, acts, _, _ in destructive for a in acts for p in action_paths(a)]
        try:  # the user's safety net: the state before this run touched anything
            _snapshot(run_dir / "recovery", paths + list(recovery_paths))
        except RuntimeError as exc:
            raise SystemExit("%s; nothing was changed" % exc)
        results["recovery"] = str(run_dir / "recovery")
    destructive_ids = {s[0] for s in destructive}
    for n, (key, acts, ok_list, entry) in enumerate(steps):
        step_manifest = None
        try:
            for act in acts:  # validate before deleting anything
                if "copy_dir" in act:
                    if not Path(act["copy_dir"]).is_dir():
                        raise RuntimeError("source files are missing: %s" % act["copy_dir"])
                    bad = unsafe_links(act["copy_dir"])  # a capture from elsewhere may not have been checked
                    if bad:
                        raise RuntimeError("refusing to restore symlinks that leave the folder: %s" % "; ".join(bad[:3]))
            if key in destructive_ids:
                # snapshot right before THIS step, so a rollback never undoes an earlier step
                paths = [p for a in acts for p in action_paths(a)]
                if any("run" in a for a in acts):  # plugin/MCP commands edit these config files
                    paths += [r for r in recovery_paths if r not in no_rollback]
                step_manifest = _snapshot(run_dir / "steps" / str(n), paths)
            for act in acts:
                _do(act)
            results[ok_list].append(key)
            if entry and entry["bucket"] == "uncertain" and root and entry["kind"] == "plugin":
                compat_record(root, plan["target"], entry.get("cache_key") or key, "viable",
                              "installed fine (observed)", {"url": None, "quote": "observed on %s" % now()},
                              entry.get("version"))
        except Exception as exc:  # keep going; report every failure at the end
            failure = {"id": key, "error": str(exc)}
            if step_manifest:
                restored, errors = [], []
                edited, whole = {}, set()
                for a in acts:
                    for k in ("json_set", "json_del"):
                        if k in a:
                            edited.setdefault(a[k], []).append([a["key"]])
                    if "json_set" not in a and "json_del" not in a:
                        whole.update(action_paths(a))
                has_run = any("run" in a for a in acts)
                for path in step_manifest:  # a failing rollback must not abort the rest of the run
                    keys = list(edited.get(path, [])) + (partial.get(path, []) if has_run else [])
                    try:
                        if keys and path not in whole:  # a busy file is never replaced, only the keys we touched
                            _restore_keys(step_manifest[path].get("backup"), path, keys)
                        else:
                            _restore(step_manifest, path)
                        restored.append(path)
                    except Exception as exc2:
                        errors.append("%s: %s" % (path, exc2))
                failure["rolled_back"] = restored
                if errors:
                    failure["rollback_errors"] = errors
                if any("run" in a for a in acts):
                    failure["note"] = ("config files were restored, but files a plugin uninstall already "
                                       "deleted are not; reinstall it, or see %s" % (run_dir / "recovery"))
            results["failed"].append(failure)
    results["finished"] = now()
    dump_json(run_dir / "results.json", results)
    return results
