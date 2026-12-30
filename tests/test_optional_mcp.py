import contextlib
import io
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

try:
    import tomllib
except ImportError:
    try:
        import tomli as tomllib
    except ImportError:
        tomllib = None

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "hooks" / "core"))
import context_mode_hook as bridge  # noqa: E402
import optional_mcp  # noqa: E402
import sync  # noqa: E402

SYNC = REPO_ROOT / "scripts" / "sync.py"
OPT = REPO_ROOT / "scripts" / "optional_mcp.py"
NAME = "context-mode"
_STUB_CACHE: tempfile.TemporaryDirectory | None = None


def _stub_npm_cache() -> str:
    global _STUB_CACHE
    if _STUB_CACHE is None:
        _STUB_CACHE = tempfile.TemporaryDirectory(prefix="opt-mcp-stub-cache-")
        pkg = pathlib.Path(_STUB_CACHE.name) / "_npx" / "stub" / "node_modules" / NAME
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": NAME, "version": bridge.PINNED}), encoding="utf-8")
        (pkg / "hook.mjs").write_text(
            "process.stdout.write(JSON.stringify({decision: 'deny', reason: 'use ctx_execute'}) + '\\n');\n",
            encoding="utf-8",
        )
    return _STUB_CACHE.name


def run(script, *args):
    env = None
    if script == OPT and "verify" in args and "--no-handshake" in args and os.environ.get("HARNESS_LIVE_CONTEXT_MODE") != "1":
        env = dict(os.environ)
        env["npm_config_cache"] = _stub_npm_cache()
        env.pop("NPM_CONFIG_CACHE", None)
    return subprocess.run(
        [sys.executable, "-B", str(script), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, check=False,
    )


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


class TestCodexHookTrust(unittest.TestCase):
    @unittest.skipUnless(tomllib, "TOML reader required")
    def test_status_checks_harness_trust_once_without_opt_in(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            hooks = home / ".codex/hooks.json"
            key = json.dumps(f"{hooks}:pre_tool_use:0:0")
            with (home / ".codex/config.toml").open("a", encoding="utf-8") as fh:
                fh.write(f'\n[hooks.state.{key}]\ntrusted_hash = "sha256:old"\n')
            result = run(OPT, "status", "--home", td)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("codex: opt-in 꺼짐", result.stdout)
            self.assertEqual(result.stdout.count("불일치 (modified): pre_tool_use:secret_guard.py"), 1)
            self.assertIn("user_prompt_submit:auto_sync.py", result.stdout)

    @unittest.skipUnless(tomllib, "TOML reader required")
    def test_status_distinguishes_reused_slots_from_approved_and_missing(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            self.assertEqual(run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply").returncode, 0)
            path = home / ".codex/hooks.json"
            groups = json.loads(path.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
            handler = groups[0]["hooks"][0]
            digest = optional_mcp.codex_hook_hash("pre_tool_use", groups[0]["matcher"], handler)
            config = home / ".codex/config.toml"
            with config.open("a", encoding="utf-8") as fh:
                for idx in (0, 1):
                    key = json.dumps(f"{path}:pre_tool_use:{idx}:0")
                    fh.write(f'\n[hooks.state.{key}]\ntrusted_hash = "{digest}"\n')
            before = config.read_bytes()
            result = run(OPT, "status", "--home", td)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("승인 해시 일치: pre_tool_use:secret_guard.py", result.stdout)
            self.assertIn("불일치 (modified): pre_tool_use:risky_ops_guard.py", result.stdout)
            self.assertIn("신뢰 승인 필요", result.stdout)
            self.assertEqual(config.read_bytes(), before)

    def test_codex_normalized_hash(self):
        handler = {"type": "command", "command": "echo hello", "timeout": 10}
        self.assertEqual(optional_mcp.codex_hook_hash("pre_tool_use", "Bash", handler),
                         "sha256:3e66ee1e131f503799be12caffe001862009f9a15d2c229ee55aa3dc272f779f")
        self.assertEqual(optional_mcp.codex_hook_hash("stop", None, handler),
                         optional_mcp.codex_hook_hash("stop", "ignored", {**handler, "async": False}))


class TestRegistryContract(unittest.TestCase):
    def test_context_mode_is_opt_in_pinned_and_mcp_only(self):
        spec = json.loads((REPO_ROOT / "mcp" / "registry.json").read_text(encoding="utf-8"))["servers"][NAME]
        self.assertTrue(spec["opt_in"])
        self.assertFalse(spec["enabled"])
        self.assertEqual(set(spec["targets"]), {"claude", "codex", "gemini"})
        self.assertRegex(" ".join(spec["args"]), r"context-mode@\d+\.\d+\.\d+")
        self.assertEqual(spec["args"][-1], "server")
        self.assertTrue({"setup", "hook", "upgrade"}.isdisjoint(spec["args"]))
        hook_defs = json.loads((REPO_ROOT / "hooks" / "manifests" / "hooks.registry.json").read_text(encoding="utf-8"))["hooks"]
        self.assertTrue(any(h.get("opt_in") == NAME for h in hook_defs))
        for hdef in hook_defs:
            if hdef.get("covers") == NAME:  # fail-closed guards that also judge this server's tools; always on
                self.assertTrue(hdef["fail_closed"])
                self.assertNotIn("opt_in", hdef)
                continue
            if NAME in json.dumps(hdef):
                self.assertEqual(hdef.get("opt_in"), NAME)
                self.assertFalse(hdef["fail_closed"])
                self.assertEqual(hdef["script"], "context_mode_hook.py")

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
            self.assertIsNone(gemini_entry(home))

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
            self.assertIsNone(gemini_entry(home))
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


needs_parser = unittest.skipIf(tomllib is None, "TOML parser (tomllib or tomli) unavailable")


def parsed(home):
    return tomllib.loads(codex_text(home))


def tree_bytes(home):
    return {p: p.read_bytes() for p in home.rglob("*") if p.is_file() and ".agent-harness-backups" not in p.parts}


def appended(home, text):
    path = home / ".codex" / "config.toml"
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")
    return path


@needs_parser
class TestReportedLosses(unittest.TestCase):
    def codex_enabled_home(self, td):
        home = seeded_home(td)
        self.assertEqual(run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply").returncode, 0)
        return home

    def assert_untouched_by_sync_and_disable(self, home, td):
        before = tree_bytes(home)
        self.assertEqual(run(SYNC, "--apply", "--local-only", "--home", td).returncode, 0)
        run(OPT, "disable", NAME, "--agents", "codex", "--home", td, "--apply")
        after = tree_bytes(home)
        for path in (home / ".codex" / "config.toml",):
            self.assertEqual(before[path], after[path])

    def test_env_table_outside_block_is_not_ours_and_keeps_command(self):
        with tempfile.TemporaryDirectory() as td:
            home = self.codex_enabled_home(td)
            appended(home, '\n[mcp_servers.context-mode.env]\nK = "v"\n')
            verify = run(OPT, "verify", NAME, "--agents", "codex", "--home", td, "--no-handshake")
            self.assertNotEqual(verify.returncode, 0)
            self.assert_untouched_by_sync_and_disable(home, td)
            table = parsed(home)["mcp_servers"][NAME]
            self.assertEqual((table["env"], "command" in table, "args" in table), ({"K": "v"}, True, True))

    def test_table_rewritten_inside_block_with_other_version_and_env_is_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            home = self.codex_enabled_home(td)
            path = home / ".codex" / "config.toml"
            edited = (codex_text(home).replace("[mcp_servers.context-mode]", "[mcp_servers.'context-mode']")
                      .replace("context-mode@2.2.20", "context-mode@2.2.19")
                      .replace("startup_timeout_sec = 60", 'startup_timeout_sec = 60\nenv = { A = "1" }'))
            path.write_text(edited, encoding="utf-8")
            self.assert_untouched_by_sync_and_disable(home, td)
            table = parsed(home)["mcp_servers"][NAME]
            self.assertEqual(table["env"], {"A": "1"})
            self.assertIn("context-mode@2.2.19", table["args"])

    def test_root_inline_table_aborts_everything_before_any_write(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            (home / ".codex" / "config.toml").write_text('mcp_servers = { other = { command = "x" } }\n', encoding="utf-8")
            before = tree_bytes(home)
            proc = run(OPT, "enable", NAME, "--home", td, "--apply")
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(before, tree_bytes(home))
            self.assertIsNone(claude_entry(home))
            self.assertEqual(opt_state(home), {})

    def test_text_after_end_marker_or_duplicate_table_is_detected(self):
        with tempfile.TemporaryDirectory() as td:
            home = self.codex_enabled_home(td)
            appended(home, "\nenabled = false\n")
            self.assertNotEqual(run(OPT, "verify", NAME, "--agents", "codex", "--home", td, "--no-handshake").returncode, 0)
            self.assert_untouched_by_sync_and_disable(home, td)
            tables = parsed(home)["mcp_servers"]
            self.assertEqual(tables[NAME]["enabled"], False)
            self.assertNotIn("enabled", tables["context7"])
        with tempfile.TemporaryDirectory() as td:
            home = self.codex_enabled_home(td)
            appended(home, '\n[mcp_servers.context-mode]\ncommand = "x"\n')
            before = tree_bytes(home)
            verify = run(OPT, "verify", NAME, "--agents", "codex", "--home", td, "--no-handshake")
            self.assertNotEqual(verify.returncode, 0)
            self.assertIn("읽을 수 없음", verify.stdout)
            self.assertNotEqual(run(SYNC, "--apply", "--local-only", "--home", td).returncode, 0)
            self.assertNotEqual(run(OPT, "disable", NAME, "--agents", "codex", "--home", td, "--apply").returncode, 0)
            self.assertEqual(before, tree_bytes(home))

    def test_escaped_and_quoted_user_spellings_are_recognised_by_the_parser(self):
        spellings = ['[mcp_servers."context\\u002dmode"]\ncommand = "node"\n', "[mcp_servers.'context-mode']\ncommand = \"node\"\n",
                     "[mcp_servers]\ncontext-mode = { command = \"node\" }\n"]
        for snippet in spellings:
            with self.subTest(snippet), tempfile.TemporaryDirectory() as td:
                home = seeded_home(td)
                appended(home, "\n" + snippet)
                before = tree_bytes(home)
                proc = run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("[skip]", proc.stdout)
                self.assertEqual(parsed(home)["mcp_servers"][NAME], {"command": "node"})
                self.assertEqual(before[home / ".codex" / "config.toml"], (home / ".codex" / "config.toml").read_bytes())

    def test_non_object_mcp_servers_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            (home / ".claude.json").write_text(json.dumps({"mcpServers": ["keep", "me"]}))
            before = tree_bytes(home)
            self.assertNotEqual(run(OPT, "enable", NAME, "--home", td, "--apply").returncode, 0)
            self.assertEqual(before, tree_bytes(home))
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            run(OPT, "enable", NAME, "--agents", "claude,codex", "--home", td, "--apply")
            (home / ".claude.json").write_text(json.dumps({"mcpServers": "oops"}))
            before = tree_bytes(home)
            self.assertNotEqual(run(SYNC, "--apply", "--local-only", "--home", td).returncode, 0)
            self.assertEqual(before, tree_bytes(home))

    def test_user_table_inside_the_shared_block_survives_opt_in_and_blocks_a_base_rewrite(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            path = home / ".codex" / "config.toml"
            path.write_text(path.read_text(encoding="utf-8").replace("# END AGENT-HARNESS MANAGED MCP", '[mcp_servers.mine]\ncommand = "keep"\n# END AGENT-HARNESS MANAGED MCP'), encoding="utf-8")
            self.assertEqual(run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply").returncode, 0)
            self.assertEqual(parsed(home)["mcp_servers"]["mine"], {"command": "keep"})
            before = tree_bytes(home)
            proc = run(SYNC, "--apply", "--local-only", "--home", td)  # would rewrite the shared block and drop 'mine'
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(before, tree_bytes(home))

    def test_enable_then_disable_restores_the_original_file(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            original = (home / ".codex" / "config.toml").read_bytes()
            run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply")
            self.assertNotEqual(original, (home / ".codex" / "config.toml").read_bytes())
            run(OPT, "disable", NAME, "--agents", "codex", "--home", td, "--apply")
            self.assertEqual(original, (home / ".codex" / "config.toml").read_bytes())


class TestWithoutTomlParser(unittest.TestCase):
    def test_codex_opt_in_stops_but_default_sync_and_json_agents_still_work(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            run(OPT, "enable", NAME, "--agents", "claude", "--home", td, "--apply")
            before = tree_bytes(home)
            with mock.patch.object(sync, "tomllib", None):
                planner = sync.SyncPlanner(home=home, apply=True, backup=False, show_diff=False, python_bin=sys.executable)
                sync.sync_mcp(planner, {"claude", "codex", "gemini"})  # nothing opted in for Codex: legacy path, no parser needed
                planner = sync.SyncPlanner(home=home, apply=True, backup=False, show_diff=False, python_bin=sys.executable)
                sync.opt_in_entry(planner, NAME)["agents"].append("codex")
                with self.assertRaisesRegex(ValueError, "TOML parser"):
                    sync.sync_mcp(planner, {"claude", "codex", "gemini"})
                self.assertEqual(sync.mcp_install_state(home, NAME, load_spec(), "codex"), "unsupported")
            self.assertEqual(before, tree_bytes(home))


def load_spec():
    return json.loads((REPO_ROOT / "mcp" / "registry.json").read_text(encoding="utf-8"))["servers"][NAME]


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


def stamps(home):
    return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in home.rglob("*") if p.is_file() and ".agent-harness-backups" not in p.parts}


def cli(*argv):
    """Run optional_mcp.main in-process (so writes can be failed on purpose); returns (exit code, stderr)."""
    err = io.StringIO()
    with mock.patch.object(sys, "argv", ["optional_mcp.py", *argv]), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        return optional_mcp.main(), err.getvalue()


@contextlib.contextmanager
def failing_write(filename):
    real = pathlib.Path.write_text

    def fake(self, *args, **kwargs):
        if self.name == filename:
            raise PermissionError(f"injected write failure: {filename}")
        return real(self, *args, **kwargs)

    with mock.patch.object(pathlib.Path, "write_text", fake):
        yield


class TestScopedWrites(unittest.TestCase):
    def test_disable_keeps_deleted_config_absent(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            args = (NAME, "--agents", "claude", "--home", td, "--apply")
            self.assertEqual(cli("enable", *args)[0], 0)
            path = home / ".claude.json"
            path.unlink()
            self.assertEqual(cli("disable", *args)[0], 0)
            self.assertFalse(path.exists())

    def test_array_or_null_mcp_servers_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply")
            (home / ".claude.json").write_text(json.dumps({"mcpServers": ["keep", "me"]}))
            before = stamps(home)
            self.assertEqual(run(OPT, "disable", NAME, "--home", td, "--apply").returncode, 0)  # claude was never opted in
            self.assertEqual(json.loads((home / ".claude.json").read_text()), {"mcpServers": ["keep", "me"]})
            self.assertEqual(before[home / ".claude.json"], stamps(home)[home / ".claude.json"])
        for bad in (None, ["a"], "text", 3):
            with self.subTest(bad), tempfile.TemporaryDirectory() as td:
                home = seeded_home(td)
                (home / ".claude.json").write_text(json.dumps({"mcpServers": bad}))
                before = stamps(home)
                proc = run(OPT, "enable", NAME, "--agents", "claude", "--home", td, "--apply")
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(before, stamps(home))
        with tempfile.TemporaryDirectory() as td:  # a missing key is created, unlike a non-object
            home = seeded_home(td)
            (home / ".claude.json").write_text(json.dumps({"userID": "keep-me"}))
            self.assertEqual(run(OPT, "enable", NAME, "--agents", "claude", "--home", td, "--apply").returncode, 0)
            self.assertEqual(json.loads((home / ".claude.json").read_text())["userID"], "keep-me")
            self.assertIsNotNone(claude_entry(home))

    def test_default_sync_also_refuses_to_replace_a_non_object(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            (home / ".claude.json").write_text(json.dumps({"mcpServers": None}))
            before = stamps(home)
            self.assertNotEqual(run(SYNC, "--apply", "--local-only", "--home", td).returncode, 0)
            self.assertEqual(before, stamps(home))

    def test_opt_in_commands_never_rewrite_base_servers(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            cfg = json.loads((home / ".claude.json").read_text())
            cfg["mcpServers"]["context7"] = {"command": "my-context7", "args": ["--x"]}
            (home / ".claude.json").write_text(json.dumps(cfg))
            gem = json.loads((home / ".gemini" / "settings.json").read_text())
            gem["mcpServers"]["context7"] = {"httpUrl": "https://example.invalid/mcp"}
            gem["ui"] = {"theme": "mine"}
            (home / ".gemini" / "settings.json").write_text(json.dumps(gem))
            toml = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
            (home / ".codex" / "config.toml").write_text(toml.replace('url = "https://mcp.context7.com/mcp"', 'url = "https://mcp.context7.com/mcp"\nenabled = false'), encoding="utf-8")
            before = stamps(home)
            self.assertEqual(run(OPT, "disable", NAME, "--home", td, "--apply").returncode, 0)  # never enabled
            self.assertEqual(before, stamps(home))  # bytes and mtimes: nothing was written at all
            self.assertEqual(run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply").returncode, 0)
            after = stamps(home)
            for path in (home / ".claude.json", home / ".gemini" / "settings.json"):
                self.assertEqual(before[path], after[path])
            self.assertTrue(after[home / ".codex" / "config.toml"][0].startswith(before[home / ".codex" / "config.toml"][0]))
            self.assertEqual(run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply").returncode, 0)
            self.assertEqual(after, stamps(home))  # enabling again changes nothing and writes nothing
            run(OPT, "disable", NAME, "--home", td, "--apply")
            restored = stamps(home)
            for path in (home / ".claude.json", home / ".gemini" / "settings.json", home / ".codex" / "config.toml"):
                self.assertEqual(before[path][0], restored[path][0])
            self.assertEqual(json.loads((home / ".claude.json").read_text())["mcpServers"]["context7"]["command"], "my-context7")

    @needs_parser
    def test_codex_new_file_and_file_without_mcp_servers(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            path = home / ".codex" / "config.toml"
            path.unlink()
            self.assertEqual(run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply").returncode, 0)
            self.assertEqual(list(parsed(home)["mcp_servers"]), [NAME])
            self.assertEqual(run(OPT, "verify", NAME, "--agents", "codex", "--home", td, "--no-handshake").returncode, 0)
            run(OPT, "disable", NAME, "--agents", "codex", "--home", td, "--apply")
            self.assertEqual(parsed(home), {})
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            path = home / ".codex" / "config.toml"
            path.write_text("[tui]\ntheme = 'dark'\n", encoding="utf-8")
            self.assertEqual(run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply").returncode, 0)
            self.assertEqual(parsed(home)["tui"], {"theme": "dark"})
            self.assertEqual(list(parsed(home)["mcp_servers"]), [NAME])
            run(OPT, "disable", NAME, "--agents", "codex", "--home", td, "--apply")
            self.assertEqual(path.read_text(encoding="utf-8"), "[tui]\ntheme = 'dark'\n")


class TestLineEndings(unittest.TestCase):
    @needs_parser
    def test_crlf_codex_file_keeps_its_line_endings(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            path = home / ".codex" / "config.toml"
            crlf = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            path.write_bytes(crlf)
            self.assertEqual(run(SYNC, "--check", "--home", td).returncode, 0)  # CRLF alone is not a difference
            self.assertEqual(run(OPT, "enable", NAME, "--agents", "codex", "--home", td, "--apply").returncode, 0)
            enabled = path.read_bytes()
            self.assertTrue(enabled.startswith(crlf))
            self.assertNotIn(b"\n", enabled.replace(b"\r\n", b""))
            self.assertEqual(run(OPT, "verify", NAME, "--agents", "codex", "--home", td, "--no-handshake").returncode, 0)
            run(OPT, "disable", NAME, "--agents", "codex", "--home", td, "--apply")
            self.assertEqual(path.read_bytes(), crlf)


@needs_parser
class TestWriteFailures(unittest.TestCase):
    TARGETS = (".claude.json", "settings.json", "config.toml", "state.json")  # first, middle, last file, state

    def assert_recovers(self, home, td, *argv):
        self.assertEqual(run(SYNC, "--apply", "--local-only", "--home", td).returncode, 0)
        self.assertEqual(run(SYNC, "--check", "--home", td).returncode, 0)

    def test_failed_enable_leaves_everything_as_before_and_retry_works(self):
        for target in self.TARGETS:
            with self.subTest(target), tempfile.TemporaryDirectory() as td:
                home = seeded_home(td)
                before = stamps(home)
                with failing_write(target):
                    code, err = cli("enable", NAME, "--home", td, "--apply")
                self.assertEqual(code, 1, err)
                self.assertIn("injected write failure", err)
                self.assertNotIn("변경은 되돌렸습니다", err)
                self.assertEqual({p: v[0] for p, v in before.items()}, {p: v[0] for p, v in stamps(home).items()})
                self.assertEqual(cli("enable", NAME, "--home", td, "--apply")[0], 0)
                self.assertEqual(run(OPT, "verify", NAME, "--home", td, "--no-handshake").returncode, 0)
                self.assert_recovers(home, td)
                self.assertEqual(run(OPT, "verify", NAME, "--home", td, "--no-handshake").returncode, 0)

    def test_failed_disable_keeps_ownership_and_retry_removes_everything(self):
        for target in self.TARGETS:
            with self.subTest(target), tempfile.TemporaryDirectory() as td:
                home = seeded_home(td)
                self.assertEqual(run(OPT, "enable", NAME, "--home", td, "--apply").returncode, 0)
                before = stamps(home)
                with failing_write(target):
                    code, err = cli("disable", NAME, "--home", td, "--apply")
                self.assertEqual(code, 1, err)
                self.assertEqual({p: v[0] for p, v in before.items()}, {p: v[0] for p, v in stamps(home).items()})
                self.assertEqual(run(OPT, "verify", NAME, "--home", td, "--no-handshake").returncode, 0)  # still owned
                self.assertEqual(cli("disable", NAME, "--home", td, "--apply")[0], 0)
                self.assertIsNone(claude_entry(home))
                self.assertIsNone(gemini_entry(home))
                self.assertNotIn(NAME, codex_text(home))
                self.assertEqual(opt_state(home), {})
                self.assert_recovers(home, td)

    def test_read_only_claude_file_does_not_lose_ownership(self):
        with tempfile.TemporaryDirectory() as td:
            home = seeded_home(td)
            run(OPT, "enable", NAME, "--home", td, "--apply")
            target = home / ".claude.json"
            before = {p: v[0] for p, v in stamps(home).items()}
            os.chmod(target, stat.S_IREAD)
            try:
                proc = run(OPT, "disable", NAME, "--home", td, "--apply")
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(before, {p: v[0] for p, v in stamps(home).items()})
            finally:
                os.chmod(target, stat.S_IREAD | stat.S_IWRITE)
            self.assertEqual(run(OPT, "disable", NAME, "--home", td, "--apply").returncode, 0)
            self.assertIsNone(claude_entry(home))
            self.assertEqual(opt_state(home), {})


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
