"""hsetup — command line used by the skills in every harness. Run `hsetup -h`."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

from . import adapters, plan as planmod
from . import datarepo as dr
from . import core
from .core import (cache_key, fingerprint, git_remote, item_id, legacy_project_key, load_json, now,
                   project_key)


def emit(obj):
    print(json.dumps(obj, indent=2) if not isinstance(obj, str) else obj)


def require_repo():
    state = dr.load_state()
    if not state.get("repo") or not (dr.data_dir() / dr.MARKER).exists():
        raise SystemExit("not connected to a data repo yet; run the setup skill (hsetup connect)")
    return state


def scoped_kinds(state, harness, override=None):
    scope = override.split(",") if override else state.get("scope", {}).get(harness, dr.DEFAULT_SCOPE)
    return scope, dr.kinds_for(scope)


# ---------- commands ----------

def cmd_doctor(a):
    emit({"gh": dr.gh_ready(), "github_user": dr.gh_user() or None,
          "harnesses": {n: m.detect() for n, m in adapters.ADAPTERS.items()},
          "state": dr.load_state() or None, "suggested_name": dr.suggest_name(),
          "data_repo": str(dr.data_dir())})


def cmd_repo_check(a):
    emit(dr.repo_check(a.repo))


def cmd_connect(a):
    dr.ensure_machine(a.nickname)
    status = dr.connect(a.repo, create=a.create, wipe=a.wipe)
    emit({"connected": a.repo, "was": status, "machine": dr.load_state()["machine_id"]})


def cmd_projects(a):
    emit(adapters.get(a.harness).project_candidates())


def _capture(adapter, kinds, project_paths, existing=()):
    global_items = [it for it in adapter.capture_global() if it["kind"] in kinds]
    selected = {}
    for cand in adapter.project_candidates():
        if project_paths == "all" or cand["path"] in project_paths:
            selected.setdefault(cand["key"], []).append(cand)
    projects = {}
    for key, cands in selected.items():
        if len(cands) > 1:  # several checkouts of one repo (empty or not): never guess which one counts
            paths = ", ".join(c["path"] for c in cands)
            for c in cands:
                core.skip("project", c["path"], "several checkouts of the same repository (%s); "
                          "pick one with --projects <path>" % paths)
            continue
        cand = cands[0]
        items = [it for it in adapter.capture_project(cand["path"]) if it["kind"] in kinds]
        # an empty result still replaces an earlier capture (or a checkout the user picked by name),
        # so a removed setting can't linger in the repo as a stale capture
        if items or project_paths != "all" or key in existing:
            projects[key] = {"name": cand["name"], "remote": cand["remote"], "items": items}
    return global_items, projects


def drift_hash(items):
    blob = json.dumps(sorted((item_id(i), fingerprint(i)) for i in items if i["kind"] != "memory"))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def do_backup(harness, scope_override=None, projects=None, message=None):
    state = require_repo()
    dr.verify_destination()  # private + really the push target, before anything is written
    adapter = adapters.get(harness)
    scope, kinds = scoped_kinds(state, harness, scope_override)
    if scope_override:
        state.setdefault("scope", {})[harness] = scope
    if projects is not None:
        state.setdefault("projects", {})[harness] = projects
    chosen = state.get("projects", {}).get(harness, [])
    project_paths = "all" if chosen == "all" else set(chosen)
    dr.pull()
    core.SKIPPED.clear()
    core.UNREADABLE.clear()
    existing = dr.captured_project_keys(dr.data_dir(), state["machine_id"], harness)
    global_items, proj = _capture(adapter, kinds, project_paths, existing)
    if core.UNREADABLE:  # an unparsable config would be recorded as "nothing there" and later deleted elsewhere
        raise SystemExit("can't read %s (invalid syntax?); nothing was backed up. Fix or restore it first."
                         % ", ".join(sorted(set(core.UNREADABLE))))
    dr.write_capture(dr.data_dir(), state, harness, global_items, proj, kinds=kinds,
                     skipped=core.SKIPPED)
    pushed = dr.commit_push(message or "backup: %s/%s" % (state["machine_id"], harness))
    state.setdefault("harnesses", {})[harness] = {"last_backup": now(), "hash": drift_hash(global_items)}
    dr.save_state(state)
    return {"machine": state["machine_id"], "harness": harness, "scope": scope,
            "items": len(global_items), "projects": sorted(proj), "pushed": pushed,
            "skipped": list(core.SKIPPED)}


def cmd_backup(a):
    projects = None
    if a.projects:
        projects = "all" if a.projects == "all" else ([] if a.projects == "none"
                                                      else [str(Path(p).resolve()) for p in a.projects.split(",")])
    emit(do_backup(a.harness, a.scope, projects, a.message))


def cmd_project_captures(a):
    require_repo()
    dr.pull()
    idx = dr.project_index(dr.data_dir())
    emit({k: v for k, v in sorted(idx.items()) if not a.name or v.get("name") == a.name})


def cmd_sources(a):
    require_repo()
    dr.pull()
    emit(dr.list_sources(dr.data_dir()))


def _build(a):
    state = require_repo()
    dr.pull()
    _, kinds = scoped_kinds(state, a.harness, a.scope)
    sources = dr.resolve_sources(dr.data_dir(), a.source)
    project, project_path = None, None
    if a.project:
        project_path = str(Path(a.project).resolve())
        project = resolve_project_key(project_path, a.project_key, sources)
    return planmod.build(dr.data_dir(), a.harness, sources, kinds, a.mode, project, project_path)


def resolve_project_key(project_path, explicit, sources):
    """Which stored project does this local folder correspond to? Never guess."""
    root = dr.data_dir()
    index = dr.project_index(root)
    name = Path(project_path).name
    if explicit:
        if explicit not in index:
            raise SystemExit("no stored project %r; run `hsetup project-captures`" % explicit)
        return explicit
    remote = git_remote(project_path)
    if not remote:
        hints = [k for k, v in index.items() if v.get("name") == name]
        raise SystemExit("%s has no git remote, so it can't be matched across machines automatically.\n"
                         "Pick the stored project it corresponds to and pass --project-key <key>.\n"
                         "Candidates named %r: %s\n(`hsetup project-captures` lists everything.)"
                         % (project_path, name, ", ".join(hints) or "none"))
    key = project_key(remote, name)
    if any(c in sources for c in dr.project_captures(root, key)) or not index:
        return key
    legacy = legacy_project_key(remote, name)
    if legacy in index:
        raise SystemExit("found only an older-format capture %s for this repository. Old keys could match "
                         "an unrelated project, so confirm it is the same one and re-run with "
                         "--project-key %s" % (legacy, legacy))
    return key  # nothing stored for it; the plan reports "no capture" (replace refuses, add-on adds nothing)


def cmd_plan(a):
    plan = _build(a)
    run_dir = planmod.write_run(plan)
    dr.commit_push("compat: verdicts for %s" % a.harness, push=False)  # pushed with the next backup
    by = planmod.summary(plan)
    emit({"run_dir": str(run_dir), "counts": {k: len(v) for k, v in by.items()},
          "removals": len(plan["removals"]),
          "uncertain": [{"id": e["id"], "reason": e["reason"], "origin": e["origin"],
                         "source_id": e["source_id"] or "?", "ref": e["ref"], "version": e["version"]}
                        for e in by.get("uncertain", [])]})
    print(planmod.render(plan), file=sys.stderr)


def cmd_show(a):
    plan = load_json(Path(a.run_dir) / "plan.json")
    print(planmod.render(plan))
    if a.actions:
        for e in plan["removals"] + [e for e in plan["items"] if e.get("actions")]:
            print("%s [%s]" % (e["id"], e.get("bucket", "remove")))
            for act in e["actions"]:
                print("    " + planmod.describe(act))


def cmd_status(a):
    plan = _build(a)
    dr.commit_push("compat: verdicts for %s" % a.harness, push=False)
    by = planmod.summary(plan)
    emit({"missing_here": [e["id"] for e in by.get("viable", []) + by.get("uncertain", [])],
          "not_viable_here": [{"id": e["id"], "reason": e["reason"]} for e in by.get("not_viable", [])],
          "differs": [e["id"] for e in by.get("kept_local", [])],
          "only_here": plan["extra_local"], "present": len(plan["present"])})


def cmd_verdict(a):
    require_repo()
    if a.item.startswith("plugin:") and not a.source_id:
        raise SystemExit("plugin verdicts must name the marketplace source: pass --source-id "
                         "(and --ref, --version) exactly as printed by `hsetup plan` ('?' = unidentified)")
    key = cache_key(a.item, a.source_id, a.ref) if a.source_id else a.item
    dr.compat_record(dr.data_dir(), a.harness, key, a.verdict, a.reason,
                     {"url": a.url, "quote": a.quote}, a.version)
    dr.commit_push("compat: %s on %s" % (a.item, a.harness), push=False)
    emit({"recorded": a.item, "verdict": a.verdict})


def cmd_apply(a):
    plan = load_json(Path(a.run_dir) / "plan.json")
    uncertain = [] if a.uncertain in (None, "none") else a.uncertain.split(",")
    backup = lambda: do_backup(plan["target"], message="backup before replace on %s" % now())
    recovery = adapters.get(plan["target"]).recovery_paths(plan.get("project_path"))
    results = planmod.execute(a.run_dir, uncertain, backup=backup, root=dr.data_dir(),
                              recovery_paths=recovery)
    after = None
    if not a.no_backup:
        try:
            after = do_backup(plan["target"], message="backup after restore")
        except SystemExit as exc:  # the restore already happened: never lose its results
            after = {"error": str(exc)}
    emit(dict(results, backup_after=after))
    if isinstance(after, dict) and "error" in after:
        print("restore applied, but the backup afterwards failed; run the backup skill later "
              "(details are in results.json)", file=sys.stderr)
        raise SystemExit(3)


def cmd_drift(a):
    state = dr.load_state()
    h = state.get("harnesses", {}).get(a.harness)
    if not state.get("repo") or not h:
        return
    try:
        _, kinds = scoped_kinds(state, a.harness)
        current = drift_hash([i for i in adapters.get(a.harness).capture_global() if i["kind"] in kinds])
    except Exception:  # a session-start hook must never get in the way
        return
    if current != h.get("hash"):
        print("harness-setup: your %s setup changed since the last backup (%s). "
              "Run the harness-setup backup skill to save it." % (a.harness, h.get("last_backup")))


def main(argv=None):
    p = argparse.ArgumentParser(prog="hsetup", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    H = dict(required=True, choices=sorted(adapters.ADAPTERS), help="harness you are running in")

    sub.add_parser("doctor", help="environment check (gh, harnesses, state)").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("repo-check", help="missing | empty | ours | foreign"); s.add_argument("repo")
    s.set_defaults(fn=cmd_repo_check)
    s = sub.add_parser("connect", help="create/adopt the private data repo and clone it")
    s.add_argument("repo"); s.add_argument("--nickname"); s.add_argument("--create", action="store_true")
    s.add_argument("--wipe", action="store_true", help="DESTRUCTIVE: clear an unrelated repo first")
    s.set_defaults(fn=cmd_connect)
    s = sub.add_parser("projects", help="projects this harness knows about"); s.add_argument("--harness", **H)
    s.set_defaults(fn=cmd_projects)
    s = sub.add_parser("backup", help="capture this harness on this machine and push")
    s.add_argument("--harness", **H)
    s.add_argument("--scope", help="comma list of: " + ",".join(dr.CATEGORIES))
    s.add_argument("--projects", help="all | none | comma list of project paths")
    s.add_argument("--message"); s.set_defaults(fn=cmd_backup)
    sub.add_parser("sources", help="list every capture in the data repo").set_defaults(fn=cmd_sources)
    s = sub.add_parser("project-captures", help="stored projects and which captures hold them")
    s.add_argument("--name", help="only projects with this folder name"); s.set_defaults(fn=cmd_project_captures)
    for name, fn, hlp in (("plan", cmd_plan, "build a restore plan (writes a run dir)"),
                          ("status", cmd_status, "what's missing / extra / not viable here")):
        s = sub.add_parser(name, help=hlp); s.add_argument("--harness", **H)
        s.add_argument("--from", dest="source", default="all",
                       help="all | machine | machine/harness, comma separated")
        s.add_argument("--mode", choices=("add", "replace"), default="add")
        s.add_argument("--project", help="local project path to restore project-level setup into")
        s.add_argument("--project-key", help="stored project to use (required for folders with no git "
                                             "remote, or to confirm an old-format capture)")
        s.add_argument("--scope"); s.set_defaults(fn=fn)
    s = sub.add_parser("show", help="print a plan"); s.add_argument("run_dir")
    s.add_argument("--actions", action="store_true"); s.set_defaults(fn=cmd_show)
    s = sub.add_parser("verdict", help="record a documentation-backed compatibility verdict")
    s.add_argument("--harness", **H); s.add_argument("--item", required=True)
    s.add_argument("--verdict", required=True, choices=("viable", "uncertain", "not_viable"))
    s.add_argument("--reason", required=True); s.add_argument("--url"); s.add_argument("--quote")
    s.add_argument("--version", help="the plan's version for this plugin, if any")
    s.add_argument("--source-id", help="the plan's source_id for this plugin's marketplace")
    s.add_argument("--ref", help="the plan's ref for this plugin's marketplace, if any")
    s.set_defaults(fn=cmd_verdict)
    s = sub.add_parser("apply", help="run a plan in one batch (the single approval)")
    s.add_argument("run_dir"); s.add_argument("--uncertain", help="all | none | comma list of item ids")
    s.add_argument("--no-backup", action="store_true", help="skip the backup after restoring")
    s.set_defaults(fn=cmd_apply)
    s = sub.add_parser("drift", help="one-line nudge if setup changed since last backup")
    s.add_argument("--harness", **H); s.set_defaults(fn=cmd_drift)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
