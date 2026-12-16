import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "hooks" / "core"))
import context_mode_hook as bridge  # noqa: E402
import optional_mcp  # noqa: E402

HOOK = REPO_ROOT / "hooks" / "core" / "context_mode_hook.py"
SYNC = REPO_ROOT / "scripts" / "sync.py"
OPT = REPO_ROOT / "scripts" / "optional_mcp.py"
NAME = "context-mode"
NODE = shutil.which("node")
REAL_CACHE_PACKAGE = bridge.find_package()
REAL_CACHE_ROOTS = [str(r) for r in bridge.cache_roots()]


def node_ok_for_package() -> bool:
    if not NODE:
        return False
    out = subprocess.run([NODE, "-p", "process.versions.node"], capture_output=True, text=True, check=False).stdout.strip()
    try:
        return tuple(int(x) for x in out.split(".")[:3]) >= (24, 15, 0)
    except ValueError:
        return False


FAKE_HOOK = """\
import fs from 'node:fs';
fs.appendFileSync(process.env.FAKE_MARK, process.argv.slice(2).join(' ') + '\\n');
const chunks = [];
process.stdin.on('data', (d) => chunks.push(d)); process.stdin.on('end', () => {
  fs.writeFileSync(process.env.FAKE_MARK + '.in', Buffer.concat(chunks));
  if (process.env.FAKE_EXIT) process.exit(Number(process.env.FAKE_EXIT));
  if (process.env.FAKE_OUT) process.stdout.write(process.env.FAKE_OUT);
});
"""


class Env:
    """A temporary HOME with a fake npm cache that holds the pinned package (a stub official hook)."""

    def __init__(self, td, agents=("claude", "codex", "gemini"), package=True):
        self.home = pathlib.Path(td) / "home"
        self.cache = pathlib.Path(td) / "cache"
        self.mark = pathlib.Path(td) / "mark.txt"
        (self.home / ".agent-harness").mkdir(parents=True)
        self.cache.mkdir()
        if agents is not None:
            (self.home / ".agent-harness" / "state.json").write_text(json.dumps({"optional_mcp": {NAME: {"agents": list(agents)}}}))
        if package:
            pkg = self.cache / "_npx" / "abc" / "node_modules" / NAME
            pkg.mkdir(parents=True)
            (pkg / "package.json").write_text(json.dumps({"name": NAME, "version": bridge.PINNED}))
            (pkg / "hook.mjs").write_text(FAKE_HOOK)

    def run(self, agent, event, payload, out=None, exit_code=None, raw=None, cache=None):
        env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home), "LOCALAPPDATA": str(self.home / "local"),
               "npm_config_cache": str(cache or self.cache), "FAKE_MARK": str(self.mark)}
        env.pop("NPM_CONFIG_CACHE", None)
        for key, value in (("FAKE_OUT", out), ("FAKE_EXIT", exit_code)):
            env.pop(key, None)
            if value is not None:
                env[key] = str(value)
        data = (raw if raw is not None else json.dumps(payload, ensure_ascii=False)).encode("utf-8")
        proc = subprocess.run([sys.executable, "-B", str(HOOK), "--agent", agent, "--event", event], input=data, capture_output=True, env=env, check=False)
        proc.stdout = proc.stdout.decode("utf-8")
        return proc

    def ledger(self, agent, session):
        path = bridge_ledger(self.home, agent, session)
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def calls(self):
        return self.mark.read_text(encoding="utf-8").splitlines() if self.mark.exists() else []


def bridge_ledger(home, agent, session):
    return home / ".agent-harness" / NAME / f"{agent}-{session}.jsonl"


def shell_payload(command="ls", response="ok", session="s1", tool="Bash"):
    return {"session_id": session, "cwd": ".", "tool_name": tool, "tool_input": {"command": command}, "tool_response": response}


def make_db(home, rows):
    db = home / ".context-mode" / "projects" / "p1" / "context.db"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, agent TEXT, kind TEXT, tool TEXT, "
                "sandbox_bytes INTEGER, returned_bytes INTEGER, created_at INTEGER)")
    con.executemany("INSERT INTO events (session_id, agent, kind, tool, sandbox_bytes, returned_bytes, created_at) VALUES (?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()


@unittest.skipUnless(NODE, "node is required for the stub official hook")
class TestBridgeBehavior(unittest.TestCase):
    def test_inert_unless_the_agent_is_opted_in(self):
        for agents in (None, ["codex"]):
            with tempfile.TemporaryDirectory() as td:
                env = Env(td, agents=agents)
                proc = env.run("claude", "PreToolUse", shell_payload(), out='{"decision":"deny"}')
                self.assertEqual((proc.returncode, proc.stdout, env.calls()), (0, "", []))
                self.assertFalse((env.home / ".agent-harness" / NAME).exists())

    def test_fails_open_when_package_missing_broken_or_malformed(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td, package=False)
            proc = env.run("codex", "PreToolUse", shell_payload(), out='{"decision":"deny"}')
            self.assertEqual((proc.returncode, proc.stdout), (0, ""))
            self.assertEqual([e["k"] for e in env.ledger("codex", "s1")], ["unavailable"])
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            for kwargs in ({"exit_code": 1}, {"out": "not json"}, {"out": "[1]"}):
                proc = env.run("codex", "PreToolUse", shell_payload(), **kwargs)
                self.assertEqual((proc.returncode, proc.stdout), (0, ""), kwargs)
            for raw in ("", "{broken", "[]"):
                proc = env.run("codex", "PreToolUse", None, raw=raw)
                self.assertEqual((proc.returncode, proc.stdout), (0, ""), raw)

    def test_other_package_versions_are_ignored(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            pkg = env.cache / "_npx" / "abc" / "node_modules" / NAME / "package.json"
            pkg.write_text(json.dumps({"version": "2.2.19"}))
            proc = env.run("codex", "PreToolUse", shell_payload(), out='{"decision":"deny"}')
            self.assertEqual((proc.stdout, env.calls()), ("", []))

    def test_claude_tool_names_are_rewritten_to_the_registered_server_name(self):
        out = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": f"Run {bridge.PLUGIN_PREFIX}ctx_execute(language, code)"}})
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            claude = env.run("claude", "PreToolUse", shell_payload(tool="Read"), out=out).stdout
            self.assertIn(f"{bridge.CLAUDE_PREFIX}ctx_execute", claude)
            self.assertNotIn("plugin_context-mode", claude)
            codex = env.run("codex", "PreToolUse", shell_payload(), out=out.replace(bridge.PLUGIN_PREFIX, "mcp__context_mode__")).stdout
            self.assertIn("mcp__context_mode__ctx_execute", codex)
            self.assertEqual(env.calls(), ["--agent claude-code", "--agent codex"])

    def test_short_output_never_reaches_the_official_hook_but_large_output_does(self):
        replaced = json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": {"stdout": "Cut, 9000 B. Call x", "stderr": ""}}})
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            self.assertEqual(env.run("claude", "PostToolUse", shell_payload(response={"stdout": "x" * bridge.REPLACE_TRIGGER_BYTES, "stderr": ""}), out=replaced).stdout, "")
            self.assertEqual(env.calls(), [])
            proc = env.run("claude", "PostToolUse", shell_payload(response={"stdout": "x" * 9000, "stderr": ""}), out=replaced)
            self.assertIn("updatedToolOutput", proc.stdout)
            self.assertEqual(env.calls(), ["--agent claude-code"])
            replace = [e for e in env.ledger("claude", "s1") if e["k"] == "replace"]
            self.assertEqual((replace[0]["o"], replace[0]["n"]), (9000, len("Cut, 9000 B. Call x")))

    def test_gemini_replacement_and_redirects_are_counted(self):
        deny = json.dumps({"decision": "deny", "reason": "indexed; best part:\nabc"})
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            env.run("gemini", "AfterTool", shell_payload(tool="run_shell_command", response={"llmContent": "y" * 6000, "returnDisplay": "z"}), out=deny)
            env.run("gemini", "BeforeTool", shell_payload(tool="read_file"), out=json.dumps({"decision": "deny", "reason": "too big"}))
            env.run("gemini", "BeforeTool", shell_payload(tool="read_file"))
            events = env.ledger("gemini", "s1")
            self.assertEqual([e["k"] for e in events], ["replace", "redirect"])
            self.assertEqual((events[0]["o"], events[0]["n"]), (6000, len("indexed; best part:\nabc")))

    def test_ctx_calls_are_counted_and_measured_only_for_a_unique_official_row(self):
        now = int(time.time() * 1000)
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            make_db(env.home, [("mcp:a", "claude-code", "cmd", "ctx_execute", 57490, 254, now),
                               ("mcp:a", "claude-code", "cmd", "ctx_search", 0, 100, now),
                               ("mcp:a", "claude-code", "cmd", "ctx_search", 0, 100, now),
                               ("mcp:old", "claude-code", "cmd", "ctx_execute", 999, 254, now - bridge.MATCH_WINDOW_MS - 1000)])
            tool = "mcp__context-mode__ctx_"
            for name, size in (("execute", 254), ("execute", 254), ("search", 100), ("stats", 7)):
                env.run("claude", "PostToolUse", {"session_id": "s1", "tool_name": tool + name, "tool_input": {}, "tool_response": [{"type": "text", "text": "q" * size}]})
            events = env.ledger("claude", "s1")
            self.assertEqual([(e["t"], e.get("s")) for e in events], [("execute", 57490), ("execute", None), ("search", None), ("stats", None)])
            env.run("claude", "Stop", {"session_id": "s1"})
            summary = json.loads(bridge_ledger(env.home, "claude", "s1").with_suffix(".summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["ctx_calls"], {"by_tool": {"execute": 2, "search": 1, "stats": 1}, "work_calls": 3})
            self.assertEqual(summary["ctx_measured"], {"matched_calls": 1, "unmeasurable_calls": 1, "sandbox_bytes": 57490,
                                                       "returned_bytes": 254, "net_bytes_kept_out": 57236})
            self.assertIsNone(summary["replacements"])

    def test_rows_keyed_by_the_agent_session_win_over_server_process_rows(self):
        now = int(time.time() * 1000)
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            make_db(env.home, [("mcp:a", "codex", "cmd", "ctx_execute", 500, 26, now), ("sess-x", "codex", "cmd", "ctx_execute", 12, 26, now)])
            env.run("codex", "PostToolUse", {"session_id": "sess-x", "tool_name": "mcp__context_mode__ctx_execute", "tool_input": {},
                                              "tool_response": {"content": [{"type": "text", "text": "exit 0 \u00b7 12 B\n900 big.log"}], "isError": False}})
            event = env.ledger("codex", "sess-x")[0]
            self.assertEqual((event["r"], event["s"]), (26, 12))

    def test_gemini_matches_on_the_servers_own_text_not_the_wrapped_llm_content(self):
        now = int(time.time() * 1000)
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            make_db(env.home, [("mcp:g", "gemini", "cmd", "ctx_execute", 4, 17, now)])
            env.run("gemini", "AfterTool", {"session_id": "g1", "tool_name": "mcp_context-mode_ctx_execute", "tool_input": {},
                                            "tool_response": {"llmContent": [{"text": "<untrusted_context>\nexit 0 \u00b7 4 B\n900\n</untrusted_context>"}], "returnDisplay": "exit 0 \u00b7 4 B\n900"}})
            event = env.ledger("gemini", "g1")[0]
            self.assertEqual((event["r"], event["s"]), (17, 4))

    def test_non_ascii_input_reaches_the_official_hook_unchanged(self):
        text = "한글 \u00b7 출력"
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            env.run("codex", "PostToolUse", {"session_id": "u1", "tool_name": "mcp__context_mode__ctx_search", "tool_input": {}, "tool_response": text})
            sent = json.loads((pathlib.Path(str(env.mark) + ".in")).read_bytes().decode("utf-8"))
            self.assertEqual(sent["tool_response"], text)
            self.assertEqual(env.ledger("codex", "u1")[0]["r"], len(text.encode("utf-8")))

    def test_without_a_matching_row_savings_are_unmeasurable_not_zero(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            env.run("codex", "PostToolUse", {"session_id": "s2", "tool_name": "mcp__context_mode__ctx_execute", "tool_input": {}, "tool_response": "r" * 40})
            env.run("codex", "Stop", {"session_id": "s2"})
            summary = json.loads(bridge_ledger(env.home, "codex", "s2").with_suffix(".summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["ctx_calls"]["work_calls"], 1)
            self.assertIsNone(summary["ctx_measured"])

    def test_sessions_are_kept_apart(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            for session, n in (("a", 1), ("b", 3)):
                for _ in range(n):
                    env.run("codex", "PostToolUse", {"session_id": session, "tool_name": "mcp__context_mode__ctx_search", "tool_input": {}, "tool_response": "r"})
                env.run("codex", "Stop", {"session_id": session})
            work = {s: json.loads(bridge_ledger(env.home, "codex", s).with_suffix(".summary.json").read_text())["ctx_calls"]["work_calls"] for s in ("a", "b")}
            self.assertEqual(work, {"a": 1, "b": 3})

    def test_records_hold_no_command_path_or_output_text(self):
        secret = "SECRET-TOKEN-1234567890"
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            out = json.dumps({"decision": "deny", "reason": f"path {secret}"})
            env.run("gemini", "BeforeTool", shell_payload(command=f"echo {secret}", tool="run_shell_command"), out=out)
            env.run("gemini", "AfterTool", shell_payload(command=secret, tool="run_shell_command", response={"llmContent": secret * 400}), out=out)
            env.run("gemini", "SessionEnd", {"session_id": "s1"})
            blob = "".join(p.read_text(encoding="utf-8") for p in (env.home / ".agent-harness" / NAME).iterdir())
            self.assertNotIn(secret, blob)

    def test_stats_command_reports_the_recorded_session(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            env.run("codex", "PreToolUse", shell_payload(), out=json.dumps({"hookSpecificOutput": {"permissionDecision": "deny"}}))
            env.run("codex", "Stop", {"session_id": "s1"})
            proc = subprocess.run([sys.executable, "-B", str(OPT), "stats", "--home", str(env.home)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("[codex] 세션 s1", proc.stdout)
            self.assertIn("측정 불가", proc.stdout)
            self.assertIn("차단): 1회", proc.stdout)
            as_json = json.loads(subprocess.run([sys.executable, "-B", str(OPT), "stats", "--home", str(env.home), "--json"], capture_output=True, text=True, check=False).stdout)
            self.assertEqual(as_json[0]["redirects"], 1)


class TestPinAndRendering(unittest.TestCase):
    def test_pin_matches_the_mcp_registry(self):
        spec = json.loads((REPO_ROOT / "mcp" / "registry.json").read_text(encoding="utf-8"))["servers"][NAME]
        self.assertIn(f"{NAME}@{bridge.PINNED}", spec["args"])

    def render(self, td, seed=None):
        home = pathlib.Path(td)
        for rel, data in (seed or {}).items():
            (home / rel).parent.mkdir(parents=True, exist_ok=True)
            (home / rel).write_text(json.dumps(data), encoding="utf-8")
        proc = subprocess.run([sys.executable, "-B", str(SYNC), "--apply", "--local-only", "--home", td], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return home

    def commands(self, group_list):
        return [h["command"] for g in group_list for h in g["hooks"]]

    def test_agents_get_bridge_hooks_next_to_the_existing_guards(self):
        with tempfile.TemporaryDirectory() as td:
            home = self.render(td, {".claude/settings.json": {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}]}, "theme": "dark"}})
            files = {"claude": (home / ".claude" / "settings.json", ("PreToolUse", "PostToolUse", "Stop")),
                     "codex": (home / ".codex" / "hooks.json", ("PreToolUse", "PostToolUse", "Stop")),
                     "gemini": (home / ".gemini" / "settings.json", ("BeforeTool", "AfterTool", "SessionEnd"))}
            for agent, (path, events) in files.items():
                hooks = json.loads(path.read_text(encoding="utf-8"))["hooks"]
                for ev in events:
                    cmds = self.commands(hooks[ev])
                    self.assertEqual(sum("context_mode_hook.py" in c and f"--agent {agent} --event {ev}" in c for c in cmds), 1, (agent, ev))
                pre = {"claude": "secret_guard.py", "codex": "secret_guard.py", "gemini": "secret_guard.py"}[agent]
                self.assertTrue(any(pre in c for c in self.commands(hooks[events[0]])), agent)
                self.assertTrue(any("risky_ops_guard.py" in c for c in self.commands(hooks[events[0]])), agent)
            for agent, expected_factor in (("claude", 1), ("codex", 1), ("gemini", 1000)):
                for group in json.loads(files[agent][0].read_text(encoding="utf-8"))["hooks"][files[agent][1][0]]:
                    for handler in group["hooks"]:
                        if "secret_guard.py" in handler["command"]:
                            self.assertEqual(handler["timeout"], 10 * expected_factor, agent)
            claude = json.loads(files["claude"][0].read_text(encoding="utf-8"))
            self.assertEqual(claude["theme"], "dark")
            self.assertIn("echo mine", self.commands(claude["hooks"]["PreToolUse"]))
            stop_cmds = self.commands(json.loads(files["codex"][0].read_text(encoding="utf-8"))["hooks"]["Stop"])
            self.assertTrue(any("constraint_diff_gate.py" in c for c in stop_cmds))
            self.assertTrue(any("context_mode_hook.py" in c for c in stop_cmds))
            matcher = {g["hooks"][0]["command"]: g.get("matcher") for g in json.loads(files["codex"][0].read_text(encoding="utf-8"))["hooks"]["PostToolUse"]}
            self.assertEqual([m for c, m in matcher.items() if "context_mode_hook.py" in c], ["mcp__context_mode__ctx_.*"])

    def test_antigravity_gets_no_bridge_hooks(self):
        with tempfile.TemporaryDirectory() as td:
            home = self.render(td)
            data = json.loads((home / ".gemini" / "config" / "hooks.json").read_text(encoding="utf-8"))
            self.assertIn("agent-harness-secret-guard", data)
            self.assertFalse([k for k in data if "context-mode" in k])
            self.assertNotIn("context_mode_hook.py", json.dumps(data))

    def test_resync_is_idempotent_and_does_not_duplicate(self):
        with tempfile.TemporaryDirectory() as td:
            home = self.render(td)
            before = {p: p.read_bytes() for p in (home / ".claude" / "settings.json", home / ".codex" / "hooks.json", home / ".gemini" / "settings.json")}
            self.render(td)
            self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_status_wiring_trust_and_duplicate_detection(self):
        with tempfile.TemporaryDirectory() as td:
            home = self.render(td)
            self.assertEqual(optional_mcp.hook_wiring(home, "claude"), [])
            self.assertEqual(optional_mcp.hook_references(home, NAME), [])
            hooks_json = home / ".codex" / "hooks.json"
            if optional_mcp.sync.tomllib is not None:
                untrusted = optional_mcp.codex_untrusted(home)
                self.assertEqual(sorted(untrusted), ["post_tool_use", "pre_tool_use", "stop"])
                data = json.loads(hooks_json.read_text(encoding="utf-8"))["hooks"]
                lines = []
                for ev, snake in (("PreToolUse", "pre_tool_use"), ("PostToolUse", "post_tool_use"), ("Stop", "stop")):
                    for gi, group in enumerate(data[ev]):
                        if "context_mode_hook.py" in group["hooks"][0]["command"]:
                            lines.append(f"[hooks.state.'{hooks_json}:{snake}:{gi}:0']\ntrusted_hash = 'sha256:x'\n")
                (home / ".codex" / "config.toml").write_text("".join(lines), encoding="utf-8")
                self.assertEqual(optional_mcp.codex_untrusted(home), [])
            claude = home / ".claude" / "settings.json"
            data = json.loads(claude.read_text(encoding="utf-8"))
            data["hooks"]["PreToolUse"].append({"hooks": [{"type": "command", "command": 'node "/x/context-mode/hook.mjs" --agent claude-code'}]})
            claude.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(optional_mcp.hook_references(home, NAME), ["settings.json"])
            state = home / ".agent-harness" / "state.json"
            state.write_text(json.dumps({**json.loads(state.read_text(encoding="utf-8")), "optional_mcp": {NAME: {"agents": ["claude"]}}}), encoding="utf-8")
            status = subprocess.run([sys.executable, "-B", str(OPT), "status", "--home", td], capture_output=True, text=True, check=False).stdout
            self.assertIn("훅: 연결됨", status)
            claude_data = json.loads(claude.read_text(encoding="utf-8"))
            for ev in claude_data["hooks"]:
                claude_data["hooks"][ev] = [g for g in claude_data["hooks"][ev] if "context_mode_hook.py" not in json.dumps(g)]
            claude.write_text(json.dumps(claude_data), encoding="utf-8")
            self.assertIn("훅: 누락", subprocess.run([sys.executable, "-B", str(OPT), "status", "--home", td], capture_output=True, text=True, check=False).stdout)


@unittest.skipUnless(REAL_CACHE_PACKAGE is not None and node_ok_for_package(), "the pinned official package and Node >= 24.15 are required")
class TestRealOfficialHook(unittest.TestCase):
    """Runs the real pinned official hook through the bridge in a temporary HOME."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.env = Env(self.td.name, package=False)
        self.work = pathlib.Path(self.td.name) / "work"
        self.work.mkdir()
        (self.work / "big.log").write_text("2026-12-16 INFO line\n" * 3000, encoding="utf-8")

    def tearDown(self):
        self.td.cleanup()

    def real(self, agent, event, payload):
        proc = subprocess.run(
            [sys.executable, "-B", str(HOOK), "--agent", agent, "--event", event], input=json.dumps(payload).encode("utf-8"), capture_output=True, check=False,
            env={**os.environ, "HOME": str(self.env.home), "USERPROFILE": str(self.env.home), "CLAUDE_PROJECT_DIR": str(self.work), "npm_config_cache": REAL_CACHE_ROOTS[0] if REAL_CACHE_ROOTS else ""})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.decode("utf-8")

    def test_each_agent_redirects_a_large_file_read_and_names_a_callable_tool(self):
        cases = (("codex", "PreToolUse", "Bash", {"command": "cat big.log"}, "mcp__context_mode__ctx_execute"),
                 ("gemini", "BeforeTool", "read_file", {"file_path": str(self.work / "big.log")}, "mcp_context-mode_ctx_execute"),
                 ("claude", "PreToolUse", "Read", {"file_path": str(self.work / "big.log")}, "mcp__context-mode__ctx_execute"))
        for agent, event, tool, tool_input, expected in cases:
            out = json.loads(self.real(agent, event, {"session_id": "r1", "cwd": str(self.work), "hook_event_name": event, "tool_name": tool, "tool_input": tool_input}))
            self.assertIn(expected, json.dumps(out), agent)
            self.assertNotIn("plugin_context-mode", json.dumps(out))
        self.assertEqual(len([e for a in ("codex", "gemini", "claude") for e in self.env.ledger(a, "r1") if e["k"] == "redirect"]), 3)

    def test_short_commands_pass_and_large_claude_output_is_replaced(self):
        short = {"session_id": "r2", "cwd": str(self.work), "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "echo hi"}}
        for agent in ("claude", "codex"):
            self.assertEqual(self.real(agent, "PreToolUse", short), "")
        big = {"session_id": "r2", "cwd": str(self.work), "hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_use_id": "u1",
               "tool_input": {"command": "make build"}, "tool_response": {"stdout": "building target\n" * 800, "stderr": "", "interrupted": False}}
        out = json.loads(self.real("claude", "PostToolUse", big))
        self.assertIn("mcp__context-mode__ctx_search", json.dumps(out))
        replace = [e for e in self.env.ledger("claude", "r2") if e["k"] == "replace"]
        self.assertEqual(len(replace), 1)
        self.assertGreater(replace[0]["o"], replace[0]["n"])

    def test_verify_probe_reports_ok_for_every_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            for agent in ("claude", "codex", "gemini"):
                self.assertEqual(optional_mcp.probe_hook(agent, tmp), "OK", agent)


if __name__ == "__main__":
    unittest.main()
