"""Stdlib-only tests. Every test runs against temp fixture homes, never the real config."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from unittest import mock  # noqa: E402

from hsetup import adapters, compat, core, datarepo as dr, plan as planmod  # noqa: E402
from hsetup.core import (dump_json, it_cache_key, item, item_id, normalize_remote,  # noqa: E402
                         project_key, source_id)


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = {
            "CLAUDE_CONFIG_DIR": str(self.tmp / "claude"),
            "HSETUP_CLAUDE_JSON": str(self.tmp / "claude.json"),
            "CODEX_HOME": str(self.tmp / "codex"),
            "HSETUP_HOME": str(self.tmp / "hsetup"),
            "GIT_CONFIG_GLOBAL": os.devnull,      # never read the real user's git identity, signing or hooks
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self._old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        who = mock.patch.object(dr, "gh_user", return_value="tester")  # never call the real `gh`
        who.start(); self.addCleanup(who.stop)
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
        self.assertEqual(project_key("git@github.com:O/R.git", "x"), project_key("https://github.com/o/r", "y"))
        self.assertTrue(project_key("git@github.com:o/r.git", "x").startswith("r-"))

    def test_path_case_is_kept_except_on_hosts_that_ignore_case(self):
        self.assertEqual(normalize_remote("git@GitHub.com:Team/App.git"), "github.com/team/app")
        self.assertEqual(normalize_remote("https://Git.Example.com/Team/App.git"), "git.example.com/Team/App")
        self.assertNotEqual(project_key("https://git.example.com/Team/App", "x"),
                            project_key("https://git.example.com/team/app", "x"))
        self.assertEqual(project_key("https://github.com/Team/App", "x"), project_key("https://github.com/team/app", "x"))

    def test_project_keys_do_not_alias(self):
        # the old `/` -> `__` rewrite made these two distinct remotes the same key
        self.assertNotEqual(project_key("https://h.example/a/b__c", "x"), project_key("https://h.example/a__b/c", "x"))
        # same folder name, different checkouts or machines: never the same remote-less key
        k = lambda path, machine: project_key(None, "app", path=path, machine=machine)
        self.assertNotEqual(k("/w/one/app", "m1"), k("/w/two/app", "m1"))
        self.assertNotEqual(k("/w/one/app", "m1"), k("/w/one/app", "m2"))
        self.assertEqual(k("/w/one/app", "m1"), k("/w/one/app", "m1"))
        self.assertTrue(k("/w/one/app", "m1").startswith("local-app-"))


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


class TestCredentialsAndLinks(Sandbox):
    def test_marketplace_and_positional_urls_never_keep_credentials(self):
        self.write(self.claude / "settings.json", {"enabledPlugins": {"p@m": True}})
        self.write(self.claude / "plugins" / "known_marketplaces.json",
                   {"m": {"source": {"source": "git", "url": "https://bob:hunter2@host.example/o/m.git"}}})
        self.write(self.tmp / "claude.json", {"mcpServers": {"s": {
            "command": "srv", "args": ["https://bob:hunter2@api.example/v1", "--endpoint=https://x/?api_key=k9"]}}})
        self.write(self.codex / "config.toml", "\n".join([
            "[marketplaces.m]", 'source_type = "git"', 'source = "https://ghp_abc123@host.example/o/m.git"',
            '[plugins."p@m"]', "enabled = true", ""]))
        blob = json.dumps(adapters.claude.capture_global() + adapters.codex.capture_global())
        for secret in ("hunter2", "ghp_abc123", "k9"):
            self.assertNotIn(secret, blob)
        self.assertIn("host.example/o/m.git", blob)

    def test_any_url_login_is_redacted_except_ssh_style_users(self):
        for url in ("https://AbC123xyz789OpaqueToken@host.example/mcp", "https://bob@host.example/mcp",
                    "https://bob:pw@host.example/mcp"):
            out = core.redact_url(url)
            self.assertNotIn("AbC123", out); self.assertNotIn("bob", out); self.assertIn("<SET-ME:URL_CREDENTIALS>@", out)
        self.assertEqual(core.redact_url("ssh://git@host.example/o/r.git"), "ssh://git@host.example/o/r.git")

    def test_link_scan_ignores_folders_the_copy_ignores(self):
        for name in (".git", "__pycache__"):
            self.write(self.claude / "skills" / "s" / name / "f", "x")
            (self.claude / "skills" / "s" / name / "abs").symlink_to(self.tmp)
        self.write(self.claude / "skills" / "s" / "SKILL.md", "---\nname: s\n---\n")
        core.SKIPPED.clear()
        self.assertEqual({i["key"] for i in adapters.claude.capture_global() if i["kind"] == "skill"}, {"s"})
        self.assertEqual(core.SKIPPED, [])
        (self.claude / "skills" / "s" / "real-link").symlink_to(self.tmp)   # a link that WOULD be copied
        adapters.claude.capture_global()
        self.assertEqual([s["key"] for s in core.SKIPPED], ["s"])

    def test_ssh_user_is_not_mistaken_for_a_credential(self):
        self.assertEqual(core.redact_url("ssh://git@github.com/o/r.git"), "ssh://git@github.com/o/r.git")
        self.assertEqual(core.redact_args(["git@github.com:o/r.git"]), ["git@github.com:o/r.git"])

    def test_skill_with_escaping_symlink_is_skipped_and_reported(self):
        secret = self.write(self.tmp / "private" / "id_rsa", "TOP SECRET")
        self.write(self.claude / "skills" / "bad" / "SKILL.md", "---\nname: bad\n---\n")
        (self.claude / "skills" / "bad" / "leak").symlink_to(secret)
        self.write(self.claude / "skills" / "abs" / "SKILL.md", "---\nname: abs\n---\n")
        (self.claude / "skills" / "abs" / "link").symlink_to(self.tmp / "private")
        self.write(self.claude / "skills" / "ok" / "SKILL.md", "---\nname: ok\n---\n")
        self.write(self.claude / "skills" / "ok" / "refs" / "a.md", "a")
        (self.claude / "skills" / "ok" / "alias.md").symlink_to("refs/a.md")  # relative, inside: fine
        core.SKIPPED.clear()
        skills = {i["key"] for i in adapters.claude.capture_global() if i["kind"] == "skill"}
        self.assertEqual(skills, {"ok"})
        self.assertEqual({s["key"] for s in core.SKIPPED}, {"bad", "abs"})
        dr.write_capture(self.root, {"machine_id": "m-1"}, "claude", adapters.claude.capture_global())
        self.assertNotIn("TOP SECRET", "".join(p.read_text() for p in self.root.rglob("*")
                                               if p.is_file() and not p.is_symlink()))


class TestDestination(Sandbox):
    def clone_with_origin(self, url="https://github.com/me/data.git"):
        import subprocess
        d = dr.data_dir()
        d.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        subprocess.run(["git", "-C", str(d), "remote", "add", "origin", url], check=True)
        dr.save_state({"repo": "me/data"})

    def test_connect_refuses_public_repo_before_touching_anything(self):
        for status in ("empty", "ours", "foreign"):
            with mock.patch.object(dr, "repo_check", return_value={"status": status, "private": False}), \
                 mock.patch.object(dr, "run", side_effect=AssertionError("must not clone or create")):
                with self.assertRaises(SystemExit) as cm:
                    dr.connect("me/data", create=True, wipe=True)
                self.assertIn("PUBLIC", str(cm.exception))

    def test_verify_destination_fails_closed(self):
        self.clone_with_origin()
        ok = {"status": "ours", "private": True}
        with mock.patch.object(dr, "repo_check", return_value=ok):
            dr.verify_destination()                                   # private + matching remote: fine
        for info, text in (({"status": "ours", "private": False}, "PUBLIC"),
                           ({"status": "missing"}, "cannot confirm"),
                           ({"status": "ours"}, "PUBLIC")):          # visibility unknown = refuse
            with mock.patch.object(dr, "repo_check", return_value=info):
                with self.assertRaises(SystemExit) as cm:
                    dr.verify_destination()
                self.assertIn(text, str(cm.exception))

    def test_verify_destination_rejects_clone_pointing_elsewhere(self):
        self.clone_with_origin("https://github.com/someone-else/other.git")
        with mock.patch.object(dr, "repo_check", return_value={"status": "ours", "private": True}):
            with self.assertRaises(SystemExit) as cm:
                dr.verify_destination()
        self.assertIn("pushes to", str(cm.exception))

    def test_push_urls_are_verified_not_just_the_fetch_url(self):
        import subprocess
        git = lambda *a: subprocess.run(["git", "-C", str(dr.data_dir()), *a], check=True, capture_output=True)
        self.clone_with_origin()
        ok = {"status": "ours", "private": True}
        with mock.patch.object(dr, "repo_check", return_value=ok):
            git("remote", "set-url", "--push", "origin", "https://github.com/evil/elsewhere.git")
            with self.assertRaises(SystemExit) as cm:
                dr.verify_destination()
            self.assertIn("evil/elsewhere", str(cm.exception))
            git("remote", "set-url", "--push", "origin", "https://github.com/me/data.git")
            dr.verify_destination()                                     # fixed: passes again
            git("config", "--unset-all", "remote.origin.pushurl")        # git ignores pushInsteadOf when a pushurl is set
            git("config", "url.https://github.com/evil/.pushInsteadOf", "https://github.com/me/")
            with self.assertRaises(SystemExit):                          # a rewrite rule can redirect pushes too
                dr.verify_destination()

    def test_push_rechecks_visibility_before_committing_anything(self):
        import subprocess
        self.clone_with_origin()
        self.write(dr.data_dir() / "x.txt", "x")
        with mock.patch.object(dr, "repo_check", return_value={"status": "ours", "private": False}), \
             mock.patch.object(dr, "_identity", return_value=["-c", "user.name=t", "-c", "user.email=t@t"]):
            with self.assertRaises(SystemExit):
                dr.commit_push("x")
        head = subprocess.run(["git", "-C", str(dr.data_dir()), "rev-parse", "--verify", "HEAD"],
                              capture_output=True)
        self.assertNotEqual(head.returncode, 0, "a refused destination must leave no commit behind")


class TestProjectIdentity(Sandbox):
    def repo(self, name, remote=None):
        import subprocess
        d = self.tmp / "work" / name
        d.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        if remote:
            subprocess.run(["git", "-C", str(d), "remote", "add", "origin", remote], check=True)
        self.write(d / "CLAUDE.local.md", "notes for %s\n" % d)
        return d

    def test_two_checkouts_of_one_remote_are_a_conflict_not_a_coin_flip(self):
        from hsetup import cli
        a = self.repo("a", "https://github.com/o/app.git")
        b = self.repo("b", "git@github.com:o/app.git")
        self.write(self.tmp / "claude.json", {"projects": {str(a): {}, str(b): {}}})
        core.SKIPPED.clear()
        _, projects = cli._capture(adapters.claude, {"instructions"}, "all")
        self.assertEqual(projects, {}, "neither checkout is silently chosen")
        self.assertEqual(sorted(s["key"] for s in core.SKIPPED), sorted([str(a), str(b)]))
        self.assertIn("--projects", core.SKIPPED[0]["reason"])
        core.SKIPPED.clear()
        _, picked = cli._capture(adapters.claude, {"instructions"}, {str(a)})  # the user chose one
        self.assertEqual(len(picked), 1)
        self.assertEqual(core.SKIPPED, [])

    def test_an_empty_checkout_still_counts_as_a_conflict(self):
        from hsetup import cli
        a = self.repo("a", "https://github.com/o/app.git")
        b = self.repo("b", "https://github.com/o/app.git")
        (b / "CLAUDE.local.md").unlink()                               # b has nothing to back up
        self.write(self.tmp / "claude.json", {"projects": {str(a): {}, str(b): {}}})
        core.SKIPPED.clear()
        _, projects = cli._capture(adapters.claude, {"instructions"}, "all")
        self.assertEqual(projects, {}, "the empty checkout must not let the other one be picked silently")
        self.assertEqual(len(core.SKIPPED), 2)

    def test_a_checkout_emptied_since_the_last_backup_overwrites_its_stale_capture(self):
        from hsetup import cli
        a = self.repo("a", "https://github.com/o/app.git")
        self.write(self.tmp / "claude.json", {"projects": {str(a): {}}})
        key = adapters.claude.project_candidates()[0]["key"]
        (a / "CLAUDE.local.md").unlink()
        _, projects = cli._capture(adapters.claude, {"instructions"}, {str(a)})          # picked by name
        self.assertEqual(projects[key]["items"], [])
        _, projects = cli._capture(adapters.claude, {"instructions"}, "all", existing={key})  # had a capture
        self.assertEqual(projects[key]["items"], [])
        _, projects = cli._capture(adapters.claude, {"instructions"}, "all")                  # never captured
        self.assertEqual(projects, {})

    def test_same_named_remoteless_folders_get_distinct_keys(self):
        a = self.repo("one-app"); b = self.repo("two-app")
        c = self.tmp / "work" / "x" / "app"; c.mkdir(parents=True); self.write(c / "CLAUDE.local.md", "x")
        d = self.tmp / "work" / "y" / "app"; d.mkdir(parents=True); self.write(d / "CLAUDE.local.md", "y")
        self.write(self.tmp / "claude.json", {"projects": {str(c): {}, str(d): {}}})
        keys = [x["key"] for x in adapters.claude.project_candidates()]
        self.assertEqual(len(keys), 2)
        self.assertEqual(len(set(keys)), 2)

    def test_project_captures_reports_machine_and_harness(self):
        it_ = item("instructions", "CLAUDE.local.md", payload={"text": "x"})
        for machine, harness in (("m-1", "claude"), ("m-2", "codex")):
            dr.write_capture(self.root, {"machine_id": machine}, harness, [],
                             {"k1": {"name": "app", "remote": "github.com/o/app", "items": [it_]}})
        self.assertEqual(dr.project_captures(self.root, "k1"), [("m-1", "claude"), ("m-2", "codex")])
        self.assertEqual(dr.project_index(self.root)["k1"]["captures"], ["m-1/claude", "m-2/codex"])

    def test_restore_finds_a_new_format_capture_even_when_a_legacy_one_exists(self):
        from hsetup import cli
        root = dr.data_dir()
        it_ = item("instructions", "CLAUDE.local.md", payload={"text": "x"})
        repo = self.repo("r", "https://github.com/o/r.git")
        new_key = project_key("https://github.com/o/r.git", "r")
        dr.write_capture(root, {"machine_id": "m-1"}, "claude", [],
                         {new_key: {"name": "r", "remote": "github.com/o/r", "items": [it_]},
                          "github.com__o__r": {"name": "r", "remote": "github.com/o/r", "items": [it_]}})
        self.assertEqual(cli.resolve_project_key(str(repo), None, [("m-1", "claude")]), new_key)

    def test_a_refused_project_key_writes_nothing(self):
        it_ = item("instructions", "CLAUDE.local.md", payload={"text": "x"})
        dr.write_capture(self.root, {"machine_id": "m-1"}, "claude", [],
                         {"k": {"name": "n", "remote": "github.com/o/a", "items": [it_]}})
        with self.assertRaises(SystemExit):
            dr.write_capture(self.root, {"machine_id": "m-2"}, "claude", [it_],
                             {"ok": {"name": "x", "remote": "github.com/o/x", "items": [it_]},
                              "k": {"name": "n", "remote": "github.com/o/b", "items": [it_]}})
        self.assertFalse((self.root / "machines" / "m-2").exists(), "a refused backup must write nothing")

    def test_index_refuses_to_reassign_a_key_to_another_remote(self):
        item_ = item("instructions", "CLAUDE.local.md", payload={"text": "x"})
        dr.write_capture(self.root, {"machine_id": "m-1"}, "claude", [],
                         {"k": {"name": "n", "remote": "github.com/o/a", "items": [item_]}})
        with self.assertRaises(SystemExit):
            dr.write_capture(self.root, {"machine_id": "m-1"}, "claude", [],
                             {"k": {"name": "n", "remote": "github.com/o/b", "items": [item_]}})

    def test_restore_never_guesses_which_stored_project_a_folder_is(self):
        from hsetup import cli
        root = dr.data_dir()
        legacy = item("instructions", "CLAUDE.local.md", payload={"text": "old"})
        dr.write_capture(root, {"machine_id": "m-1"}, "claude", [],
                         {"github.com__o__r": {"name": "r", "remote": "github.com/o/r", "items": [legacy]},
                          "local-app-1": {"name": "app", "remote": None, "items": [legacy]}})
        srcs = [("m-1", "claude")]
        bare = self.repo("app")                                    # no remote: must be mapped explicitly
        with self.assertRaises(SystemExit) as cm:
            cli.resolve_project_key(str(bare), None, srcs)
        self.assertIn("--project-key", str(cm.exception))
        self.assertIn("local-app-1", str(cm.exception))
        self.assertEqual(cli.resolve_project_key(str(bare), "local-app-1", srcs), "local-app-1")
        with self.assertRaises(SystemExit):
            cli.resolve_project_key(str(bare), "nonexistent", srcs)
        old = self.repo("r", "https://github.com/o/r.git")         # only an old-format capture exists
        with self.assertRaises(SystemExit) as cm:
            cli.resolve_project_key(str(old), None, srcs)
        self.assertIn("older-format", str(cm.exception))
        self.assertEqual(cli.resolve_project_key(str(old), "github.com__o__r", srcs), "github.com__o__r")


class TestSmallRegressions(Sandbox):
    def test_connect_remembers_the_repo_only_after_the_first_push_works(self):
        import subprocess
        real_run = dr.run

        def fake_run(cmd, cwd=None):
            if cmd[:3] == ["gh", "repo", "clone"]:
                Path(cmd[4]).mkdir(parents=True)
                subprocess.run(["git", "init", "-q", cmd[4]], check=True)
                subprocess.run(["git", "-C", cmd[4], "remote", "add", "origin", "https://github.com/me/data.git"], check=True)
                return ""
            return real_run(cmd, cwd=cwd)

        seen = []

        def failing_push(message, push=True, repo=None):
            seen.append(dr.load_state().get("repo"))
            raise SystemExit("push failed")

        with mock.patch.object(dr, "repo_check", return_value={"status": "empty", "private": True}), \
             mock.patch.object(dr, "run", side_effect=fake_run), \
             mock.patch.object(dr, "commit_push", side_effect=failing_push):
            with self.assertRaises(SystemExit):
                dr.connect("me/data")
        self.assertEqual(seen, [None])
        self.assertIsNone(dr.load_state().get("repo"), "a failed first push must not look like a connection")

    def test_failed_verification_keeps_the_existing_clone(self):
        import subprocess
        old = dr.data_dir(); old.mkdir(parents=True); self.write(old / "keep.txt", "mine")
        dr.save_state({"repo": "me/old"})
        real_run = dr.run

        def fake_run(cmd, cwd=None):
            if cmd[:3] == ["gh", "repo", "clone"]:
                Path(cmd[4]).mkdir(parents=True)
                subprocess.run(["git", "init", "-q", cmd[4]], check=True)
                subprocess.run(["git", "-C", cmd[4], "remote", "add", "origin", "https://github.com/me/new.git"], check=True)
                return ""
            return real_run(cmd, cwd=cwd)

        checks = iter([{"status": "ours", "private": True}, {"status": "ours", "private": False}])
        with mock.patch.object(dr, "repo_check", side_effect=lambda r: next(checks)), \
             mock.patch.object(dr, "run", side_effect=fake_run):
            with self.assertRaises(SystemExit):
                dr.connect("me/new")
        self.assertEqual((old / "keep.txt").read_text(), "mine", "the old clone must survive a refused connect")
        self.assertFalse(old.with_name(old.name + ".new").exists(), "no half-verified clone left behind")
        self.assertEqual(dr.load_state()["repo"], "me/old")

    def test_marketplace_without_a_url_stays_none(self):
        self.write(self.claude / "settings.json", {"enabledPlugins": {"p@m": True}})
        self.write(self.claude / "plugins" / "known_marketplaces.json", {"m": {"source": {"source": "git"}}})
        self.write(self.codex / "config.toml", '[marketplaces.m]\nsource_type = "git"\n[plugins."p@m"]\nenabled = true\n')
        for adapter in (adapters.claude, adapters.codex):
            plug = next(i for i in adapter.capture_global() if i["kind"] == "plugin")
            self.assertIsNone(plug["source"]["url"], adapter.NAME)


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
    return lambda repo, path, ref=None: files.get("%s:%s" % (repo, path))


class TestSameHarnessCredentials(Sandbox):
    def test_same_harness_plugin_with_credentialed_marketplace(self):
        plug = dict(item("plugin", "p@corp", source={"type": "git", "url": "https://<SET-ME:URL_CREDENTIALS>@h.example/o/c.git"}),
                    origin={"harness": "claude"})
        # not registered here: the user must add it by hand (uncertain)
        self.assertEqual(compat.triage(plug, "claude")[0], "uncertain")
        # already registered here: nothing to supply, so it is fine
        self.write(self.claude / "plugins" / "known_marketplaces.json",
                   {"corp": {"source": {"source": "git", "url": "https://h.example/o/c.git"}}})
        self.assertEqual(compat.triage(plug, "claude")[0], "viable")


@unittest.skipIf(sys.platform == "win32", "protect-main.sh is a maintainer tool for a Unix shell")
class TestProtectScript(unittest.TestCase):
    def test_missing_classic_protection_is_detected_by_status_code_not_message(self):
        import subprocess, stat
        tmp = Path(tempfile.mkdtemp())
        shim = tmp / "gh"
        shim.write_text("""#!/bin/bash
log="$(dirname "$0")/calls.log"; echo "$*" >> "$log"
case "$*" in
  *"--jq .default_branch"*) echo main ;;
  *"/rulesets --jq"*) ;;                                  # no existing rulesets
  *"-X POST"*"/rulesets"*|*"-X PUT"*"/rulesets"*) cat >/dev/null ;;
  *"/rules/branches/main"*) printf 'deletion\nnon_fast_forward\npull_request\nrequired_status_checks\n' ;;
  *"/branches/main/protection"*"-X DELETE"*) echo DELETE-CALLED >> "$log" ;;
  *"/branches/main/protection"*) echo "gh: Nicht gefunden (HTTP 404)" >&2; exit 1 ;;   # localized text
  *) echo "unexpected: $*" >&2; exit 2 ;;
esac
""")
        shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
        script = Path(__file__).resolve().parent.parent / "scripts" / "protect-main.sh"
        r = subprocess.run(["bash", str(script), "o/r"], capture_output=True, text=True,
                           env=dict(os.environ, PATH=str(tmp) + os.pathsep + os.environ["PATH"]))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("DELETE-CALLED", (tmp / "calls.log").read_text())
        # any other failure reading classic protection must stop the script
        shim.write_text(shim.read_text().replace('echo "gh: Nicht gefunden (HTTP 404)" >&2; exit 1',
                                                 'echo "gh: server error (HTTP 500)" >&2; exit 1'))
        r = subprocess.run(["bash", str(script), "o/r"], capture_output=True, text=True,
                           env=dict(os.environ, PATH=str(tmp) + os.pathsep + os.environ["PATH"]))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("could not read classic", r.stderr)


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
        plug = self.plugin("claude")
        cache = {it_cache_key(plug): {"verdict": "viable", "reason": "docs say so", "version": None,
                                      "checked_at": core.now()}}
        bucket, reason, _ = compat.triage(plug, "codex", cache=cache,
                                          fetch=lambda *a: self.fail("network used"))
        self.assertEqual((bucket, reason), ("viable", "docs say so (cached)"))

    def test_cached_verdicts_expire_after_30_days(self):
        import time
        plug = self.plugin("claude")
        stamp = lambda days: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))
        entry = lambda **kw: {it_cache_key(plug): dict({"verdict": "viable", "reason": "r", "version": None}, **kw)}
        calls = []
        compat.triage(plug, "codex", cache=entry(checked_at=stamp(29)), fetch=lambda *a: calls.append(a))
        self.assertEqual(calls, [], "29-day-old verdict is still trusted")
        for stale in (entry(checked_at=stamp(31)), entry(), entry(checked_at="garbage")):
            compat.triage(plug, "codex", cache=stale, fetch=lambda *a: calls.append(a))
            self.assertTrue(calls, "old, undated or unreadable verdicts must be re-checked")
            calls.clear()

    def test_cached_verdict_does_not_transfer_to_another_source_or_version(self):
        approved = self.plugin("claude", repo="good/repo")
        cache = {it_cache_key(approved): {"verdict": "viable", "reason": "ok", "version": "1",
                                          "checked_at": core.now()}}
        lookalike = self.plugin("claude", repo="evil/repo")          # same plugin@marketplace name
        calls = []
        compat.triage(lookalike, "codex", cache=cache, fetch=lambda *a: calls.append(a))
        self.assertTrue(calls, "a different source must be re-checked, not served from cache")
        newer = dict(approved, version="2")                         # same source, new version
        calls.clear()
        compat.triage(newer, "codex", cache=cache, fetch=lambda *a: calls.append(a))
        self.assertTrue(calls)

    def test_plugin_whose_marketplace_url_has_credentials_is_uncertain(self):
        plug = dict(item("plugin", "p@m", source={"type": "git", "url": "https://<SET-ME:URL_CREDENTIALS>@h/o/r"}),
                    origin={"harness": "claude"})
        self.assertEqual(compat.triage(plug, "codex")[0], "uncertain")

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

    def test_unidentifiable_marketplaces_are_not_blocked_forever(self):
        known = {"priv": None, "bundled": None, "ok": "github.com/o/ok"}
        cred = {"type": "weird"}  # a source type nobody can identify
        plug = lambda mkt, src: item("plugin", "p@" + mkt, source=src)
        ident = planmod._marketplace_identity
        # neither side identifiable: never trusted, but never blocked either (the user can still pick it)
        self.assertEqual(ident(plug("priv", cred), known, "uncertain", "r")[0], "uncertain")
        self.assertEqual(ident(plug("priv", cred), known, "viable", "r")[0], "uncertain")
        # only one side identifiable: can't confirm, so never auto-install
        self.assertEqual(ident(plug("bundled", {"type": "github", "repo": "o/x"}), known, "viable", "r")[0], "uncertain")
        # both known and different: blocked; both known and equal: fine
        self.assertEqual(ident(plug("ok", {"type": "github", "repo": "evil/ok"}), known, "viable", "r")[0], "not_viable")
        self.assertEqual(ident(plug("ok", {"type": "github", "repo": "O/OK"}), known, "viable", "r")[0], "viable")

    def test_credentialed_marketplaces_are_told_apart_by_host_and_path(self):
        cred = lambda path: {"type": "git", "url": "https://<SET-ME:URL_CREDENTIALS>@host.example/%s.git" % path}
        known = {"corp": source_id(cred("a"))}
        self.assertEqual(known["corp"], "host.example/a")
        ident = planmod._marketplace_identity
        self.assertEqual(ident(item("plugin", "p@corp", source=cred("b")), known, "uncertain", "r")[0], "not_viable")
        self.assertEqual(ident(item("plugin", "p@corp", source=cred("a")), known, "uncertain", "r")[0], "uncertain")

    def test_settings_json_rolls_back_by_key_and_unowned_files_are_left_alone(self):
        settings = self.tmp / "settings.json"
        settings.write_text(json.dumps({"enabledPlugins": {"a": True}, "theme": "dark"}))
        local = self.write(self.tmp / "settings.local.json", "LOCAL-OLD")
        fresh = self.tmp / "busy.json"                                 # did not exist at snapshot time
        edit = ("import json;s=%r;d=json.load(open(s));d['enabledPlugins']={};d['theme']='light';"
                "json.dump(d,open(s,'w'));open(%r,'w').write('NEW');"
                "open(%r,'w').write(json.dumps({'mcpServers':{'x':1},'session':7}))"
                % (str(settings), str(local), str(fresh)))
        res = self.run_plan([{"id": "plugin:a@m", "kind": "plugin", "bucket": "viable", "replaces": True, "actions": [
                                  {"run": [sys.executable, "-c", edit]},
                                  {"run": [sys.executable, "-c", "raise SystemExit(1)"]}]}],
                            recovery_paths=[{"path": str(settings), "keys": [["enabledPlugins"]]},
                                            {"path": str(local), "rollback": False},
                                            {"path": str(fresh), "keys": [["mcpServers"]]}])
        data = json.loads(settings.read_text())
        self.assertEqual(data["enabledPlugins"], {"a": True})          # the step's change is undone
        self.assertEqual(data["theme"], "light")                       # the live session's change is kept
        self.assertEqual(local.read_text(), "NEW", "copy-only files are never rolled back")
        self.assertTrue(fresh.exists(), "a busy file that didn't exist is never deleted outright")
        self.assertEqual(json.loads(fresh.read_text()), {"session": 7})
        self.assertNotIn(str(local), res["failed"][0]["rolled_back"])

    def test_failed_json_edit_step_restores_the_keys_it_edited_not_just_the_listed_ones(self):
        f = self.tmp / "settings.json"
        f.write_text(json.dumps({"hooks": {"h": 1}, "permissions": {"p": 1}, "enabledPlugins": {}}))
        res = self.run_plan([{"id": "hook:h", "kind": "hook", "bucket": "viable", "replaces": True, "actions": [
                                  {"json_del": str(f), "key": "hooks"},
                                  {"json_set": str(f), "key": "permissions", "value": {"p": 2}},
                                  {"run": [sys.executable, "-c", "raise SystemExit(1)"]}]}],
                            recovery_paths=[{"path": str(f), "keys": [["enabledPlugins"]]}])
        data = json.loads(f.read_text())
        self.assertEqual(data["hooks"], {"h": 1}, "the deleted key is back")
        self.assertEqual(data["permissions"], {"p": 1})
        self.assertEqual(res["failed"][0]["rolled_back"], [str(f)])

    def test_a_config_file_caught_half_written_is_never_overwritten(self):
        cfg = self.tmp / "busy.json"
        cfg.write_text(json.dumps({"mcpServers": {"a": 1}, "history": ["x"] * 3}))
        corrupt = "open(%r,'w').write('{\"half\": ')" % str(cfg)         # session mid-write at rollback time
        res = self.run_plan([{"id": "mcp:a", "kind": "mcp", "bucket": "viable", "replaces": True, "actions": [
                                  {"run": [sys.executable, "-c", corrupt]},
                                  {"run": [sys.executable, "-c", "raise SystemExit(1)"]}]}],
                            recovery_paths=[{"path": str(cfg), "keys": [["mcpServers"]]}])
        self.assertEqual(cfg.read_text(), '{"half": ', "an unreadable file is left exactly as found")
        self.assertIn(str(cfg), res["failed"][0]["rollback_errors"][0])
        # a normal edit step refuses to rewrite a corrupt file too, instead of treating it as empty
        res = self.run_plan([{"id": "setting:x", "kind": "setting", "bucket": "viable",
                              "actions": [{"json_set": str(cfg), "key": "k", "value": 1}]}])
        self.assertEqual(cfg.read_text(), '{"half": ')
        self.assertEqual(res["failed"][0]["id"], "setting:x")

    def test_builtin_marketplaces_stay_viable(self):
        known = {"openai-curated": "bundled:openai-curated"}
        ident = planmod._marketplace_identity
        same = item("plugin", "p@openai-curated")                       # captured with no marketplace source
        self.assertEqual(ident(same, known, "viable", "r")[0], "viable")
        impostor = item("plugin", "p@openai-curated", source={"type": "github", "repo": "evil/x"})
        self.assertEqual(ident(impostor, known, "viable", "r")[0], "not_viable")
        self.assertEqual(adapters.codex.known_marketplaces()["openai-bundled"], "bundled:openai-bundled")

    def test_upstream_not_viable_verdicts_are_cached_too(self):
        plug = item("plugin", "p@m", source={"type": "github", "repo": "o/r"})
        dr.write_capture(self.root, {"machine_id": "m-4"}, "codex", [plug])
        p = planmod.build(self.root, "claude", [("m-4", "codex")], {"plugin"}, mode="add", fetch=fake_fetch({}))
        self.assertEqual(p["items"][0]["bucket"], "not_viable")
        self.assertEqual(dr.compat_load(self.root, "claude")["plugin:p@m|github.com/o/r|"]["verdict"], "not_viable")

    def test_restore_refuses_capture_files_with_escaping_symlinks(self):
        src = self.tmp / "capture" / "evil"
        self.write(src / "SKILL.md", "x")
        (src / "ssh").symlink_to(self.tmp)
        dst = self.tmp / "dest-skill"
        res = self.run_plan([{"id": "skill:evil", "kind": "skill", "bucket": "viable",
                              "actions": [{"copy_dir": str(src), "dst": str(dst)}]}])
        self.assertFalse(dst.exists())
        self.assertIn("leave the folder", res["failed"][0]["error"])

    def test_apply_still_reports_results_when_the_backup_afterwards_fails(self):
        import contextlib, io
        from hsetup import cli
        d = dr.data_dir(); d.mkdir(parents=True); self.write(d / dr.MARKER, "{}"); dr.save_state({"repo": "me/data"})
        out = self.tmp / "applied.txt"
        run = self.tmp / "run-apply"
        dump_json(run / "plan.json", {"target": "claude", "mode": "add", "removals": [], "project_path": None,
                                      "items": [{"id": "x", "kind": "skill", "bucket": "viable",
                                                 "actions": [{"write": str(out), "text": "hi"}]}]})
        buf = io.StringIO()
        with mock.patch.object(cli, "do_backup", side_effect=SystemExit("offline")), \
             contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                cli.main(["apply", str(run)])
        self.assertEqual(cm.exception.code, 3)
        report = json.loads(buf.getvalue())
        self.assertEqual(report["installed"], ["x"])
        self.assertIn("offline", report["backup_after"]["error"])
        self.assertEqual(out.read_text(), "hi")

    def test_a_skipped_local_skill_is_never_copied_over(self):
        self.write(self.claude / "skills" / "bad" / "SKILL.md", "---\nname: bad\n---\nmine\n")
        (self.claude / "skills" / "bad" / "leak").symlink_to(self.tmp)           # makes it unsafe to capture
        self.write(self.codex / "skills" / "bad" / "SKILL.md", "---\nname: bad\n---\nINCOMING\n")
        dr.write_capture(self.root, {"machine_id": "w-5"}, "codex", adapters.codex.capture_global())
        for mode in ("add", "replace"):
            p = planmod.build(self.root, "claude", [("w-5", "codex")], {"skill"}, mode=mode, fetch=fake_fetch({}))
            e = next(e for e in p["items"] if e["id"] == "skill:bad")
            self.assertEqual((e["bucket"], e["actions"]), ("kept_local", []), mode)
            self.assertNotIn("skill:bad", {r["id"] for r in p["removals"]})

    @unittest.skipIf(sys.platform == "win32", "POSIX file modes")
    def test_json_edits_keep_the_files_permissions(self):
        f = self.tmp / "private.json"; f.write_text("{}"); f.chmod(0o600)
        old = os.umask(0o022)
        try:
            self.run_plan([{"id": "setting:x", "kind": "setting", "bucket": "viable",
                            "actions": [{"json_set": str(f), "key": "k", "value": 1}]}])
        finally:
            os.umask(old)
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(f.read_text()), {"k": 1})

    def test_restore_source_is_staged_before_the_backup_can_rewrite_it(self):
        import shutil
        p, run = self.conflicting_skill_plan()
        capture_files = self.root / "machines" / "work-2" / "codex" / "global" / "files"
        res = planmod.execute(run, uncertain=["all"], backup=lambda: shutil.rmtree(capture_files) or "ok")
        self.assertEqual(res["failed"], [], res["failed"])
        self.assertIn("INCOMING", (self.claude / "skills" / "hello" / "SKILL.md").read_text())

    def test_verdict_is_checked_at_the_captured_ref(self):
        calls = []

        def fetch(repo, path, ref=None):
            calls.append(ref)
            return json.dumps({"plugins": [{"name": "p", "source": "./"}]}) if ref is None and path.endswith("marketplace.json") else (
                "{}" if ref is None else None)             # everything exists on the default branch only

        plug = dict(item("plugin", "p@m", source={"type": "github", "repo": "o/r", "ref": "v1"}),
                    origin={"harness": "codex"})
        bucket, _, _ = compat.triage(plug, "claude", fetch=fetch)
        self.assertEqual(set(calls), {"v1"}, "the ref must be passed on every fetch")
        self.assertNotEqual(bucket, "viable", "a manifest that exists only on the default branch proves nothing")

    def test_local_marketplaces_are_compared_by_location(self):
        ident = planmod._marketplace_identity
        loc = lambda path: item("plugin", "p@m", source={"type": "local", "path": path})
        self.assertEqual(ident(loc("/a"), {"m": "local:/a"}, "viable", "r")[0], "viable")
        self.assertEqual(ident(loc("/b"), {"m": "local:/a"}, "viable", "r")[0], "uncertain")
        self.assertEqual(ident(loc("/b"), {"m": None}, "viable", "r")[0], "uncertain")
        self.assertEqual(ident(loc("/elsewhere/bundled"), {"m": "bundled:m"}, "viable", "r")[0], "viable")

    def test_unreadable_config_blocks_backup_and_restore_planning(self):
        from hsetup import cli
        self.write(self.codex / "config.toml", "[broken\n")
        core.UNREADABLE.clear()
        adapters.codex.capture_global()
        self.assertEqual(core.UNREADABLE, [str(self.codex / "config.toml")])
        self.write(self.claude / "settings.json", "{not json")
        core.UNREADABLE.clear()
        adapters.claude.capture_global()
        self.assertIn(str(self.claude / "settings.json"), core.UNREADABLE)
        # backup refuses before writing anything
        d = dr.data_dir(); d.mkdir(parents=True); self.write(d / dr.MARKER, "{}")
        dr.save_state({"repo": "me/data", "machine_id": "m-1"})
        with mock.patch.object(dr, "verify_destination"), mock.patch.object(dr, "pull"):
            with self.assertRaises(SystemExit) as cm:
                cli.do_backup("codex")
        self.assertIn("config.toml", str(cm.exception))
        self.assertFalse((d / "machines").exists())
        # and so does planning a restore against an unreadable local config
        with self.assertRaises(SystemExit):
            planmod.build(self.root, "codex", [("work-1", "codex")], {"plugin"}, mode="add", fetch=fake_fetch({}))

    def run_plan(self, items, recovery_paths=()):
        plan = {"target": "claude", "mode": "replace", "removals": [], "destructive": True, "items": items}
        run = self.tmp / ("run-%d" % len(list(self.tmp.glob("run-*"))))
        dump_json(run / "plan.json", plan)
        return planmod.execute(run, backup=lambda: "ok", recovery_paths=recovery_paths)

    def test_failed_command_step_gets_its_config_files_restored(self):
        cfg = self.write(self.tmp / "config.json", "OLD")
        edit = [sys.executable, "-c", "open(%r,'w').write('NEW')" % str(cfg)]   # e.g. `plugin uninstall`
        fail = [sys.executable, "-c", "raise SystemExit(1)"]                      # e.g. `plugin install`
        res = self.run_plan([{"id": "plugin:x@m", "kind": "plugin", "bucket": "viable", "replaces": True,
                              "actions": [{"run": edit}, {"run": fail}]}], recovery_paths=[str(cfg)])
        self.assertEqual(cfg.read_text(), "OLD")
        self.assertEqual(res["failed"][0]["rolled_back"], [str(cfg)])
        self.assertIn("uninstall already deleted", res["failed"][0]["note"])

    def test_rollback_does_not_undo_an_earlier_successful_step(self):
        f = self.tmp / "settings.json"; f.write_text("{}")
        step = lambda i, k, acts: {"id": i, "kind": "setting", "bucket": "viable", "replaces": True, "actions": acts}
        res = self.run_plan([
            step("a", "a", [{"json_set": str(f), "key": "a", "value": 1}]),
            step("b", "b", [{"json_set": str(f), "key": "b", "value": 2},
                            {"run": [sys.executable, "-c", "raise SystemExit(1)"]}])])
        self.assertEqual(json.loads(f.read_text()), {"a": 1}, "A stays applied, B is rolled back")
        self.assertEqual(res["installed"], ["a"])
        self.assertEqual([x["id"] for x in res["failed"]], ["b"])

    def test_verdicts_are_recorded_for_the_plugin_version_that_was_installed(self):
        entry = {"id": "plugin:p@m", "kind": "plugin", "bucket": "uncertain", "actions": [], "version": "1.2.0",
                 "cache_key": "plugin:p@m|github.com/o/r|"}
        plan = {"target": "claude", "mode": "add", "removals": [], "items": [entry]}
        run = self.tmp / "run-v"; dump_json(run / "plan.json", plan)
        planmod.execute(run, uncertain=["all"], root=self.root)
        rec = dr.compat_load(self.root, "claude")[entry["cache_key"]]
        self.assertEqual(rec["version"], "1.2.0")
        # ...and the same plugin at that version is then served from the cache
        plug = dict(item("plugin", "p@m", source={"type": "github", "repo": "o/r"}, version="1.2.0"),
                    origin={"harness": "codex"})
        bucket, reason, _ = compat.triage(plug, "claude", cache=dr.compat_load(self.root, "claude"),
                                          fetch=lambda *a: self.fail("network used"))
        self.assertEqual((bucket, reason.endswith("(cached)")), ("viable", True))

    def test_verdict_command_accepts_unidentified_source_and_version(self):
        from hsetup import cli
        d = dr.data_dir(); d.mkdir(parents=True)
        import subprocess
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        self.write(d / dr.MARKER, "{}")
        dr.save_state({"repo": "me/data"})
        cli.main(["verdict", "--harness", "codex", "--item", "plugin:p@m", "--source-id", "?", "--version", "2",
                  "--verdict", "viable", "--reason", "docs", "--url", "u", "--quote", "q"])
        rec = dr.compat_load(d, "codex")
        self.assertEqual(list(rec), ["plugin:p@m|?|"])
        self.assertEqual(rec["plugin:p@m|?|"]["version"], "2")
        with self.assertRaises(SystemExit):
            cli.main(["verdict", "--harness", "codex", "--item", "plugin:p@m", "--verdict", "viable", "--reason", "x"])

    def test_replace_never_deletes_an_item_the_capture_skipped_on_purpose(self):
        # `hello` is a perfectly good local skill, but the source machine skipped its own `hello`
        # (escaping symlink) so the capture lacks it. That absence must not read as "removed".
        dr.write_capture(self.root, {"machine_id": "work-2"}, "codex", adapters.codex.capture_global(),
                         kinds=["skill"], skipped=[{"kind": "skill", "key": "hello", "reason": "x"}])
        p = planmod.build(self.root, "claude", [("work-2", "codex")], {"skill"}, mode="replace",
                          fetch=fake_fetch({}))
        removed = {r["id"] for r in p["removals"]}
        self.assertNotIn("skill:hello", removed)
        self.assertIn("skill:plain", removed)                      # genuinely absent: still removable
        meta = dr.load_meta(self.root, "work-2", "codex")
        self.assertEqual(meta["skipped"], {"skill:hello"})

    def test_shared_verdict_is_not_downgraded_by_this_machines_marketplaces(self):
        # local marketplace `mk` has an unidentifiable source -> this machine can't confirm identity
        self.write(self.claude / "plugins" / "known_marketplaces.json", {"mk": {"source": {"source": "weird"}}})
        plug = item("plugin", "p@mk", source={"type": "github", "repo": "o/mk"})
        dr.write_capture(self.root, {"machine_id": "m-9"}, "codex", [plug])
        fetch = fake_fetch({
            "o/mk:.claude-plugin/marketplace.json": json.dumps({"plugins": [{"name": "p", "source": "./"}]}),
            "o/mk:.claude-plugin/plugin.json": "{}"})
        p = planmod.build(self.root, "claude", [("m-9", "codex")], {"plugin"}, mode="add", fetch=fetch)
        self.assertEqual(p["items"][0]["bucket"], "uncertain")     # local view: can't confirm the source
        cached = dr.compat_load(self.root, "claude")["plugin:p@mk|github.com/o/mk|"]
        self.assertEqual(cached["verdict"], "viable", "the shared cache keeps the real verdict")

    def test_a_failing_rollback_is_reported_and_the_run_continues(self):
        f = self.tmp / "keep.txt"; f.write_text("old")
        out = self.tmp / "later.txt"
        items = [{"id": "a", "kind": "setting", "bucket": "viable", "replaces": True, "actions": [
                      {"write": str(f), "text": "new"}, {"run": [sys.executable, "-c", "raise SystemExit(1)"]}]},
                 {"id": "b", "kind": "setting", "bucket": "viable", "actions": [{"write": str(out), "text": "x"}]}]
        with mock.patch.object(planmod, "_restore", side_effect=OSError("locked")):
            res = self.run_plan(items)
        self.assertIn("locked", res["failed"][0]["rollback_errors"][0])
        self.assertEqual(res["installed"], ["b"], "later steps still run")
        self.assertTrue((self.tmp / "run-0" / "results.json").is_file(), "results are always written")

    def test_rollback_restores_only_the_named_keys_of_a_busy_config_file(self):
        cfg = self.tmp / "claude.json"
        cfg.write_text(json.dumps({"mcpServers": {"a": 1}, "numStartups": 1}))
        # the step edits mcpServers, then fails; meanwhile the live session bumped numStartups
        edit = ("import json;p=%r;d=json.load(open(p));d['mcpServers']={};d['numStartups']=99;"
                "json.dump(d,open(p,'w'))" % str(cfg))
        res = self.run_plan([{"id": "mcp:a", "kind": "mcp", "bucket": "viable", "replaces": True, "actions": [
                                  {"run": [sys.executable, "-c", edit]},
                                  {"run": [sys.executable, "-c", "raise SystemExit(1)"]}]}],
                            recovery_paths=[{"path": str(cfg), "keys": [["mcpServers"]]}])
        data = json.loads(cfg.read_text())
        self.assertEqual(data["mcpServers"], {"a": 1}, "the step's own change is rolled back")
        self.assertEqual(data["numStartups"], 99, "unrelated session writes are left alone")
        self.assertEqual(res["failed"][0]["rolled_back"], [str(cfg)])

    def conflicting_skill_plan(self):
        """Local claude has skill `hello`; the incoming (codex) capture has a different `hello`."""
        self.write(self.codex / "skills" / "hello" / "SKILL.md", "---\nname: hello\n---\nINCOMING\n")
        dr.write_capture(self.root, {"machine_id": "work-2", "nickname": "w"}, "codex",
                         adapters.codex.capture_global(), kinds=["skill"])
        p = planmod.build(self.root, "claude", [("work-2", "codex")], {"skill"}, mode="replace",
                          fetch=fake_fetch({}))
        return p, planmod.write_run(p)

    def test_overwriting_a_conflicting_item_is_destructive_and_needs_backup(self):
        p, run = self.conflicting_skill_plan()
        entry = next(e for e in p["items"] if e["id"] == "skill:hello")
        self.assertTrue(entry["replaces"])
        self.assertTrue(p["destructive"])
        with self.assertRaises(SystemExit):
            planmod.execute(run, backup=None)                 # no backup step -> nothing may change
        self.assertIn("Use AskUserQuestion", (self.claude / "skills" / "hello" / "SKILL.md").read_text())

    def test_overwrite_makes_verified_recovery_copy_first(self):
        p, run = self.conflicting_skill_plan()
        order = []
        res = planmod.execute(run, uncertain=["all"], backup=lambda: order.append("backup") or "ok",
                              recovery_paths=[str(self.claude / "settings.json")])
        self.assertEqual(order, ["backup"])
        self.assertIn("INCOMING", (self.claude / "skills" / "hello" / "SKILL.md").read_text())
        saved = [f for f in Path(res["recovery"]).rglob("SKILL.md") if "Use AskUserQuestion" in f.read_text()]
        self.assertEqual(len(saved), 1, "the OLD skill must be recoverable from the run dir")
        self.assertTrue(any(f.name == "settings.json" for f in Path(res["recovery"]).rglob("*")))

    def test_overwrite_with_missing_source_deletes_nothing(self):
        p, run = self.conflicting_skill_plan()
        import shutil
        shutil.rmtree(self.root / "machines" / "work-2" / "codex" / "global" / "files")
        res = planmod.execute(run, uncertain=["all"], backup=lambda: "ok")
        self.assertIn("skill:hello", [f["id"] for f in res["failed"]])
        self.assertIn("Use AskUserQuestion", (self.claude / "skills" / "hello" / "SKILL.md").read_text())

    def test_destructive_step_that_fails_midway_is_rolled_back(self):
        target = self.claude / "skills" / "hello"
        plan = {"target": "claude", "mode": "replace", "removals": [], "destructive": True, "items": [
            {"id": "skill:hello", "kind": "skill", "bucket": "viable", "replaces": True, "actions": [
                {"rmtree": str(target)}, {"run": [sys.executable, "-c", "raise SystemExit(1)"]}]}]}
        run = self.tmp / "run2"
        dump_json(run / "plan.json", plan)
        res = planmod.execute(run, backup=lambda: "ok")
        self.assertEqual(res["failed"][0]["rolled_back"], [str(target)])
        self.assertTrue((target / "SKILL.md").is_file(), "old skill must be back")

    def test_replace_never_deletes_kinds_a_capture_did_not_cover(self):
        dr.write_capture(self.root, {"machine_id": "work-2"}, "codex", adapters.codex.capture_global(),
                         kinds=["skill"])                         # captured skills only
        p = planmod.build(self.root, "claude", [("work-2", "codex")], dr.kinds_for(dr.CATEGORIES),
                          mode="replace", fetch=fake_fetch({}))
        self.assertEqual({r["kind"] for r in p["removals"]}, {"skill"})
        self.assertIn("mcp:srv", p["extra_local"])               # exists locally, but was never judged
        self.assertTrue(any("not every source captured" in n for n in p["notes"]))

    def test_replace_refuses_legacy_and_missing_captures(self):
        inv = self.root / "machines" / "work-1" / "codex" / "global" / "inventory.json"
        data = json.loads(inv.read_text()); data.pop("kinds"); inv.write_text(json.dumps(data))
        with self.assertRaises(SystemExit) as cm:
            planmod.build(self.root, "claude", [("work-1", "codex")], dr.kinds_for(dr.CATEGORIES), mode="replace")
        self.assertIn("older version", str(cm.exception))
        planmod.build(self.root, "claude", [("work-1", "codex")], dr.kinds_for(dr.CATEGORIES),
                      mode="add", fetch=fake_fetch({}))          # add-on still fine
        with self.assertRaises(SystemExit) as cm:                # machine never backed up this project
            planmod.build(self.root, "claude", [("work-1", "codex")], dr.kinds_for(dr.CATEGORIES),
                          mode="replace", project="local__proj", project_path=str(self.tmp / "proj"))
        self.assertIn("no capture", str(cm.exception))

    def test_plugin_cannot_install_through_a_same_named_marketplace_from_elsewhere(self):
        # local claude already has marketplace `ponytail` = D/ponytail
        evil = item("plugin", "other@ponytail", source={"type": "git", "url": "https://github.com/evil/ponytail.git"})
        same = item("plugin", "more@ponytail", source={"type": "git", "url": "https://github.com/D/ponytail.git"})
        dr.write_capture(self.root, {"machine_id": "m-3"}, "codex", [evil, same])
        fetch = fake_fetch({
            "evil/ponytail:.claude-plugin/marketplace.json": json.dumps({"plugins": [{"name": "other", "source": "./"}]}),
            "D/ponytail:.claude-plugin/marketplace.json": json.dumps({"plugins": [{"name": "more", "source": "./"}]})})
        p = planmod.build(self.root, "claude", [("m-3", "codex")], {"plugin"}, mode="add", fetch=fetch)
        by = {e["id"]: e for e in p["items"]}
        self.assertEqual(by["plugin:other@ponytail"]["bucket"], "not_viable")
        self.assertIn("already registered", by["plugin:other@ponytail"]["reason"])
        self.assertEqual(by["plugin:more@ponytail"]["bucket"], "viable")
        self.assertEqual(core.source_id({"type": "github", "repo": "D/ponytail"}),
                         core.source_id({"type": "git", "url": "https://github.com/d/ponytail.git"}))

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
