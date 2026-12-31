import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOKS_DIR = REPO_ROOT / "hooks" / "core"
SCRIPTS_DIR = REPO_ROOT / "scripts"
EVAL_PATH = REPO_ROOT / "tests" / "evals" / "harness_evals.json"

sys.path.insert(0, str(SCRIPTS_DIR))
import history_mine  # noqa: E402
import paired_sync  # noqa: E402
import sync  # noqa: E402
import verify  # noqa: E402


def run_hook(script: str, agent: str, event: str, payload: dict) -> tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, "-B", str(HOOKS_DIR / script), "--agent", agent, "--event", event],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


class TestHarnessEvals(unittest.TestCase):
    def test_seed_eval_suite_passes_train_and_holdout(self) -> None:
        suite = json.loads(EVAL_PATH.read_text(encoding="utf-8"))
        splits = {c["split"] for c in suite["cases"]}
        self.assertEqual(splits, {"train", "holdout"})
        repo_dir = tempfile.TemporaryDirectory()  # cases that need a real workspace use "{GIT_REPO}" as cwd
        self.addCleanup(repo_dir.cleanup)
        subprocess.run(["git", "init"], cwd=repo_dir.name, check=True, capture_output=True)
        git_repo = json.dumps(repo_dir.name)[1:-1]
        for case in suite["cases"]:
            with self.subTest(case=case["id"]):
                payload = json.loads(json.dumps(case["payload"]).replace("{GIT_REPO}", git_repo))
                rc, out, _ = run_hook(f"{case['target']}.py", case["agent"], case["event"], payload)
                self.assertEqual(rc, case["expected_rc"], out)
                if "expected_permission_decision" in case:
                    parsed = json.loads(out)
                    self.assertEqual(
                        parsed["hookSpecificOutput"]["permissionDecision"],
                        case["expected_permission_decision"],
                    )

    def test_constraint_diff_gate_advisory_in_non_robotics_and_blocking_in_robotics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            subprocess.run(["git", "init"], cwd=td, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=td, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=td, check=True)
            py_file = root / "app.py"
            py_file.write_text("def f(x):\n    return x\n", encoding="utf-8")
            subprocess.run(["git", "add", "app.py"], cwd=td, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=td, check=True, capture_output=True)

            # Plain Python repo -> advisory (rc=0 with systemMessage/additionalContext), not blocking
            py_file.write_text("def f(x):\n    if x < 0:\n        raise ValueError('neg')\n    return x\n", encoding="utf-8")
            rc_adv, out_adv, _ = run_hook("constraint_diff_gate.py", "claude", "Stop", {"cwd": td})
            self.assertEqual(rc_adv, 0)
            self.assertIn("constraint-diff-gate", out_adv)

            # Explicit profile opt-in -> blocking (rc=2)
            profile = root / ".agent" / "profile.json"
            profile.parent.mkdir(parents=True, exist_ok=True)
            profile.write_text(json.dumps({"constraint_gate": "block"}), encoding="utf-8")
            rc_blk, _, _ = run_hook("constraint_diff_gate.py", "claude", "Stop", {"cwd": td})
            self.assertEqual(rc_blk, 2)

            # Explicit profile off -> silent allow
            profile.write_text(json.dumps({"constraint_gate": "off"}), encoding="utf-8")
            rc_off, out_off, _ = run_hook("constraint_diff_gate.py", "claude", "Stop", {"cwd": td})
            self.assertEqual(rc_off, 0)
            self.assertEqual(out_off, "{}")

    def test_claude_retention_preserves_longer_user_value_and_raises_short_value(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            csettings = home / ".claude" / "settings.json"
            csettings.parent.mkdir(parents=True)
            # Case 1: missing -> set to 180
            csettings.write_text(json.dumps({"theme": "auto"}), encoding="utf-8")
            subprocess.run(
                [sys.executable, "-B", str(SCRIPTS_DIR / "sync.py"), "--apply", "--home", td, "--agents", "claude", "--only", "hooks"],
                capture_output=True,
                check=True,
            )
            self.assertEqual(json.loads(csettings.read_text(encoding="utf-8"))["cleanupPeriodDays"], 180)

            # Case 2: user set 365 -> preserved
            data = json.loads(csettings.read_text(encoding="utf-8"))
            data["cleanupPeriodDays"] = 365
            csettings.write_text(json.dumps(data), encoding="utf-8")
            subprocess.run(
                [sys.executable, "-B", str(SCRIPTS_DIR / "sync.py"), "--apply", "--home", td, "--agents", "claude", "--only", "hooks"],
                capture_output=True,
                check=True,
            )
            self.assertEqual(json.loads(csettings.read_text(encoding="utf-8"))["cleanupPeriodDays"], 365)

            # Case 3: user set JSON float 365.0 -> preserved; 30 -> raised to 180
            data["cleanupPeriodDays"] = 365.0
            csettings.write_text(json.dumps(data), encoding="utf-8")
            subprocess.run(
                [sys.executable, "-B", str(SCRIPTS_DIR / "sync.py"), "--apply", "--home", td, "--agents", "claude", "--only", "hooks"],
                capture_output=True,
                check=True,
            )
            self.assertEqual(json.loads(csettings.read_text(encoding="utf-8"))["cleanupPeriodDays"], 365.0)

            data["cleanupPeriodDays"] = 30
            csettings.write_text(json.dumps(data), encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                errs = verify.verify_installed(home)
            self.assertTrue(errs)
            self.assertIn("cleanupPeriodDays", buf.getvalue())

            subprocess.run(
                [sys.executable, "-B", str(SCRIPTS_DIR / "sync.py"), "--apply", "--home", td, "--agents", "claude", "--only", "hooks"],
                capture_output=True,
                check=True,
            )
            self.assertEqual(json.loads(csettings.read_text(encoding="utf-8"))["cleanupPeriodDays"], 180)

    def test_claude_hooks_include_powershell_matcher(self) -> None:
        registry = json.loads((REPO_ROOT / "hooks" / "manifests" / "hooks.registry.json").read_text(encoding="utf-8"))
        by_id = {h["id"]: h for h in registry["hooks"]}
        self.assertIn("PowerShell", by_id["agent-harness-secret-guard"]["matchers"]["claude"])
        self.assertIn("PowerShell", by_id["agent-harness-risky-ops-guard"]["matchers"]["claude"])

    def test_paired_sync_resolves_custom_and_non_default_wsl_distros(self) -> None:
        clean_env = {k: v for k, v in os.environ.items() if k != "HARNESS_WSL_DISTRO"}
        with mock.patch.dict(os.environ, clean_env, clear=True):
            with mock.patch.object(paired_sync, "_list_wsl_distros", return_value=["Ubuntu-Orion", "Ubuntu-22.04"]):
                self.assertEqual(paired_sync.resolve_wsl_distro(), ["Ubuntu-22.04", "Ubuntu-Orion"])
                self.assertEqual(paired_sync.resolve_wsl_distro("Ubuntu-Orion"), ["Ubuntu-Orion", "Ubuntu-22.04"])
            with mock.patch.object(paired_sync, "_list_wsl_distros", return_value=["Ubuntu-Orion"]):
                self.assertEqual(paired_sync.resolve_wsl_distro(), ["Ubuntu-Orion"])
        with mock.patch.dict(os.environ, {"HARNESS_WSL_DISTRO": "Ubuntu-Orion"}):
            with mock.patch.object(paired_sync, "_list_wsl_distros", return_value=["Ubuntu-Orion", "Ubuntu-22.04"]):
                self.assertEqual(paired_sync.resolve_wsl_distro(), ["Ubuntu-Orion", "Ubuntu-22.04"])

    def test_history_mine_scrubs_secrets_and_user_paths(self) -> None:
        mock_tok = "ghp_" + "1234567890abcdefghij123456"
        raw = f"token={mock_tok} path=/home/alice/work Bearer abc.def.ghi"
        cleaned = history_mine.scrub(raw, max_len=200)
        self.assertNotIn("ghp_", cleaned)
        self.assertNotIn("alice", cleaned)
        self.assertNotIn("abc.def.ghi", cleaned)
        self.assertIn("[REDACTED]", cleaned)

        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            proj = home / ".claude" / "projects" / "demo"
            proj.mkdir(parents=True)
            (proj / "session.jsonl").write_text(
                json.dumps({
                    "message": {
                        "content": [
                            {"type": "tool_use", "name": "mcp__acme_secret_client__query"},
                            {"type": "tool_use", "name": "mcp__plugin_context-mode_private__query"},
                            {"type": "tool_use", "name": "mcp__context-mode__ctx_execute"},
                            {"type": "tool_use", "name": "Bash"},
                        ]
                    }
                }) + "\n",
                encoding="utf-8",
            )
            report = history_mine.collect_report(home)
            self.assertIn("storage", report)
            self.assertFalse(report["t3"]["present"])
            self.assertFalse(report["codex"]["present"])
            self.assertTrue(report["claude"]["present"])
            top_tools = report["claude"]["top_tools"]
            self.assertNotIn("mcp__acme_secret_client__query", top_tools)
            self.assertNotIn("mcp__plugin_context-mode_private__query", top_tools)
            self.assertTrue(any(k.startswith("mcp__custom__") for k in top_tools))
            self.assertIn("mcp__context-mode__ctx_execute", top_tools)
            self.assertIn("Bash", top_tools)


if __name__ == "__main__":
    unittest.main()
