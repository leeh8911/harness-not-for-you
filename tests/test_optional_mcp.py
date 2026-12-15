import json
import os
import pathlib
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import optional_mcp  # noqa: E402
import sync  # noqa: E402

SYNC = REPO_ROOT / "scripts" / "sync.py"
OPT = REPO_ROOT / "scripts" / "optional_mcp.py"
NAME = "context-mode"


def run(script, *args):
    return subprocess.run([sys.executable, "-B", str(script), *args], capture_output=True, text=True, check=False)


def seeded_home(td):
    home = pathlib.Path(td)
    (home / ".codex").mkdir(parents=True)
    (home / ".claude.json").write_text(json.dumps({"userID": "keep-me", "mcpServers": {"mine": {"command": "x"}}}))
    (home / ".codex" / "config.toml").write_text("[tui]\ntheme = 'dark'\n", encoding="utf-8")
    proc = run(SYNC, "--apply", "--local-only", "--home", td)
    assert proc.returncode == 0, proc.stderr
    return home


def claude_entry(home):
    return json.loads((home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"].get(NAME)


class TestRegistryContract(unittest.TestCase):
    def test_context_mode_is_opt_in_pinned_and_mcp_only(self):
        spec = json.loads((REPO_ROOT / "mcp" / "registry.json").read_text(encoding="utf-8"))["servers"][NAME]
        self.assertTrue(spec["opt_in"])
        self.assertFalse(spec["enabled"])
        self.assertEqual(set(spec["targets"]), {"claude", "codex", "gemini"})
        self.assertRegex(" ".join(spec["args"]), r"context-mode@\d+\.\d+\.\d+")
        self.assertEqual(spec["args"][-1], "server")
        self.assertTrue({"setup", "hook", "upgrade"}.isdisjoint(spec["args"]))
        hooks = (REPO_ROOT / "hooks" / "manifests" / "hooks.registry.json").read_text(encoding="utf-8")
        self.assertNotIn(NAME, hooks)

    def test_launch_wraps_npx_only_on_windows_and_adds_agent_id(self):
        spec = json.loads((REPO_ROOT / "mcp" / "registry.json").read_text(encoding="utf-8"))["servers"][NAME]
        with mock.patch.object(sync.sys, "platform", "linux"):
            cmd, args = sync._launch(spec, "claude")
            self.assertEqual(cmd, "npx")
            self.assertEqual(args[-2:], ["--agent", "claude-code"])
        with mock.patch.object(sync.sys, "platform", "win32"):
            cmd, args = sync._launch(spec, "codex")
            self.assertEqual((cmd, args[:2]), ("cmd", ["/c", "npx"]))
            self.assertEqual(args[-2:], ["--agent", "codex"])


class TestEnableDisable(unittest.TestCase):
    def test_default_sync_does_not_register_it(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            self.assertIsNone(claude_entry(home))
            self.assertNotIn(NAME, (home / ".codex" / "config.toml").read_text(encoding="utf-8"))
            self.assertNotIn(NAME, (home / ".gemini" / "settings.json").read_text(encoding="utf-8"))

    def test_dry_run_writes_nothing_and_apply_registers_without_hooks(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file() and ".agent-harness-backups" not in p.parts}
            preview = run(OPT, "enable", NAME, "--home", td)
            self.assertEqual(preview.returncode, 0, preview.stderr)
            self.assertIn("DRY-RUN", preview.stdout)
            self.assertEqual(before, {p: p.read_bytes() for p in before})

            applied = run(OPT, "enable", NAME, "--home", td, "--apply")
            self.assertEqual(applied.returncode, 0, applied.stderr)
            entry = claude_entry(home)
            self.assertIn("context-mode@", " ".join(entry["args"]))
            self.assertEqual(entry["args"][-2:], ["--agent", "claude-code"])
            self.assertEqual(json.loads((home / ".claude.json").read_text())["mcpServers"]["mine"], {"command": "x"})
            toml = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
            self.assertIn("[tui]", toml)
            self.assertIn(f"[mcp_servers.{NAME}]", toml)
            self.assertIn("startup_timeout_sec = 60", toml)
            self.assertIn(NAME, (home / ".gemini" / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(optional_mcp.hook_references(home, NAME), [])
            self.assertEqual(run(SYNC, "--check", "--home", td).returncode, 0)
            # A later full sync (auto-sync path) keeps the opt-in entry.
            self.assertEqual(run(SYNC, "--apply", "--local-only", "--home", td).returncode, 0)
            self.assertIsNotNone(claude_entry(home))
            self.assertEqual(run(OPT, "verify", NAME, "--home", td, "--no-handshake").returncode, 0)

    def test_disable_removes_only_managed_entries(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            run(OPT, "enable", NAME, "--home", td, "--apply")
            self.assertEqual(run(OPT, "disable", NAME, "--home", td, "--apply").returncode, 0)
            self.assertIsNone(claude_entry(home))
            self.assertNotIn(NAME, (home / ".codex" / "config.toml").read_text(encoding="utf-8"))
            self.assertNotIn(NAME, (home / ".gemini" / "settings.json").read_text(encoding="utf-8"))
            self.assertIn("context7", (home / ".codex" / "config.toml").read_text(encoding="utf-8"))
            self.assertEqual(run(SYNC, "--check", "--home", td).returncode, 0)

    def test_users_own_entries_are_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            cfg = json.loads((home / ".claude.json").read_text())
            cfg["mcpServers"][NAME] = {"command": "node", "args": ["my-own-server.mjs"]}
            (home / ".claude.json").write_text(json.dumps(cfg))
            with (home / ".codex" / "config.toml").open("a", encoding="utf-8") as fh:
                fh.write(f'\n[mcp_servers.{NAME}]\ncommand = "node"\nargs = ["mine.mjs"]\n')
            enabled = run(OPT, "enable", NAME, "--home", td, "--apply")
            self.assertIn("[skip]", enabled.stdout)
            self.assertEqual(claude_entry(home), {"command": "node", "args": ["my-own-server.mjs"]})
            toml = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
            self.assertEqual(toml.count(f"[mcp_servers.{NAME}]"), 1)
            self.assertIn("mine.mjs", toml)
            run(OPT, "disable", NAME, "--home", td, "--apply")
            self.assertEqual(claude_entry(home), {"command": "node", "args": ["my-own-server.mjs"]})
            self.assertIn("mine.mjs", (home / ".codex" / "config.toml").read_text(encoding="utf-8"))

    def test_requires_installed_harness_state(self):
        with tempfile.TemporaryDirectory() as td:
            proc = run(OPT, "enable", NAME, "--home", td, "--apply")
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(list(pathlib.Path(td).iterdir()), [])

    def test_unknown_server_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(run(OPT, "enable", "context7", "--home", td).returncode, 2)


FAKE_SERVER = textwrap.dedent('''
    import json, sys
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        if msg["method"] == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "fake", "version": "1"}}
        else:
            result = {"tools": [{"name": n} for n in ("ctx_execute", "ctx_index", "ctx_search")]}
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
''')


class TestHandshake(unittest.TestCase):
    def test_handshake_lists_tools_from_stdio_server(self):
        with tempfile.TemporaryDirectory() as td:
            script = pathlib.Path(td) / "fake.py"
            script.write_text(FAKE_SERVER, encoding="utf-8")
            res = optional_mcp.handshake(sys.executable, [str(script)], dict(os.environ), td, timeout=20)
            self.assertEqual(res["server"]["name"], "fake")
            self.assertEqual(res["tools"], ["ctx_execute", "ctx_index", "ctx_search"])

    def test_handshake_times_out_on_silent_server(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(TimeoutError):
                optional_mcp.handshake(sys.executable, ["-c", "import time; time.sleep(30)"], dict(os.environ), td, timeout=1)

    @unittest.skipUnless(os.environ.get("HARNESS_LIVE_CONTEXT_MODE") == "1", "set HARNESS_LIVE_CONTEXT_MODE=1 for the real npm package")
    def test_live_package_handshake(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            run(OPT, "enable", NAME, "--home", td, "--apply")
            proc = run(OPT, "verify", NAME, "--home", td)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
