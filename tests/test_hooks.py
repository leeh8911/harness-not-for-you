import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOKS_DIR = REPO_ROOT / "hooks" / "core"


def run_hook(script: str, agent: str, event: str, payload: dict) -> tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, "-B", str(HOOKS_DIR / script), "--agent", agent, "--event", event],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


class TestHooks(unittest.TestCase):
    def test_secret_guard_blocks_claude_and_antigravity(self) -> None:
        secret_sample = "glpat-" + "AbCdEf1234567890XYZ"
        rc, out, _ = run_hook(
            "secret_guard.py",
            "claude",
            "PreToolUse",
            {"tool_name": "Write", "tool_input": {"content": f"token={secret_sample}"}},
        )
        self.assertEqual(rc, 2)
        self.assertIn("secret-guard", out)

        rc_ag, out_ag, _ = run_hook(
            "secret_guard.py",
            "antigravity",
            "PreToolUse",
            {"toolCall": {"name": "write_file", "args": {"Content": f"token={secret_sample}"}}},
        )
        self.assertEqual(rc_ag, 0)
        self.assertEqual(json.loads(out_ag)["decision"], "deny")

    def test_secret_guard_allows_env_placeholder_and_reads(self) -> None:
        rc, _, _ = run_hook(
            "secret_guard.py",
            "claude",
            "PreToolUse",
            {"tool_name": "Write", "tool_input": {"content": "password = ${DEPLOY_PASSWORD}"}},
        )
        self.assertEqual(rc, 0)

        rc_read, _, _ = run_hook(
            "secret_guard.py",
            "antigravity",
            "PreToolUse",
            {"toolCall": {"name": "read_file", "args": {"Path": "/tmp/foo"}}},
        )
        self.assertEqual(rc_read, 0)

    def test_risky_ops_guard_blocks_network_and_rm_rf_but_allows_tests(self) -> None:
        rc, out, _ = run_hook(
            "risky_ops_guard.py",
            "codex",
            "PreToolUse",
            {"tool_name": "exec", "tool_input": {"command": "nmcli con up direct-wifi"}},
        )
        self.assertEqual(rc, 2)
        self.assertIn("Network interface/route mutation", out)

        rc_ag, out_ag, _ = run_hook(
            "risky_ops_guard.py",
            "antigravity",
            "PreToolUse",
            {"toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf build install log"}}},
        )
        self.assertEqual(rc_ag, 0)
        self.assertEqual(json.loads(out_ag)["decision"], "ask")

        rc_ok, _, _ = run_hook(
            "risky_ops_guard.py",
            "codex",
            "PreToolUse",
            {"tool_name": "exec", "tool_input": {"command": "pytest tests/ -q"}},
        )
        self.assertEqual(rc_ok, 0)

    def test_constraint_diff_gate_detects_new_clamp_and_respects_loop_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(["git", "init"], cwd=td, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=td, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=td, check=True)
            src = pathlib.Path(td) / "controller.cpp"
            src.write_text("double v = x;\n", encoding="utf-8")
            subprocess.run(["git", "add", "controller.cpp"], cwd=td, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=td, check=True, capture_output=True)

            # Introduce an unverified clamp in working tree diff
            src.write_text("double v = std::clamp(x, 0.0, 0.5);\n", encoding="utf-8")

            rc, out, _ = run_hook("constraint_diff_gate.py", "claude", "Stop", {"cwd": td})
            self.assertEqual(rc, 2)
            self.assertIn("constraint-diff-gate", out)

            # Loop guard prevents infinite Stop loop
            rc_loop, _, _ = run_hook(
                "constraint_diff_gate.py",
                "claude",
                "Stop",
                {"cwd": td, "stop_hook_active": True},
            )
            self.assertEqual(rc_loop, 0)

            rc_ag, out_ag, _ = run_hook(
                "constraint_diff_gate.py",
                "antigravity",
                "Stop",
                {"cwd": td, "continuationActive": False},
            )
            self.assertEqual(rc_ag, 0)
            self.assertEqual(json.loads(out_ag)["decision"], "continue")


if __name__ == "__main__":
    unittest.main()
