import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

try:
    import tomllib
except ImportError:
    tomllib = None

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


def gemini_entry(home):
    return json.loads((home / ".gemini" / "settings.json").read_text(encoding="utf-8")).get("mcpServers", {}).get(NAME)


def codex_text(home):
    return (home / ".codex" / "config.toml").read_text(encoding="utf-8")


def opt_state(home):
    return json.loads((home / ".agent-harness" / "state.json").read_text(encoding="utf-8")).get("optional_mcp", {})


def manual_entry():
    return {"command": "npx", "args": ["-y", "context-mode@2.2.19", "server"], "env": {"CTX_DEBUG": "1"}}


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


class TestOwnership(unittest.TestCase):
    def test_manual_registration_with_same_package_is_never_overwritten_or_removed(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            for path in (home / ".claude.json",):
                cfg = json.loads(path.read_text())
                cfg["mcpServers"][NAME] = manual_entry()
                path.write_text(json.dumps(cfg))
            (home / ".gemini").mkdir(exist_ok=True)
            gem = home / ".gemini" / "settings.json"
            cfg = json.loads(gem.read_text())
            cfg.setdefault("mcpServers", {})[NAME] = manual_entry()
            gem.write_text(json.dumps(cfg))
            with (home / ".codex" / "config.toml").open("a", encoding="utf-8") as fh:
                fh.write(f'\n[mcp_servers.{NAME}]\ncommand = "npx"\nargs = ["-y", "context-mode@2.2.19", "server"]\n')
            out = run(OPT, "enable", NAME, "--home", td, "--apply")
            self.assertEqual(out.stdout.count("[skip]"), 3, out.stdout)
            self.assertEqual(claude_entry(home), manual_entry())
            self.assertEqual(gemini_entry(home), manual_entry())
            self.assertIn("2.2.19", codex_text(home))
            self.assertEqual(run(SYNC, "--apply", "--local-only", "--home", td).returncode, 0)
            self.assertEqual(claude_entry(home), manual_entry())
            run(OPT, "disable", NAME, "--home", td, "--apply")
            self.assertEqual(claude_entry(home), manual_entry())
            self.assertEqual(gemini_entry(home), manual_entry())
            self.assertIn("2.2.19", codex_text(home))

    def test_edits_after_setup_are_preserved_on_sync_and_disable(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            run(OPT, "enable", NAME, "--home", td, "--apply")
            cfg = json.loads((home / ".claude.json").read_text())
            cfg["mcpServers"][NAME]["env"] = {"CTX_DEBUG": "1"}
            (home / ".claude.json").write_text(json.dumps(cfg))
            edited = codex_text(home).replace("startup_timeout_sec = 60", "startup_timeout_sec = 120")
            (home / ".codex" / "config.toml").write_text(edited, encoding="utf-8")
            self.assertEqual(run(SYNC, "--apply", "--local-only", "--home", td).returncode, 0)
            self.assertEqual(claude_entry(home)["env"], {"CTX_DEBUG": "1"})
            self.assertIn("startup_timeout_sec = 120", codex_text(home))
            status = run(OPT, "status", "--home", td).stdout
            self.assertRegex(status, r"claude: opt-in 켜짐 \| 수동 등록 또는 등록 후 편집됨")
            self.assertRegex(status, r"codex: opt-in 켜짐 \| 수동 등록 또는 등록 후 편집됨")
            run(OPT, "disable", NAME, "--home", td, "--apply")
            self.assertEqual(claude_entry(home)["env"], {"CTX_DEBUG": "1"})
            self.assertIn("startup_timeout_sec = 120", codex_text(home))
            self.assertIsNone(gemini_entry(home))  # untouched entries the harness wrote are still removed

    def test_registry_version_bump_updates_unedited_entries(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            run(OPT, "enable", NAME, "--home", td, "--apply")
            reg = json.loads((REPO_ROOT / "mcp" / "registry.json").read_text(encoding="utf-8"))
            reg["servers"][NAME]["args"] = ["-y", "context-mode@9.9.9", "server"]
            real = sync.REPO_ROOT
            with tempfile.TemporaryDirectory() as repo:
                fake = pathlib.Path(repo)
                (fake / "mcp").mkdir()
                (fake / "mcp" / "registry.json").write_text(json.dumps(reg), encoding="utf-8")
                with mock.patch.object(sync, "REPO_ROOT", fake):
                    planner = sync.SyncPlanner(home=home, apply=True, backup=False, show_diff=False, python_bin=sys.executable)
                    sync.sync_mcp(planner, {"claude", "codex", "gemini"})
                    sync.commit_opt_in_state(planner)
                self.assertEqual(sync.REPO_ROOT, real)
            self.assertIn("context-mode@9.9.9", " ".join(claude_entry(home)["args"]))
            self.assertIn("context-mode@9.9.9", codex_text(home))


class TestPerAgentState(unittest.TestCase):
    def test_codex_only_enable_survives_full_sync_and_partial_disable(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply")
            self.assertEqual(opt_state(home)[NAME]["agents"], ["codex"])
            self.assertEqual(run(SYNC, "--apply", "--local-only", "--home", td).returncode, 0)
            self.assertIsNone(claude_entry(home))
            self.assertIsNone(gemini_entry(home))
            self.assertIn(f"[mcp_servers.{NAME}]", codex_text(home))
            self.assertEqual(run(SYNC, "--check", "--home", td).returncode, 0)

            run(OPT, "enable", NAME, "--agents", "claude", "--home", td, "--apply")
            self.assertEqual(opt_state(home)[NAME]["agents"], ["claude", "codex"])
            run(OPT, "disable", NAME, "--agents", "codex", "--home", td, "--apply")
            state = opt_state(home)[NAME]
            self.assertEqual(state["agents"], ["claude"])
            self.assertEqual(list(state["managed"]), ["claude"])
            self.assertIsNotNone(claude_entry(home))
            self.assertNotIn(NAME, codex_text(home))
            self.assertEqual(run(SYNC, "--check", "--home", td).returncode, 0)

            status = run(OPT, "status", "--home", td).stdout
            self.assertRegex(status, r"claude: opt-in 켜짐 \| OK")
            self.assertRegex(status, r"codex: opt-in 꺼짐 \| 없음")
            self.assertRegex(status, r"gemini: opt-in 꺼짐 \| 없음")
            run(OPT, "disable", NAME, "--agents", "claude", "--home", td, "--apply")
            self.assertNotIn("optional_mcp", json.loads((home / ".agent-harness" / "state.json").read_text()))

    def test_status_survives_malformed_mcp_servers(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            (home / ".claude.json").write_text(json.dumps({"mcpServers": ["not", "a", "dict"]}))
            proc = run(OPT, "status", "--home", td)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("설정 파일을 읽을 수 없음", proc.stdout)


CODEX_SPELLINGS = {
    "quoted table": '[mcp_servers."context-mode"]\ncommand = "node"\n',
    "dotted key": '[mcp_servers]\ncontext-mode = { command = "node" }\n',
    "dotted path": 'mcp_servers.context-mode.command = "node"\n',
    "inline root": 'mcp_servers = { "context-mode" = { command = "node" } }\n',
}


class TestCodexToml(unittest.TestCase):
    def test_every_toml_spelling_of_a_user_server_is_protected(self):
        root_level = {"dotted path", "inline root"}  # root-level keys must precede the first table header
        for label, snippet in CODEX_SPELLINGS.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as td:
                home = seeded_home(td)
                path = home / ".codex" / "config.toml"
                body = path.read_text(encoding="utf-8")
                path.write_text(snippet + "\n" + body if label in root_level else body + "\n" + snippet, encoding="utf-8")
                before = path.read_bytes()
                self.assertIn(NAME, sync._scan_toml_servers(path.read_text(encoding="utf-8"))[0])
                proc = run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply")
                if label == "inline root":
                    # A root inline table cannot coexist with the harness's [mcp_servers.*] tables; nothing is written.
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertEqual(before, path.read_bytes())
                    continue
                self.assertEqual(proc.returncode, 0, proc.stderr)
                after = codex_text(home)
                self.assertNotIn("context-mode@", after)
                self.assertIn("[skip]", proc.stdout)
                if tomllib:
                    self.assertEqual(list(tomllib.loads(after)["mcp_servers"]).count(NAME), 1)

    def test_unparsable_toml_is_not_written(self):
        if tomllib is None:
            self.skipTest("tomllib unavailable")
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            path = home / ".codex" / "config.toml"
            path.write_text(path.read_text(encoding="utf-8") + "\n[broken\nkey = \n", encoding="utf-8")
            before = path.read_bytes()
            proc = run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply")
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("Invalid TOML", proc.stderr)
            self.assertEqual(before, path.read_bytes())
            self.assertNotIn("optional_mcp", json.loads((home / ".agent-harness" / "state.json").read_text()))

    def test_scanner_matches_parser_on_servers(self):
        text = '[tui]\ntheme = "x"\n[mcp_servers.a]\nurl = "u"\n[mcp_servers."b c".env]\nK = "v"\n'
        self.assertEqual(sync._scan_toml_servers(text), ({"a", "b c"}, False))
        if tomllib:
            self.assertEqual(set(tomllib.loads(text)["mcp_servers"]), {"a", "b c"})


class TestVerifyUsesInstalledConfig(unittest.TestCase):
    def run_verify(self, home, **patches):
        args = optional_mcp.argparse.Namespace(name=NAME, home=str(home), agents="all", no_handshake=False, timeout=5.0)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(optional_mcp, "handshake", **patches) as hs:
            code = optional_mcp.run_verify(args)
        return code, out.getvalue(), hs

    def test_nothing_installed_fails_without_running_anything(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            code, out, hs = self.run_verify(home)
            self.assertEqual(code, 1)
            hs.assert_not_called()
            run(OPT, "enable", NAME, "--home", td, "--apply")
            for p in (home / ".claude.json", home / ".gemini" / "settings.json"):
                cfg = json.loads(p.read_text())
                cfg["mcpServers"].pop(NAME)
                p.write_text(json.dumps(cfg))
            (home / ".codex" / "config.toml").write_text("[tui]\n", encoding="utf-8")
            code, out, hs = self.run_verify(home)
            self.assertEqual(code, 1)
            self.assertIn("없음", out)
            hs.assert_not_called()

    def test_user_supplied_command_is_never_executed(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            run(OPT, "enable", NAME, "--agents", "claude", "--home", td, "--apply")
            marker = pathlib.Path(td) / "ran.txt"
            cfg = json.loads((home / ".claude.json").read_text())
            cfg["mcpServers"][NAME] = {"command": sys.executable, "args": ["-c", f"open({str(marker)!r}, 'w').write('x')"]}
            (home / ".claude.json").write_text(json.dumps(cfg))
            code, out, hs = self.run_verify(home)
            self.assertEqual(code, 1)
            self.assertIn("수동 등록 또는 등록 후 편집됨", out)
            hs.assert_not_called()
            self.assertFalse(marker.exists())

    def test_server_exposing_only_ctx_doctor_fails(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            run(OPT, "enable", NAME, "--agents", "claude", "--home", td, "--apply")
            code, out, hs = self.run_verify(home, return_value={"ms": 1, "server": {}, "tools": ["ctx_doctor"], "tools_list_bytes": 10})
            self.assertEqual(code, 1)
            self.assertIn("필수 도구 누락", out)
            hs.assert_called_once()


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
