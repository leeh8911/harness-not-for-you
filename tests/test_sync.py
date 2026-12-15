import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SYNC_SCRIPT = REPO_ROOT / "scripts" / "sync.py"
VERIFY_SCRIPT = REPO_ROOT / "scripts" / "verify.py"


class TestSync(unittest.TestCase):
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
            self.assertTrue(any(e.get("path") == "~/.agents/skills" for e in ag_skills["entries"]))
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
