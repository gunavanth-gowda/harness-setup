"""Merge captures -> triage against this harness -> one plan -> one approved batch run."""
import json
import shutil
import subprocess
import time
from pathlib import Path

from . import adapters, compat
from .core import fingerprint, hsetup_home, item_id, load_json, dump_json, now
from .datarepo import compat_load, compat_record, load_capture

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


def build(root, target, sources, kinds, mode="add", project=None, project_path=None,
          fetch=compat.gh_fetch):
    """sources: [(machine, harness)]. project: project key (with project_path the local repo)."""
    adapter = adapters.get(target)
    merged, overridden = merge([load_capture(root, m, h, project) for m, h in sources])
    merged = {k: v for k, v in merged.items() if v["kind"] in kinds}
    local_items = adapter.capture_project(project_path) if project else adapter.capture_global()
    local = {item_id(it): it for it in local_items if it["kind"] in kinds}
    known = adapter.known_marketplaces()
    cache = compat_load(root, target)

    entries, present = [], []
    for key, it in sorted(merged.items()):
        it = translate(it, target)
        have = local.get(key)
        if have and fingerprint(have) == fingerprint(it):
            present.append(key)
            continue
        if have and mode == "add":
            entries.append(_entry(it, "kept_local", "differs from incoming; add-on mode keeps yours"))
            continue
        bucket, reason, evidence = compat.triage(it, target, project=bool(project), cache=cache, fetch=fetch)
        if it["kind"] == "plugin" and "(cached)" not in reason and evidence:
            compat_record(root, target, it, bucket, reason, evidence, it.get("version"))
        e = _entry(it, bucket, reason, evidence)
        if bucket != compat.NOT_VIABLE:
            acts = adapter.install_actions(it, it.get("_files"), project_path, known)
            if have:  # replace mode, conflicting config: remove first
                acts = (adapter.remove_actions(have, project_path) or []) + (acts or [])
            e["actions"] = acts or []
            if not acts:
                e.update(bucket=compat.NOT_VIABLE, reason="no install method for this kind")
        entries.append(e)

    removals = []
    same_harness_source = any(h == target for _, h in sources)
    if mode == "replace":
        for key, it in sorted(local.items()):
            if it["kind"] in HARNESS_SPECIFIC and not same_harness_source:
                continue  # a Codex capture can never stand in for Claude settings, and vice versa
            if key not in merged and it["kind"] in REMOVABLE:
                acts = adapter.remove_actions(it, project_path)
                if acts:
                    removals.append({"id": key, "kind": it["kind"], "actions": acts})

    extra_local = sorted(k for k in local if k not in merged)
    return {"target": target, "mode": mode, "sources": ["%s/%s" % s for s in sources],
            "project": project, "project_path": project_path, "created": now(),
            "items": entries, "present": present, "removals": removals,
            "extra_local": extra_local, "overridden": overridden}


def _entry(it, bucket, reason, evidence=None):
    return {"id": item_id(it), "kind": it["kind"], "key": it["key"], "bucket": bucket,
            "reason": reason, "evidence": evidence, "origin": it.get("origin"), "actions": []}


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
    out.append("already present: %d   only on this machine: %d" % (len(plan["present"]),
                                                                    len(plan["extra_local"])))
    return "\n".join(out) + "\n"


# ---------- execution ----------

def _do(act):
    if "run" in act:
        r = subprocess.run(act["run"], cwd=act.get("cwd"), capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[-500:] or "exit %d" % r.returncode)
    elif "copy_dir" in act:
        shutil.copytree(act["copy_dir"], act["dst"], dirs_exist_ok=True)
    elif "write" in act:
        Path(act["write"]).parent.mkdir(parents=True, exist_ok=True)
        Path(act["write"]).write_text(act["text"], encoding="utf-8")
    elif "json_set" in act or "json_del" in act:
        path = Path(act.get("json_set") or act["json_del"])
        data = load_json(path)
        if "json_set" in act:
            data[act["key"]] = act["value"]
        else:
            data.pop(act["key"], None)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    elif "rmtree" in act:
        shutil.rmtree(act["rmtree"], ignore_errors=True)


def execute(run_dir, uncertain=(), backup=None, root=None):
    """Run removals (after `backup()`), viable items, then the chosen uncertain ones.
    One call = the user's single approval. Failures are recorded, not fatal."""
    run_dir = Path(run_dir)
    plan = load_json(run_dir / "plan.json")
    if load_json(run_dir / "results.json"):
        raise SystemExit("this plan was already applied; build a new one")
    chosen = set(uncertain)
    if "all" in chosen:
        chosen = {e["id"] for e in plan["items"] if e["bucket"] == "uncertain"}
    results = {"started": now(), "removed": [], "installed": [], "failed": [], "backup": None}
    if plan["removals"]:
        if backup is None:
            raise SystemExit("replace mode needs a backup step before removing anything")
        results["backup"] = backup()
    steps = [(r["id"], r["actions"], "removed", None) for r in plan["removals"]]
    steps += [(e["id"], e["actions"], "installed", e) for e in plan["items"]
              if e["bucket"] == "viable" or (e["bucket"] == "uncertain" and e["id"] in chosen)]
    for key, acts, ok_list, entry in steps:
        try:
            for act in acts:
                _do(act)
            results[ok_list].append(key)
            if entry and entry["bucket"] == "uncertain" and root and entry["kind"] == "plugin":
                compat_record(root, plan["target"], key, "viable", "installed fine (observed)",
                              {"url": None, "quote": "observed on %s" % now()})
        except Exception as exc:  # keep going; report every failure at the end
            results["failed"].append({"id": key, "error": str(exc)})
    results["finished"] = now()
    dump_json(run_dir / "results.json", results)
    return results
