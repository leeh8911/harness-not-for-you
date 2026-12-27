import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SYNC_SCRIPT = REPO_ROOT / "scripts" / "sync.py"
VERIFY_SCRIPT = REPO_ROOT / "scripts" / "verify.py"
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import sync  # noqa: E402


class TestSkillUpgrade(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name).resolve()
        self.state = self.home / ".agent-harness/state.json"
        self.state.parent.mkdir()
        self.legacy = {"agents": "all", "components": "all", "synced_version": "0.7.2"}
        self.state.write_text(json.dumps(self.legacy))
        self.src = REPO_ROOT / "skills/autonomous-dev"
        self.codex = self.home / ".codex/skills/autonomous-dev"
        self.gemini = self.home / ".gemini/skills/autonomous-dev"

    def apply(self, *extra):
        return subprocess.run([sys.executable, "-B", str(SYNC_SCRIPT), "--apply", "--home", str(self.home), *extra],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout

    def test_previous_git_tree_matches_only_complete_unedited_mirrors(self):
        repo = self.home / "source"
        skill = repo / "skills/autonomous-dev"
        (skill / "references").mkdir(parents=True)
        (skill / "SKILL.md").write_bytes(b"previous skill\n")
        (skill / "references/example").write_bytes(b"old\n")
        for args in (["init"], ["add", "."], ["-c", "user.name=Test", "-c", "user.email=test@example.com",
                                                 "commit", "-m", "release"]):
            subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True)
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
        self.state.write_text(json.dumps({**self.legacy, "synced_version": "0.7.1", "synced_sha": sha}))
        for dest in (self.codex, self.gemini):
            shutil.copytree(skill, dest)
        (skill / "SKILL.md").write_bytes(b"new\n")
        (skill / "references/example").write_bytes(b"updated\n")
        (self.gemini / "SKILL.md").write_bytes(b"new\n")
        with mock.patch.object(sync, "REPO_ROOT", repo):
            planner = sync.SyncPlanner(home=self.home, apply=True, backup=False, show_diff=False, python_bin=sys.executable)
            sync.sync_skills(planner, {"codex", "gemini"})
        self.assertFalse(self.codex.exists())
        backup = planner.backup_root / self.codex.relative_to(self.home)
        self.assertEqual((backup / "SKILL.md").read_bytes(), b"previous skill\n")
        self.assertTrue((self.gemini / "SKILL.md").exists())
        self.assertTrue(any("[kept]" in line and str(self.gemini) in line and "local changes" in line
                            for line in planner.actions))

    def test_rollback_recreates_mirrors_without_clearing_layout_flag(self):
        for _ in range(2):
            shutil.copytree(self.src, self.codex)
            shutil.copytree(self.src, self.gemini)
            self.apply()
            self.assertFalse(self.codex.exists())
            self.assertFalse(self.gemini.exists())
            recorded = json.loads(self.state.read_text(encoding="utf-8"))
            self.assertEqual(recorded["skill_layout"], "shared")
            self.state.write_text(json.dumps({**recorded, **self.legacy}))

    def test_partial_migration_never_retires_new_local_copy(self):
        shutil.copytree(self.src, self.codex)
        shutil.copytree(self.src, self.gemini)
        self.apply("--only", "skills", "--agents", "codex")
        self.assertFalse(self.codex.exists())
        self.assertTrue(self.gemini.exists())
        shutil.copytree(self.src, self.codex)
        self.apply()
        self.assertTrue(self.codex.exists())
        self.assertFalse(self.gemini.exists())

    def test_partial_migration_recovers_reinstalled_legacy_catalog(self):
        src = REPO_ROOT / "skills"
        for dest in (self.codex.parent, self.gemini.parent):
            shutil.copytree(src, dest)
        partial = ("--only", "skills", "--agents", "codex")
        self.apply(*partial)
        self.assertFalse(self.codex.exists())
        marker = self.state.read_bytes()
        # 0.7.2 restores every mirror without changing the already-current release record.
        shutil.copytree(src, self.codex.parent, dirs_exist_ok=True)
        (self.codex / "notes.md").write_text("keep")
        self.assertEqual(self.state.read_bytes(), marker)
        result = self.apply(*partial)
        self.assertIn("[remove] skill:codex/storage-policy", result)
        self.assertIn("[kept]", result)
        self.assertEqual((self.codex / "notes.md").read_text(), "keep")
        self.assertTrue(self.gemini.exists())
        self.assertFalse((self.codex.parent / "storage-policy").exists())
        # A subsequent identical local copy is not a fresh legacy installation.
        shutil.copytree(src / "storage-policy", self.codex.parent / "storage-policy")
        self.apply()
        self.assertTrue((self.codex.parent / "storage-policy/SKILL.md").exists())
        self.assertFalse(self.gemini.exists())

    def test_full_sync_rechecks_both_partially_migrated_agents_after_rollback(self):
        src = REPO_ROOT / "skills"
        self.apply("--only", "skills", "--agents", "codex,gemini")
        for dest in (self.codex.parent, self.gemini.parent):
            shutil.copytree(src, dest)
        self.apply()
        self.assertFalse(self.codex.exists())
        self.assertFalse(self.gemini.exists())
        self.assertTrue((self.home / ".agents/skills/autonomous-dev/SKILL.md").is_file())

    def test_shared_root_alias_never_deletes_live_skill(self):
        shutil.copytree(self.src, self.codex)
        shared = self.home / ".agents/skills"
        shared.parent.mkdir()
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(shared), str(self.codex.parent)],
                           capture_output=True, check=True)
            self.addCleanup(shared.rmdir)
        else:
            shared.symlink_to(self.codex.parent, target_is_directory=True)
        result = self.apply("--agents", "codex", "--only", "skills")
        self.assertIn("[kept]", result)
        self.assertTrue((shared / "autonomous-dev/SKILL.md").is_file())
        self.assertEqual((self.codex / "SKILL.md").read_bytes(), (self.src / "SKILL.md").read_bytes())

    def test_normalize_relative_and_absolute_shared_path_aliases(self):
        settings = self.home / ".gemini/config/skills.json"
        settings.parent.mkdir(parents=True)
        target = self.home / ".agents/skills"
        entries = [{"path": s} for s in ("~/.agents/skills/", ".agents/skills", r"~\.agents\skills",
                                         r".agents\skills", target.as_posix() + "/")]
        other = {"path": "/opt/other/.agents/skills", "custom": True}
        settings.write_text(json.dumps({"entries": [other, *entries]}))
        self.apply("--agents", "antigravity", "--only", "skills")
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8"))["entries"], [other, {"path": str(target)}])


class TestSync(unittest.TestCase):
    def test_changed_matcher_reserves_other_guard_and_keeps_user_slot(self):
        def guard(matcher):
            return {"matcher": matcher, "hooks": [{"command": "python .agent-harness/hooks/risky_ops_guard.py"}]}

        user = {"hooks": [{"command": "echo mine"}]}
        existing = [guard("old"), user, guard("unchanged")]
        generated = [guard("unchanged"), guard("new")]
        self.assertEqual(sync._merge_codex_hooks(existing, generated), [guard("new"), user, guard("unchanged")])

    def test_retire_only_unedited_legacy_mirrors_and_back_up(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            cmd = [sys.executable, "-B", str(SYNC_SCRIPT), "--home", td]
            state = home / ".agent-harness/state.json"
            state.parent.mkdir()
            state.write_text(json.dumps({"agents": "all", "components": "all", "synced_version": "0.7.2"}))
            src = REPO_ROOT / "skills"
            codex = home / ".codex/skills"
            gemini = home / ".gemini/skills"
            for root in (codex, gemini):
                for name in ("fluent-korean", "storage-policy"):
                    shutil.copytree(src / name, root / name)
            (codex / "storage-policy/SKILL.md").write_text("local edits")
            (gemini / "storage-policy/notes").write_text("local notes")
            for name in (".system", "mine"):
                shutil.copytree(src / "fluent-korean", codex / name)
            preview = subprocess.run([*cmd, "--dry-run"], capture_output=True, check=True)
            self.assertEqual(preview.stdout.count(b"[remove]"), 2)
            self.assertTrue((codex / "fluent-korean").is_dir())
            subprocess.run([*cmd, "--apply", "--backup"], capture_output=True, check=True)
            for root in (codex, gemini):
                self.assertFalse((root / "fluent-korean").exists())
                path = root.relative_to(home) / "fluent-korean/SKILL.md"
                self.assertTrue(list((home / ".agent-harness-backups").glob(f"*/{path.as_posix()}")))
            for name in (".system", "mine"):
                self.assertTrue((codex / name / "SKILL.md").exists())
            self.assertEqual((codex / "storage-policy/SKILL.md").read_text(), "local edits")
            self.assertEqual((gemini / "storage-policy/notes").read_text(), "local notes")
            for dest in (".agents", ".claude"):
                self.assertTrue((home / dest / "skills/fluent-korean/SKILL.md").exists())
            # A matching local copy created after migration belongs to the user.
            shutil.copytree(src / "fluent-korean", codex / "fluent-korean")
            subprocess.run([*cmd, "--check"], capture_output=True, check=True)

    def test_hook_migration_and_path_upgrade_preserve_user_entries(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            cmd = [sys.executable, "-B", str(SYNC_SCRIPT), "--home", td, "--apply"]
            subprocess.run(cmd, capture_output=True, check=True)
            codex = home / ".codex/hooks.json"
            gemini = home / ".gemini/settings.json"
            skills = home / ".gemini/config/skills.json"
            custom = {"hooks": [{"type": "command", "command": "echo custom"}]}
            data = json.loads(codex.read_text(encoding="utf-8"))
            groups = data["hooks"]["PreToolUse"]
            new = groups.pop(2)
            groups.insert(2, custom)
            groups.reverse()
            codex.write_text(json.dumps(data))
            old = {"hooks": [{"command": "python .agent-harness/hooks/constraint_diff_gate.py --event Stop"}]}
            gemini.write_text(json.dumps({"hooks": {"Stop": [old, custom]}}))
            target = {"path": str(home / ".agents/skills")}
            other = {"path": "/custom"}
            skills.write_text(json.dumps({"entries": [other, {"path": "~/.agents/skills"}, target]}))
            subprocess.run(cmd, capture_output=True, check=True)
            self.assertEqual(json.loads(codex.read_text(encoding="utf-8"))["hooks"]["PreToolUse"], groups + [new])
            hooks = json.loads(gemini.read_text(encoding="utf-8"))["hooks"]
            self.assertEqual(hooks["Stop"], [custom])
            self.assertIn("--event AfterAgent", hooks["AfterAgent"][0]["hooks"][0]["command"])
            self.assertEqual(json.loads(skills.read_text(encoding="utf-8"))["entries"], [other, target])

    def test_partial_sync_preserves_full_scope_and_unmanaged_files(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            cmd = [sys.executable, "-B", str(SYNC_SCRIPT), "--home", td]
            subprocess.run([*cmd, "--apply"], capture_output=True, check=True)
            state = home / ".agent-harness/state.json"
            before = state.read_bytes()
            skill = home / ".agents/skills/autonomous-dev/SKILL.md"
            local = skill.with_name("notes.md")
            local.write_text("user notes")
            skill.write_text("stale")
            stale = subprocess.run([*cmd, "--check"], capture_output=True, text=True)
            self.assertNotEqual(stale.returncode, 0)
            self.assertIn("skill:shared/autonomous-dev", stale.stderr)
            subprocess.run([*cmd, "--apply", "--only", "skills", "--backup"], capture_output=True, check=True)
            self.assertEqual(before, state.read_bytes())
            self.assertEqual(local.read_text(), "user notes")
            subprocess.run([*cmd, "--check"], capture_output=True, check=True)

    def test_json_format_is_preserved_and_config_values_do_not_leak_in_diff(self):
        with tempfile.TemporaryDirectory() as td:
            config = pathlib.Path(td) / ".claude.json"
            config.write_text('{"localData":"PRIVATE_VALUE"}')
            cmd = [sys.executable, "-B", str(SYNC_SCRIPT), "--home", td]
            preview = subprocess.run([*cmd, "--dry-run", "--diff"], capture_output=True, text=True, check=True)
            self.assertNotIn("PRIVATE_VALUE", preview.stdout)
            subprocess.run([*cmd, "--apply"], capture_output=True, check=True)
            compact = json.dumps(json.loads(config.read_text(encoding="utf-8")))
            config.write_text(compact)
            subprocess.run([*cmd, "--check"], capture_output=True, check=True)
            self.assertEqual(compact, config.read_text())

    def test_dry_run_does_not_write_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            proc = subprocess.run(
                [sys.executable, str(SYNC_SCRIPT), "--dry-run", "--home", str(home)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("DRY-RUN", proc.stdout)
            self.assertEqual(list(home.iterdir()), [])

    def test_apply_preserves_existing_user_content_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)

            # Pre-seed existing local files to verify non-destructive merge
            (home / ".claude").mkdir(parents=True)
            (home / ".claude" / "CLAUDE.md").write_text("# My Local Note\nKeep me.\n", encoding="utf-8")
            (home / ".claude" / "settings.json").write_text(
                json.dumps({"autoUpdatesChannel": "latest", "deniedMcpServers": [{"serverName": "foo"}]}),
                encoding="utf-8",
            )
            (home / ".claude.json").write_text(json.dumps({"userID": "keep-me"}), encoding="utf-8")

            (home / ".codex").mkdir(parents=True)
            (home / ".codex" / "config.toml").write_text("[tui]\ntheme = 'dark'\n", encoding="utf-8")
            (home / ".codex" / "hooks.json").write_text(
                json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo custom"}]}]}}),
                encoding="utf-8",
            )

            # First apply with backup
            proc1 = subprocess.run(
                [sys.executable, str(SYNC_SCRIPT), "--apply", "--backup", "--home", str(home)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc1.returncode, 0, proc1.stderr)

            # Verify existing user content preserved
            claude_md = (home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
            self.assertIn("# My Local Note", claude_md)
            self.assertIn("BEGIN AGENT-HARNESS MANAGED", claude_md)
            self.assertIn("Agent Overlay: Claude Code", claude_md)

            claude_settings = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(claude_settings["autoUpdatesChannel"], "latest")
            self.assertIn("PreToolUse", claude_settings["hooks"])

            claude_json = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
            self.assertEqual(claude_json["userID"], "keep-me")
            self.assertIn("context7", claude_json["mcpServers"])

            codex_toml = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
            self.assertIn("[tui]", codex_toml)
            self.assertIn("[mcp_servers.context7]", codex_toml)

            codex_hooks = json.loads((home / ".codex" / "hooks.json").read_text(encoding="utf-8"))
            stop_cmds = [h["command"] for g in codex_hooks["hooks"]["Stop"] for h in g["hooks"]]
            self.assertIn("echo custom", stop_cmds)
            self.assertTrue(any("constraint_diff_gate.py" in c for c in stop_cmds))

            # Verify Antigravity skills.json & hooks.json & workflows
            ag_skills = json.loads((home / ".gemini" / "config" / "skills.json").read_text(encoding="utf-8"))
            self.assertEqual(ag_skills["entries"], [{"path": str(home / ".agents/skills")}])
            for name in (".codex", ".gemini"):
                self.assertFalse((home / name / "skills/autonomous-dev").exists())
            self.assertTrue((home / ".t3" / "workflows" / "autonomous-dev.ts").exists())
            self.assertTrue((home / ".t3" / "workflows" / "cross-review.ts").exists())
            self.assertTrue((home / ".t3" / "workflows" / "root-cause-fix.ts").exists())

            # Run verify.py --installed against the temp HOME
            vproc = subprocess.run(
                [sys.executable, str(VERIFY_SCRIPT), "--installed", "--home", str(home)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(vproc.returncode, 0, vproc.stdout + vproc.stderr)

            # Second apply must be completely idempotent (no [create]/[update])
            proc2 = subprocess.run(
                [sys.executable, str(SYNC_SCRIPT), "--apply", "--home", str(home)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc2.returncode, 0, proc2.stderr)
            self.assertNotIn("[create]", proc2.stdout)
            self.assertNotIn("[update]", proc2.stdout)


if __name__ == "__main__":
    unittest.main()
