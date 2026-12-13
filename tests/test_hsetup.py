"""Stdlib-only tests. Every test runs against temp fixture homes, never the real config."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hsetup import adapters, compat, datarepo as dr, plan as planmod  # noqa: E402
from hsetup.core import dump_json, item, item_id, normalize_remote, project_key  # noqa: E402


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = {
            "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"),
            "HSETUP_CLAUDE_JSON": str(self.tmp / "claude.json"),
            "CODEX_HOME": str(self.tmp / "codex"),
            "HSETUP_HOME": str(self.tmp / "hsetup"),
        }
        self._old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.claude = self.tmp / "claude"
        self.codex = self.tmp / "codex"
        self.root = self.tmp / "data"

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def write(self, path, text):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if isinstance(text, str) else json.dumps(text))
        return path

    def claude_fixture(self):
        self.write(self.claude / "settings.json", {
            "model": "opus", "env": {"API_KEY": "sk-secret"},
            "enabledPlugins": {"ponytail@ponytail": True, "off@x": False,
                               "harness-setup@harness-setup": True},
            "hooks": {"SessionStart": []}})
        self.write(self.claude / "plugins" / "known_marketplaces.json",
                   {"ponytail": {"source": {"source": "github", "repo": "D/ponytail"}}})
        self.write(self.claude / "skills" / "hello" / "SKILL.md",
                   "---\nname: hello\ndescription: hi\n---\nUse AskUserQuestion.\n")
        self.write(self.claude / "skills" / "plain" / "SKILL.md", "---\nname: plain\n---\nbody\n")
        self.write(self.claude / "CLAUDE.md", "# rules\n@RTK.md\nbe nice\n")
        proj = self.tmp / "proj"
        self.write(proj / "CLAUDE.local.md", "local only\n")
        self.write(self.tmp / "claude.json", {
            "mcpServers": {"srv": {"type": "stdio", "command": "srv", "env": {"TOKEN": "abc"}},
                           "plain": {"command": "p", "args": ["-x"]}},
            "projects": {str(proj): {"mcpServers": {"pm": {"command": "pm"}}}}})
        return proj

    def codex_fixture(self):
        self.write(self.codex / "config.toml", "\n".join([
            'model = "gpt"', 'notify = ["/x"]',
            "[marketplaces.ecc]", 'source_type = "git"', 'source = "https://github.com/a/ECC.git"',
            '[plugins."ecc@ecc"]', "enabled = true",
            "[mcp_servers.web]", 'url = "https://x/mcp"', 'bearer_token_env_var = "TOK"', ""]))
        self.write(self.codex / "skills" / "cx" / "SKILL.md", "---\nname: cx\n---\nuse update_plan\n")
        self.write(self.codex / "skills" / ".system" / "SKILL.md", "internal\n")
        self.write(self.codex / "AGENTS.md", "codex rules\n")


class TestCore(unittest.TestCase):
    def test_remotes(self):
        for url in ("git@github.com:O/R.git", "https://github.com/o/r", "https://user@github.com/o/r.git/"):
            self.assertEqual(normalize_remote(url), "github.com/o/r")
        self.assertEqual(project_key(None, "x"), "local__x")
        self.assertEqual(project_key("git@github.com:o/r.git", "x"), "github.com__o__r")


class TestRedaction(Sandbox):
    def test_secrets_in_args_and_url_never_stored(self):
        self.write(self.tmp / "claude.json", {"mcpServers": {"x": {
            "command": "srv", "args": ["--api-key", "abc123", "--port", "80", "TOKEN=zzz", "sk-live-999"]},
            "h": {"type": "http", "url": "https://u:pw@host/mcp?token=t0k&mode=fast"}}})
        self.write(self.codex / "config.toml", '[mcp_servers.c]\ncommand = "c"\nargs = ["--auth=q1", "ghp_abcdef"]\n')
        blob = json.dumps(adapters.claude.capture_global() + adapters.codex.capture_global())
        for secret in ("abc123", "zzz", "sk-live-999", "t0k", "pw@", "q1", "ghp_abcdef"):
            self.assertNotIn(secret, blob)
        for kept in ("--port", "80", "mode=fast", "host/mcp"):
            self.assertIn(kept, blob)


class TestGit(Sandbox):
    def test_commit_works_without_git_identity(self):
        import subprocess
        for k, v in {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}.items():
            self._old.setdefault(k, os.environ.get(k))
            os.environ[k] = v
        remote = self.tmp / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        subprocess.run(["git", "clone", "-q", str(remote), str(dr.data_dir())], check=True, capture_output=True)
        self.write(dr.data_dir() / "x.txt", "x")
        orig, dr.gh_user = dr.gh_user, lambda: "someone"
        try:
            self.assertTrue(dr.commit_push("test"))
        finally:
            dr.gh_user = orig
        log = subprocess.run(["git", "--git-dir", str(remote), "log", "--all", "--format=%ae"],
                             capture_output=True, text=True).stdout
        self.assertIn("someone@users.noreply.github.com", log)


class TestCapture(Sandbox):
    def test_claude_capture_redacts_and_excludes_self(self):
        self.claude_fixture()
        items = {item_id(i): i for i in adapters.claude.capture_global()}
        self.assertIn("plugin:ponytail@ponytail", items)
        self.assertNotIn("plugin:harness-setup@harness-setup", items)
        self.assertNotIn("plugin:off@x", items)
        self.assertEqual(items["plugin:ponytail@ponytail"]["source"]["repo"], "D/ponytail")
        self.assertEqual(items["mcp:srv"]["payload"]["env"], {"TOKEN": "<SET-ME:TOKEN>"})
        self.assertEqual(items["setting:settings.json#env"]["payload"]["value"], {"API_KEY": "<SET-ME:API_KEY>"})
        self.assertEqual(items["hook:settings.json#hooks"]["kind"], "hook")
        self.assertNotIn("sk-secret", json.dumps(list(items.values())))
        self.assertEqual({k for k in items if k.startswith("skill:")}, {"skill:hello", "skill:plain"})

    def test_claude_project_capture_is_local_only(self):
        proj = self.claude_fixture()
        got = {item_id(i) for i in adapters.claude.capture_project(proj)}
        self.assertEqual(got, {"mcp:pm", "instructions:CLAUDE.local.md"})

    def test_codex_capture(self):
        self.codex_fixture()
        items = {item_id(i): i for i in adapters.codex.capture_global()}
        self.assertEqual(items["plugin:ecc@ecc"]["source"]["url"], "https://github.com/a/ECC.git")
        self.assertEqual(items["mcp:web"]["payload"]["type"], "http")
        self.assertIn("setting:config.toml#model", items)
        self.assertNotIn("setting:config.toml#notify", items)
        self.assertNotIn("skill:.system", items)


class TestRepoAndMerge(Sandbox):
    def backup(self, adapter, machine, nick):
        dr.write_capture(self.root, {"machine_id": machine, "nickname": nick, "os": "x"},
                         adapter.NAME, adapter.capture_global())

    def test_roundtrip_and_resolve(self):
        self.claude_fixture(); self.codex_fixture()
        self.backup(adapters.claude, "home-1", "home")
        self.backup(adapters.codex, "work-2", "work")
        srcs = dr.list_sources(self.root)
        self.assertEqual({(s["machine"], s["harness"]) for s in srcs}, {("home-1", "claude"), ("work-2", "codex")})
        self.assertEqual(dr.resolve_sources(self.root, "home/claude"), [("home-1", "claude")])
        self.assertEqual(len(dr.resolve_sources(self.root, "all")), 2)
        loaded = {item_id(i): i for i in dr.load_capture(self.root, "home-1", "claude")}
        self.assertTrue(Path(loaded["skill:hello"]["_files"], "SKILL.md").is_file())
        self.assertEqual(loaded["skill:hello"]["origin"]["harness"], "claude")

    def test_merge_newest_wins(self):
        a = dict(item("mcp", "s", payload={"type": "stdio", "command": "old"}),
                 captured_at="2026-01-01", origin={"machine": "a"})
        b = dict(item("mcp", "s", payload={"type": "stdio", "command": "new"}),
                 captured_at="2026-02-01", origin={"machine": "b"})
        merged, over = planmod.merge([[b], [a]])
        self.assertEqual(merged["mcp:s"]["payload"]["command"], "new")
        self.assertEqual(over[0]["dropped"], {"machine": "a"})

    def test_instructions_translation_drops_imports(self):
        it = dict(item("instructions", "global", payload={"text": "a\n@RTK.md\nb"}), origin={"harness": "claude"})
        out = planmod.translate(it, "codex")["payload"]["text"]
        self.assertNotIn("@RTK.md", out)
        self.assertIn("dropped 1", out)


def fake_fetch(files):
    return lambda repo, path: files.get("%s:%s" % (repo, path))


class TestTriage(unittest.TestCase):
    def plugin(self, origin, repo="o/r"):
        return dict(item("plugin", "p@m", source={"type": "github", "repo": repo}), origin={"harness": origin})

    def test_codex_manifest_is_viable(self):
        fetch = fake_fetch({"o/r:.claude-plugin/marketplace.json": json.dumps({"plugins": [{"name": "p", "source": "./plugins/p"}]}),
                            "o/r:plugins/p/.codex-plugin/plugin.json": "{}"})
        self.assertEqual(compat.triage(self.plugin("claude"), "codex", fetch=fetch)[0], "viable")

    def test_claude_only_plugin_is_uncertain_for_codex(self):
        fetch = fake_fetch({"o/r:.claude-plugin/marketplace.json": json.dumps({"plugins": [{"name": "p", "source": "./"}]})})
        self.assertEqual(compat.triage(self.plugin("claude"), "codex", fetch=fetch)[0], "uncertain")

    def test_codex_only_plugin_not_viable_for_claude(self):
        fetch = fake_fetch({"o/r:.agents/plugins/marketplace.json": json.dumps({"plugins": [{"name": "p"}]})})
        self.assertEqual(compat.triage(self.plugin("codex"), "claude", fetch=fetch)[0], "not_viable")

    def test_cache_beats_network(self):
        cache = {"plugin:p@m": {"verdict": "viable", "reason": "docs say so", "version": None}}
        bucket, reason, _ = compat.triage(self.plugin("claude"), "codex", cache=cache,
                                          fetch=lambda *a: self.fail("network used"))
        self.assertEqual((bucket, reason), ("viable", "docs say so (cached)"))

    def test_harness_specific_kinds(self):
        hook = dict(item("hook", "h", payload={"key": "hooks"}), origin={"harness": "claude"})
        mem = dict(item("memory", "home", payload={}), origin={"harness": "claude"})
        self.assertEqual(compat.triage(hook, "codex")[0], "not_viable")
        self.assertEqual(compat.triage(mem, "codex")[0], "not_viable")
        self.assertEqual(compat.triage(dict(mem, origin={"harness": "claude"}), "claude")[0], "viable")

    def test_mcp_rules(self):
        secret = dict(item("mcp", "s", payload={"type": "stdio", "command": "x", "env": {"K": "<SET-ME:K>"}}),
                      origin={"harness": "claude"})
        sse = dict(item("mcp", "e", payload={"type": "sse", "url": "u"}), origin={"harness": "claude"})
        self.assertEqual(compat.triage(secret, "codex")[0], "uncertain")
        self.assertEqual(compat.triage(sse, "codex")[0], "not_viable")


class TestPlanAndApply(Sandbox):
    def setUp(self):
        super().setUp()
        self.claude_fixture()
        self.codex_fixture()
        dr.write_capture(self.root, {"machine_id": "work-1", "nickname": "work"}, "codex",
                         adapters.codex.capture_global())

    def test_add_mode_never_removes(self):
        p = planmod.build(self.root, "claude", [("work-1", "codex")], dr.kinds_for(dr.CATEGORIES),
                          mode="add", fetch=fake_fetch({}))
        self.assertEqual(p["removals"], [])
        buckets = {e["id"]: e["bucket"] for e in p["items"]}
        self.assertEqual(buckets["setting:config.toml#model"], "not_viable")
        self.assertEqual(buckets["skill:cx"], "uncertain")          # mentions update_plan
        self.assertEqual(buckets["instructions:global"], "kept_local")  # CLAUDE.md exists & differs
        self.assertIn("skill:hello", p["extra_local"])

    def test_replace_backs_up_before_removing(self):
        p = planmod.build(self.root, "claude", [("work-1", "codex")], {"skill"}, mode="replace",
                          fetch=fake_fetch({}))
        self.assertEqual({r["id"] for r in p["removals"]}, {"skill:hello", "skill:plain"})
        run = planmod.write_run(p)
        with self.assertRaises(SystemExit):
            planmod.execute(run, backup=None)
        seen = []

        def backup():
            seen.append((self.claude / "skills" / "hello").exists())
            return "ok"
        res = planmod.execute(run, uncertain=["all"], backup=backup)
        self.assertEqual(seen, [True])  # skill still there when backup ran
        self.assertFalse((self.claude / "skills" / "hello").exists())
        self.assertTrue((self.claude / "skills" / "cx" / "SKILL.md").exists())
        self.assertIn("skill:cx", res["installed"])
        with self.assertRaises(SystemExit):
            planmod.execute(run, backup=backup)  # a plan runs once

    def test_replace_from_other_harness_keeps_harness_settings(self):
        p = planmod.build(self.root, "claude", [("work-1", "codex")], dr.kinds_for(dr.CATEGORIES),
                          mode="replace", fetch=fake_fetch({}))
        removed = {r["kind"] for r in p["removals"]}
        self.assertFalse(removed & {"setting", "hook", "permission", "memory"}, removed)
        self.assertIn("skill", removed)

    def test_failures_are_recorded_and_batch_continues(self):
        plan = {"target": "claude", "mode": "add", "removals": [], "items": [
            {"id": "a", "kind": "skill", "bucket": "viable", "actions": [{"run": [sys.executable, "-c", "raise SystemExit(3)"]}]},
            {"id": "b", "kind": "skill", "bucket": "viable", "actions": [{"write": str(self.tmp / "ok.txt"), "text": "x"}]},
            {"id": "c", "kind": "skill", "bucket": "uncertain", "actions": [{"write": str(self.tmp / "no.txt"), "text": "x"}]}]}
        run = self.tmp / "run"
        dump_json(run / "plan.json", plan)
        res = planmod.execute(run)
        self.assertEqual([f["id"] for f in res["failed"]], ["a"])
        self.assertEqual(res["installed"], ["b"])           # uncertain not chosen -> skipped
        self.assertFalse((self.tmp / "no.txt").exists())

    def test_project_restore_targets_local_files(self):
        proj = self.tmp / "proj"
        dr.write_capture(self.root, {"machine_id": "home-1", "nickname": "home"}, "claude", [],
                         {"local__proj": {"name": "proj", "remote": None,
                                          "items": adapters.claude.capture_project(proj)}})
        other = self.tmp / "elsewhere" / "proj"
        other.mkdir(parents=True)
        p = planmod.build(self.root, "claude", [("home-1", "claude")], dr.kinds_for(dr.CATEGORIES),
                          project="local__proj", project_path=str(other), fetch=fake_fetch({}))
        acts = {e["id"]: e["actions"] for e in p["items"]}
        self.assertEqual(acts["instructions:CLAUDE.local.md"][0]["write"], str(other / "CLAUDE.local.md"))
        self.assertEqual(acts["mcp:pm"][0]["cwd"], str(other))


if __name__ == "__main__":
    unittest.main()
