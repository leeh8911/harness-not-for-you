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


SESSION_VARS = {v for names in optional_mcp.SESSION_ENV.values() for v in names}


class Env:
    """A temporary HOME where the harness installed context-mode for the given agents (real `optional_mcp enable --apply`)
    and a fake npm cache that holds the pinned package (a stub official hook)."""

    def __init__(self, td, agents=("claude", "codex", "gemini"), package=True):
        self.home = pathlib.Path(td) / "home"
        self.cache = pathlib.Path(td) / "cache"
        self.mark = pathlib.Path(td) / "mark.txt"
        self.work = pathlib.Path(td) / "work"
        for d in (self.home / ".agent-harness", self.cache, self.work):
            d.mkdir(parents=True)
        (self.home / ".agent-harness" / "state.json").write_text("{}", encoding="utf-8")
        if agents:
            proc = subprocess.run([sys.executable, "-B", str(OPT), "enable", NAME, "--agents", ",".join(agents), "--apply", "--home", str(self.home),
                                   "--python-bin", sys.executable], capture_output=True, text=True, encoding="utf-8", check=False)
            assert proc.returncode == 0, proc.stdout + proc.stderr
        if package:
            pkg = self.cache / "_npx" / "abc" / "node_modules" / NAME
            pkg.mkdir(parents=True)
            (pkg / "package.json").write_text(json.dumps({"name": NAME, "version": bridge.PINNED}))
            (pkg / "hook.mjs").write_text(FAKE_HOOK)

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if k not in SESSION_VARS}
        env.update({"HOME": str(self.home), "USERPROFILE": str(self.home), "LOCALAPPDATA": str(self.home / "local"),
                    "npm_config_cache": str(self.cache), "FAKE_MARK": str(self.mark)})
        env.pop("NPM_CONFIG_CACHE", None)
        env.update({k: str(v) for k, v in extra.items() if v is not None})
        return env

    def run(self, agent, event, payload, out=None, exit_code=None, raw=None, cache=None):
        env = self.env(FAKE_OUT=out, FAKE_EXIT=exit_code)
        if cache:
            env["npm_config_cache"] = str(cache)
        data = (raw if raw is not None else json.dumps(payload, ensure_ascii=False)).encode("utf-8")
        proc = subprocess.run([sys.executable, "-B", str(HOOK), "--agent", agent, "--event", event], input=data, capture_output=True, env=env, check=False)
        proc.stdout = proc.stdout.decode("utf-8")
        return proc

    def ledger(self, agent, session, meta=False):
        path = bridge_ledger(self.home, agent, session)
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
        return events if meta else [e for e in events if e["k"] != "meta"]

    def calls(self):
        return self.mark.read_text(encoding="utf-8").splitlines() if self.mark.exists() else []

    def stats(self, *args, session_env=None):
        env = self.env(**({"CODEX_THREAD_ID": session_env} if session_env else {}))
        return subprocess.run([sys.executable, "-B", str(OPT), "stats", "--home", str(self.home), *args], capture_output=True, text=True, encoding="utf-8", env=env, check=False)


def bridge_ledger(home, agent, session):
    return home / ".agent-harness" / NAME / f"{agent}-{session}.jsonl"


def shell_payload(command="ls", response="ok", session="s1", tool="Bash", cwd="."):
    return {"session_id": session, "cwd": cwd, "tool_name": tool, "tool_input": {"command": command}, "tool_response": response}


def make_db(home, rows, project="p1"):
    """rows: (session_id, agent, kind, tool, sandbox_bytes, returned_bytes, call_id, worktree)."""
    db = home / ".context-mode" / "projects" / project / "context.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, worktree TEXT, agent TEXT, kind TEXT, tool TEXT, "
                "sandbox_bytes INTEGER, returned_bytes INTEGER, call_id TEXT, created_at INTEGER)")
    con.executemany("INSERT INTO events (session_id, agent, kind, tool, sandbox_bytes, returned_bytes, call_id, worktree, created_at) VALUES (?,?,?,?,?,?,?,?,0)", rows)
    con.commit()
    con.close()


def post_ctx(env, agent, session, name, size, **extra):
    prefix = {"claude": "mcp__context-mode__ctx_", "codex": "mcp__context_mode__ctx_", "gemini": "mcp_context-mode_ctx_"}[agent]
    payload = {"session_id": session, "cwd": str(env.work), "tool_name": prefix + name, "tool_input": {}, "tool_response": [{"type": "text", "text": "q" * size}], **extra}
    return env.run(agent, "PostToolUse", payload)


DENY = '{"decision":"deny"}'


def codex_text(home):
    return (home / ".codex" / "config.toml").read_text(encoding="utf-8")


def edit_json(path, fn):
    data = json.loads(path.read_text(encoding="utf-8"))
    fn(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def drop_codex_block(env):
    text = codex_text(env.home)
    start, end = text.index("# BEGIN AGENT-HARNESS OPT-IN MCP"), text.index("# END AGENT-HARNESS OPT-IN MCP")
    (env.home / ".codex" / "config.toml").write_text(text[:start] + text[end + len("# END AGENT-HARNESS OPT-IN MCP context-mode\n"):], encoding="utf-8")


def disable_codex(env):
    text = codex_text(env.home)
    (env.home / ".codex" / "config.toml").write_text(text.replace("[mcp_servers.context-mode]", "[mcp_servers.context-mode]\nenabled = false", 1), encoding="utf-8")


def edit_codex(env):
    (env.home / ".codex" / "config.toml").write_text(codex_text(env.home).replace("startup_timeout_sec = 60", "startup_timeout_sec = 61"), encoding="utf-8")


def garble_codex(env):
    (env.home / ".codex" / "config.toml").write_text("[[[ not toml", encoding="utf-8")


def claude_servers(env, fn):
    edit_json(env.home / ".claude.json", lambda d: fn(d["mcpServers"], d))


def enablement(env, content):
    """~/.gemini/mcp-server-enablement.json, the file `gemini mcp disable/enable` maintains."""
    path = env.home / ".gemini" / "mcp-server-enablement.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")


def gemini_settings(env, fn):
    edit_json(env.home / ".gemini" / "settings.json", lambda d: fn(d))


# agent -> {case: mutation}. Each mutation must switch the bridge off completely.
BREAKS = {
    "codex": {"entry deleted": drop_codex_block, "enabled=false": disable_codex, "user edit": edit_codex, "unparsable config": garble_codex},
    "claude": {
        "entry deleted": lambda e: claude_servers(e, lambda s, d: s.pop(NAME)),
        "user edit": lambda e: claude_servers(e, lambda s, d: s[NAME]["args"].append("--other")),
        "disabled in /mcp for this project": lambda e: claude_servers(e, lambda s, d: d.setdefault("projects", {}).update({str(e.work): {"disabledMcpServers": [NAME]}})),
        "unpinned": lambda e: claude_servers(e, lambda s, d: s[NAME].update({"args": ["-y", "context-mode@2.2.19", "server"]})),
        "unparsable config": lambda e: (e.home / ".claude.json").write_text("{{{", encoding="utf-8"),
    },
    "gemini": {
        "entry deleted": lambda e: gemini_settings(e, lambda d: d["mcpServers"].pop(NAME)),
        "user edit": lambda e: gemini_settings(e, lambda d: d["mcpServers"][NAME].update({"timeout": 5})),
        "excluded": lambda e: gemini_settings(e, lambda d: d.setdefault("mcp", {}).update({"excluded": [NAME]})),
        "not in allowed": lambda e: gemini_settings(e, lambda d: d.setdefault("mcp", {}).update({"allowed": ["other"]})),
        "empty allowed list": lambda e: gemini_settings(e, lambda d: d.setdefault("mcp", {}).update({"allowed": []})),
        "excluded with other case": lambda e: gemini_settings(e, lambda d: d.setdefault("mcp", {}).update({"excluded": [" Context-Mode "]})),
        "gemini mcp disable (enablement file)": lambda e: enablement(e, {NAME: {"enabled": False}}),
        "enablement file unreadable": lambda e: enablement(e, "{{{"),
        "enablement file not an object": lambda e: enablement(e, [1]),
        "unparsable config": lambda e: (e.home / ".gemini" / "settings.json").write_text("{{{", encoding="utf-8"),
    },
}
PRE = {"claude": ("PreToolUse", "Read"), "codex": ("PreToolUse", "Bash"), "gemini": ("BeforeTool", "read_file")}


@unittest.skipUnless(NODE, "node is required for the stub official hook")
class TestBridgeBehavior(unittest.TestCase):
    def test_inert_unless_the_agent_is_opted_in(self):
        for agents in (None, ["codex"]):
            with tempfile.TemporaryDirectory() as td:
                env = Env(td, agents=agents)
                proc = env.run("claude", "PreToolUse", shell_payload(), out=DENY)
                self.assertEqual((proc.returncode, proc.stdout, env.calls()), (0, "", []))
                self.assertFalse((env.home / ".agent-harness" / NAME).exists())

    def test_opt_in_without_the_harness_written_entry_is_inert(self):
        """state.json says on, but the CLI's own config no longer has the unedited pinned entry (or is unreadable)."""
        if optional_mcp.sync.tomllib is None:
            BREAKS["codex"].clear()
        for agent, cases in BREAKS.items():
            event, tool = PRE[agent]
            for label, mutate in cases.items():
                with self.subTest(agent=agent, case=label), tempfile.TemporaryDirectory() as td:
                    env = Env(td)
                    payload = shell_payload(tool=tool, cwd=str(env.work))
                    self.assertEqual(env.run(agent, event, payload, out=DENY).stdout, DENY + "\n")  # installed: bridge passes the official answer
                    shutil.rmtree(env.home / ".agent-harness" / NAME)
                    env.mark.unlink()
                    mutate(env)
                    proc = env.run(agent, event, payload, out=DENY)
                    self.assertEqual((proc.returncode, proc.stdout, env.calls()), (0, "", []))
                    self.assertFalse((env.home / ".agent-harness" / NAME).exists())
                    stop = env.run(agent, "Stop" if agent != "gemini" else "SessionEnd", {"session_id": "s1", "cwd": str(env.work)})
                    self.assertEqual((stop.stdout, env.calls()), ("", []))

    def test_gemini_stays_on_for_states_gemini_itself_treats_as_enabled(self):
        enabled_states = (lambda e: enablement(e, {}), lambda e: enablement(e, {NAME: {"enabled": True}}), lambda e: enablement(e, {"other": {"enabled": False}}),
                          lambda e: enablement(e, {NAME: {}}), lambda e: enablement(e, {"Context-Mode": {"enabled": False}}),
                          lambda e: gemini_settings(e, lambda d: d.setdefault("mcp", {}).update({"allowed": ["Other", " CONTEXT-MODE"]})),
                          lambda e: gemini_settings(e, lambda d: d.setdefault("mcp", {}).update({"excluded": ["other"]})))
        for index, mutate in enumerate(enabled_states):
            with self.subTest(index=index), tempfile.TemporaryDirectory() as td:
                env = Env(td)
                mutate(env)
                self.assertEqual(env.run("gemini", "BeforeTool", shell_payload(tool="read_file", cwd=str(env.work)), out=DENY).stdout, DENY + "\n")

    def test_gemini_enable_after_disable_switches_the_bridge_back_on(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            payload = shell_payload(tool="read_file", cwd=str(env.work))
            enablement(env, {NAME: {"enabled": False}})
            self.assertEqual(env.run("gemini", "BeforeTool", payload, out=DENY).stdout, "")
            enablement(env, {})  # what `gemini mcp enable` leaves: the entry is removed
            self.assertEqual(env.run("gemini", "BeforeTool", payload, out=DENY).stdout, DENY + "\n")

    def test_codex_without_a_toml_parser_stays_off(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td, agents=["codex"])
            real_tomllib = bridge.tomllib
            bridge.tomllib = None
            try:
                self.assertFalse(bridge.installed("codex"))
            finally:
                bridge.tomllib = real_tomllib

    def test_installed_digest_matches_the_one_sync_writes(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            old_home = os.environ.get("HOME"), os.environ.get("USERPROFILE")
            os.environ["HOME"] = os.environ["USERPROFILE"] = str(env.home)
            try:
                for agent in ("claude", "gemini") + (("codex",) if optional_mcp.sync.tomllib is not None else ()):
                    self.assertTrue(bridge.installed(agent, str(env.work)), agent)
                self.assertEqual(bridge.digest({"b": [1, "\u00b7"], "a": 2}), optional_mcp.sync._digest({"a": 2, "b": [1, "\u00b7"]}))
            finally:
                for key, value in zip(("HOME", "USERPROFILE"), old_home):
                    os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)

    def test_fails_open_when_package_missing_broken_or_malformed(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td, package=False)
            proc = env.run("codex", "PreToolUse", shell_payload(), out=DENY)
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
            proc = env.run("codex", "PreToolUse", shell_payload(), out=DENY)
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


@unittest.skipUnless(NODE, "node is required for the stub official hook")
class TestCtxMeasurement(unittest.TestCase):
    """A ctx call is measured only when an official row is proven to belong to this agent session and project."""

    def sandbox(self, env, agent, session, name="execute", size=254, **extra):
        post_ctx(env, agent, session, name, size, **extra)
        return [e for e in env.ledger(agent, session) if e["k"] == "ctx"][-1]

    def test_codex_row_keyed_by_the_agent_session_is_measured_once(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            make_db(env.home, [("sess-x", "codex", "cmd", "ctx_execute", 5000, 254, None, str(env.work))])
            self.assertEqual(self.sandbox(env, "codex", "sess-x")["s"], 5000)
            self.assertNotIn("s", self.sandbox(env, "codex", "sess-x"))  # the same row is never claimed twice

    def test_a_row_of_another_session_is_not_counted_for_either_session(self):
        """Regression: one `mcp:` row (server process, no session link) used to be counted for every session."""
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            make_db(env.home, [("mcp:server-a", "claude-code", "cmd", "ctx_execute", 10000, 254, None, str(env.work))])
            for session in ("sess-1", "sess-2"):
                self.assertNotIn("s", self.sandbox(env, "claude", session))
            for session in ("sess-3",):
                self.assertNotIn("s", self.sandbox(env, "gemini", session))

    def test_claude_call_id_links_the_row_even_when_the_server_row_has_no_session(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            make_db(env.home, [("mcp:a", "claude-code", "cmd", "ctx_execute", 10000, 254, "toolu_other", str(env.work)),
                               ("mcp:b", "claude-code", "cmd", "ctx_execute", 777, 254, "toolu_mine", str(env.work))])
            self.assertEqual(self.sandbox(env, "claude", "sess-1", tool_use_id="toolu_mine")["s"], 777)
            self.assertNotIn("s", self.sandbox(env, "claude", "sess-1", tool_use_id="toolu_unknown"))

    def test_concurrent_sessions_in_one_workspace_each_get_only_their_own_row(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            make_db(env.home, [("codex-a", "codex", "cmd", "ctx_execute", 1111, 254, None, str(env.work)),
                               ("codex-b", "codex", "cmd", "ctx_execute", 2222, 254, None, str(env.work))])
            self.assertEqual(self.sandbox(env, "codex", "codex-b")["s"], 2222)
            self.assertEqual(self.sandbox(env, "codex", "codex-a")["s"], 1111)

    def test_two_identical_rows_of_one_session_are_ambiguous_not_summed(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            rows = [("sess-x", "codex", "cmd", "ctx_execute", 1000, 254, None, str(env.work))] * 2
            make_db(env.home, rows)
            self.assertNotIn("s", self.sandbox(env, "codex", "sess-x"))

    def test_another_projects_database_and_worktree_are_not_used(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            other = pathlib.Path(td) / "other-project"
            other.mkdir()
            make_db(env.home, [("sess-x", "codex", "cmd", "ctx_execute", 9999, 254, None, str(other))], project="p-other")
            self.assertNotIn("s", self.sandbox(env, "codex", "sess-x"))
            make_db(env.home, [("sess-x", "codex", "cmd", "ctx_execute", 321, 254, None, str(env.work.parent))], project="p-mine")
            self.assertEqual(self.sandbox(env, "codex", "sess-x")["s"], 321)  # the worktree contains the cwd

    def test_explicit_call_ids_that_disagree_are_never_attributed(self):
        """Regression: a same-session row recorded for another Claude call (ctx_index) was counted for this call."""
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            make_db(env.home, [("sess-1", "claude-code", "index", "ctx_index", 1000, 60, "toolu_A", str(env.work))])
            self.assertNotIn("s", self.sandbox(env, "claude", "sess-1", name="index", size=60, tool_use_id="toolu_B"))
            self.assertEqual(self.sandbox(env, "claude", "sess-1", name="index", size=60, tool_use_id="toolu_A")["s"], 1000)
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)  # our call id on a row that names another agent session: the two trusted ids disagree
            make_db(env.home, [("someone-else", "claude-code", "cmd", "ctx_execute", 5000, 254, "toolu_X", str(env.work))])
            self.assertNotIn("s", self.sandbox(env, "claude", "sess-1", tool_use_id="toolu_X"))
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)  # a server-process row (no agent session) with our call id is still ours
            make_db(env.home, [("mcp:srv", "claude-code", "cmd", "ctx_execute", 5000, 254, "toolu_X", str(env.work))])
            self.assertEqual(self.sandbox(env, "claude", "sess-1", tool_use_id="toolu_X")["s"], 5000)

    def test_our_call_id_wins_over_other_rows_of_the_same_session(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            make_db(env.home, [("sess-1", "claude-code", "cmd", "ctx_execute", 111, 254, "toolu_A", str(env.work)),
                               ("sess-1", "claude-code", "cmd", "ctx_execute", 222, 254, "toolu_B", str(env.work)),
                               ("sess-1", "claude-code", "cmd", "ctx_execute", 333, 254, None, str(env.work))])
            self.assertEqual(self.sandbox(env, "claude", "sess-1", tool_use_id="toolu_B")["s"], 222)
            self.assertEqual(self.sandbox(env, "claude", "sess-1", tool_use_id="toolu_A")["s"], 111)
            self.assertEqual(self.sandbox(env, "claude", "sess-1")["s"], 333)  # the one row left that is proven by the session alone

    def spawn(self, env, agent, payload):
        proc_env = env.env()
        return subprocess.Popen([sys.executable, "-B", str(HOOK), "--agent", agent, "--event", "PostToolUse"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=proc_env), json.dumps(payload).encode("utf-8")

    def test_parallel_hook_processes_count_one_official_row_once(self):
        """Regression: lookup-then-append let parallel processes both count one 12000 B row (24000 B)."""
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            make_db(env.home, [("sess-p", "codex", "cmd", "ctx_execute", 12000, 254, None, str(env.work))])
            payload = {"session_id": "sess-p", "cwd": str(env.work), "tool_name": "mcp__context_mode__ctx_execute", "tool_input": {}, "tool_response": [{"type": "text", "text": "q" * 254}]}
            procs = [self.spawn(env, "codex", payload) for _ in range(8)]
            for proc, data in procs:
                proc.stdin.write(data)
                proc.stdin.close()
            for proc, _ in procs:
                self.assertEqual(proc.wait(timeout=60), 0)
                proc.stdout.close(), proc.stderr.close()
            ctx = [e for e in env.ledger("codex", "sess-p") if e["k"] == "ctx"]
            self.assertEqual(len(ctx), 8)
            self.assertEqual([e["s"] for e in ctx if "s" in e], [12000])
            stats = json.loads(env.stats("--json", "--session", "sess-p").stdout)["scopes"]["누적: 세션 전체"]["ctx_measured"]
            self.assertEqual((stats["sandbox_bytes"], stats["matched_calls"]), (12000, 1))

    def test_parallel_calls_with_distinct_call_ids_each_keep_their_own_row(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            make_db(env.home, [("sess-p", "claude-code", "cmd", "ctx_execute", 12000, 254, "toolu_1", str(env.work)),
                               ("sess-p", "claude-code", "cmd", "ctx_execute", 7000, 254, "toolu_2", str(env.work))])
            base = {"session_id": "sess-p", "cwd": str(env.work), "tool_name": "mcp__context-mode__ctx_execute", "tool_input": {}, "tool_response": [{"type": "text", "text": "q" * 254}]}
            procs = [self.spawn(env, "claude", {**base, "tool_use_id": f"toolu_{i}"}) for i in (1, 2) for _ in range(3)]
            for proc, data in procs:
                proc.stdin.write(data)
                proc.stdin.close()
            for proc, _ in procs:
                self.assertEqual(proc.wait(timeout=60), 0)
                proc.stdout.close(), proc.stderr.close()
            measured = sorted(e["s"] for e in env.ledger("claude", "sess-p") if e["k"] == "ctx" and "s" in e)
            self.assertEqual(measured, [7000, 12000])  # replays of the same call add nothing

    def test_parallel_ledger_appends_keep_every_line_intact(self):
        """Regression: plain append mode lost or tore lines when hook processes wrote at once on Windows."""
        code = ("import sys, pathlib; sys.path.insert(0, sys.argv[1]); import context_mode_hook as h; p = pathlib.Path(sys.argv[2]);"
                "[h.append_event(p, {'k': 'ctx', 'i': int(sys.argv[3]), 'n': n, 'pad': 'x' * 200}) for n in range(20)]")
        with tempfile.TemporaryDirectory() as td:
            ledger = pathlib.Path(td) / "l.jsonl"
            procs = [subprocess.Popen([sys.executable, "-B", "-c", code, str(HOOK.parent), str(ledger), str(i)]) for i in range(8)]
            for proc in procs:
                self.assertEqual(proc.wait(timeout=60), 0)
            lines = ledger.read_text(encoding="utf-8").splitlines()
            events = [json.loads(line) for line in lines]
            self.assertEqual(sorted((e["i"], e["n"]) for e in events), [(i, n) for i in range(8) for n in range(20)])
            self.assertFalse(pathlib.Path(str(ledger) + ".lock").exists())

    def test_ctx_index_rows_have_kind_index_and_are_included(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            make_db(env.home, [("sess-x", "codex", "index", "ctx_index", 40000, 60, None, str(env.work))])
            event = self.sandbox(env, "codex", "sess-x", name="index", size=60)
            self.assertEqual((event["t"], event["s"]), ("index", 40000))

    def test_non_ascii_input_reaches_the_official_hook_unchanged(self):
        text = "한글 \u00b7 출력"
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            env.run("codex", "PostToolUse", {"session_id": "u1", "cwd": str(env.work), "tool_name": "mcp__context_mode__ctx_search", "tool_input": {}, "tool_response": text})
            sent = json.loads((pathlib.Path(str(env.mark) + ".in")).read_bytes().decode("utf-8"))
            self.assertEqual(sent["tool_response"], text)
            self.assertEqual(env.ledger("codex", "u1")[0]["r"], len(text.encode("utf-8")))

    def test_sessions_are_kept_apart_and_records_hold_no_text(self):
        secret = "SECRET-TOKEN-1234567890"
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            for session, n in (("a", 1), ("b", 3)):
                for _ in range(n):
                    post_ctx(env, "codex", session, "search", 1)
            work = {s: len([e for e in env.ledger("codex", s) if e["k"] == "ctx"]) for s in ("a", "b")}
            self.assertEqual(work, {"a": 1, "b": 3})
            out = json.dumps({"decision": "deny", "reason": f"path {secret}"})
            env.run("gemini", "BeforeTool", shell_payload(command=f"echo {secret}", tool="run_shell_command"), out=out)
            env.run("gemini", "AfterTool", shell_payload(command=secret, tool="run_shell_command", response={"llmContent": secret * 400}), out=out)
            blob = "".join(p.read_text(encoding="utf-8") for p in (env.home / ".agent-harness" / NAME).iterdir())
            self.assertNotIn(secret, blob)


@unittest.skipUnless(NODE, "node is required for the stub official hook")
class TestStats(unittest.TestCase):
    def test_shared_instructions_tell_the_caller_how_to_set_the_task_scope(self):
        base = (REPO_ROOT / "instructions" / "base.md").read_text(encoding="utf-8")
        self.assertIn("stats --mark <작업명> --report", base)
        self.assertIn("stats --since <작업명> --report", base)
        self.assertIn("일반 채팅과 위임 결과에서 통계 언급을 생략", base)
        self.assertIn("측정에 성공한 경우에만", base)
        self.assertIn("원래 명령의 종료 코드", base)
        for agent in ("claude", "codex", "gemini"):
            overlay = (REPO_ROOT / "instructions" / "overlays" / f"{agent}.md").read_text(encoding="utf-8")
            self.assertIn("기본 셸에서 실행하고 저장한 로그", overlay)
        with tempfile.TemporaryDirectory() as td:  # the documented flags exist and work together
            env = Env(td)
            post_ctx(env, "codex", "doc1", "execute", 10)
            self.assertEqual(env.stats("--mark", "작업", session_env="doc1").returncode, 0)
            self.assertIn("표식 '작업' 이후", env.stats("--since", "작업", session_env="doc1").stdout)

    def test_report_is_silent_without_a_session_ledger_mark_or_complete_measurement(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            for session in (None, "missing"):
                for flag in ("--mark", "--since"):
                    proc = env.stats(flag, "job", "--report", session_env=session)
                    self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (1, "", ""))
            self.assertFalse(list((env.home / ".agent-harness" / NAME).glob("*.jsonl")))
            post_ctx(env, "codex", "live", "execute", 10)
            self.assertEqual(env.stats("--since", "job", "--report", session_env="live").stdout, "")
            mark = env.stats("--mark", "job", "--report", session_env="live")
            self.assertEqual((mark.returncode, mark.stdout), (0, ""))

            def report():
                return env.stats("--since", "job", "--report", session_env="live").stdout

            self.assertEqual(report(), "")
            make_db(env.home, [("live", "codex", "cmd", "ctx_execute", 5000, 254, None, str(env.work))])
            post_ctx(env, "codex", "live", "execute", 254)
            self.assertEqual(report(), "표식 이후 Context Mode 작업 호출 1회, 순 절감 4746 B\n")
            post_ctx(env, "codex", "live", "execute", 30)
            self.assertEqual(report(), "")
            self.assertIn("측정 불가 1회", env.stats("--since", "job", session_env="live").stdout)

    def test_current_session_is_readable_before_the_first_response_ends(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            env.run("codex", "PreToolUse", shell_payload(session="t1"), out=json.dumps({"hookSpecificOutput": {"permissionDecision": "deny"}}))
            post_ctx(env, "codex", "t1", "execute", 40)
            proc = env.stats(session_env="t1")  # no Stop has happened yet
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("[codex] 세션 t1", proc.stdout)
            self.assertIn("누적: 세션 전체", proc.stdout)
            self.assertIn("execute 1", proc.stdout)
            self.assertIn("차단): 1회", proc.stdout)
            self.assertIn("측정 불가 1회", proc.stdout)

    def test_current_response_and_marked_task_are_increments_apart_from_the_cumulative_total(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            post_ctx(env, "codex", "t2", "execute", 10)
            env.run("codex", "Stop", {"session_id": "t2", "cwd": str(env.work)})
            self.assertIn("표식", env.stats("--mark", "task", session_env="t2").stdout)
            post_ctx(env, "codex", "t2", "execute", 10)
            post_ctx(env, "codex", "t2", "search", 10)
            env.run("codex", "Stop", {"session_id": "t2", "cwd": str(env.work)})
            post_ctx(env, "codex", "t2", "search", 10)
            data = json.loads(env.stats("--json", "--since", "task", session_env="t2").stdout)["scopes"]
            work = {name.split(":")[0]: s["ctx_calls"]["work_calls"] for name, s in data.items()}
            self.assertEqual(work, {"누적": 4, "이번 응답": 1, "표식 'task' 이후": 3})
            before = env.stats(session_env="t2").stdout
            self.assertEqual(env.stats(session_env="t2").stdout, before)  # repeated reads change nothing
            self.assertEqual(len([e for e in env.ledger("codex", "t2") if e["k"] == "ctx"]), 4)

    def test_unknown_mark_or_unidentifiable_session_is_unmeasurable_never_a_guess(self):
        with tempfile.TemporaryDirectory() as td:
            env = Env(td)
            post_ctx(env, "codex", "t3", "execute", 10)
            post_ctx(env, "codex", "t4", "execute", 10)
            for proc in (env.stats(), env.stats(session_env="not-recorded"), env.stats("--session", "t")):
                self.assertEqual(proc.returncode, 1)
                self.assertIn("측정 불가", proc.stdout)
            self.assertIn("세션 ID 환경변수", env.stats().stdout)
            self.assertNotIn("세션 ID 환경변수", env.stats(session_env="not-recorded").stdout)
            ambiguous = env.stats("--session", "t", "--since", "job", "--report")
            self.assertEqual((ambiguous.returncode, ambiguous.stdout, ambiguous.stderr), (1, "", ""))
            self.assertIn("표식 'x'이(가) 없음", env.stats("--since", "x", session_env="t3").stdout)
            self.assertEqual(env.stats("--session", "t3").returncode, 0)
            post_ctx(env, "claude", "c9", "execute", 10)
            post_ctx(env, "gemini", "g9", "execute", 10)
            self.assertEqual(env.stats(session_env="c9").returncode, 1)  # a Codex id never selects a Claude ledger
            self.assertEqual(env.stats(session_env="g9").returncode, 1)  # Gemini exports no session id: only --session works
            self.assertEqual(env.stats("--session", "g9").returncode, 0)


GUARDS = REPO_ROOT / "hooks" / "core"
CTX_NAMES = {"claude": "mcp__context-mode__ctx_", "codex": "mcp__context_mode__ctx_", "gemini": "mcp_context-mode_ctx_"}
SHELL_TOOL = {"claude": "Bash", "codex": "Bash", "gemini": "run_shell_command"}
PRE_EVENT = {"claude": "PreToolUse", "codex": "PreToolUse", "gemini": "BeforeTool"}


def run_guard(script, agent, tool, tool_input):
    payload = {"session_id": "g", "cwd": ".", "tool_name": tool, "tool_input": tool_input}
    proc = subprocess.run([sys.executable, "-B", str(GUARDS / script), "--agent", agent, "--event", PRE_EVENT[agent]],
                          input=json.dumps(payload).encode("utf-8"), capture_output=True, check=False)
    out = proc.stdout.decode("utf-8")
    return "block" if (proc.returncode == 2 or '"deny"' in out or '"ask"' in out or '"block"' in out) else "allow"


# Fake credentials are assembled at run time so this file itself stays clean for the repository scan.
FAKE_GH = "gh" + "p_" + "a1B2c3D4e5" * 4
FAKE_ASSIGN = "api" + "_key = '" + "Zq9" * 5 + "'"
# Dangerous-looking words are assembled too: the existing shell guard also reads this file when it is written by a shell.
RM = "r" + "m -r" + "f"


class TestCtxGuardParity(unittest.TestCase):
    """ctx_execute(code) and ctx_batch(commands) get the same verdicts as the same text in the agent's shell tool."""

    RISKY = (RM + " /etc/tmpdir","git reset --" + "hard HEAD~1", "echo start\nsudo systemctl restart nginx", "ls && git push --force origin main", "cd x; git clean -" + "fd")
    SAFE = ("echo hi", "git status", "grep -rn foo src | head", "rm notes.txt", "git push origin feature", "systemctl status nginx",
            "print('" + RM + " is dangerous')", "python -m pytest -q", "ls tmpdir", RM + " tmpdir")

    def args_for(self, text):
        return {"execute": {"language": "shell", "code": text}, "batch": {"commands": [text], "queries": ["x"]}}

    def verdicts(self, script, agent, text):
        shell = run_guard(script, agent, SHELL_TOOL[agent], {"command": text})
        ctx = {name: run_guard(script, agent, CTX_NAMES[agent] + name, args) for name, args in self.args_for(text).items()}
        return shell, ctx

    def test_risky_ops_blocks_what_the_shell_guard_blocks_through_every_ctx_runner(self):
        for agent in CTX_NAMES:
            for text in self.RISKY:
                shell, ctx = self.verdicts("risky_ops_guard.py", agent, text)
                self.assertEqual(ctx, {"execute": "block", "batch": "block"}, (agent, text, shell))
            batch_obj = {"commands": [{"label": "a", "command": "git reset --" + "hard"}], "queries": ["x"]}
            self.assertEqual(run_guard("risky_ops_guard.py", agent, CTX_NAMES[agent] + "batch", batch_obj), "block", agent)
            py = {"language": "python", "code": "import os\nos.system('x')\ngit reset --" + "hard"}
            self.assertEqual(run_guard("risky_ops_guard.py", agent, CTX_NAMES[agent] + "execute", py), "block", agent)

    def test_risky_ops_has_no_false_positive_on_ordinary_ctx_use(self):
        for agent in CTX_NAMES:
            for text in self.SAFE:
                shell, ctx = self.verdicts("risky_ops_guard.py", agent, text)
                self.assertEqual((shell, ctx), ("allow", {"execute": "allow", "batch": "allow"}), (agent, text))
            for name in ("search", "index", "stats", "doctor"):  # non-running ctx tools are never judged by the shell rules
                args = {"queries": [RM], "content": "git reset --" + "hard"}
                self.assertEqual(run_guard("risky_ops_guard.py", agent, CTX_NAMES[agent] + name, args), "allow", (agent, name))

    def test_secret_guard_blocks_credentials_in_ctx_code_and_commands_like_the_shell(self):
        for agent in CTX_NAMES:
            for text in (f"echo {FAKE_GH}", FAKE_ASSIGN, f"curl -H 'x: {FAKE_GH}' https://example.test"):
                shell, ctx = self.verdicts("secret_guard.py", agent, text)
                self.assertEqual((shell, ctx), ("block", {"execute": "block", "batch": "block"}), (agent, text))
            batch_obj = {"commands": [{"command": f"echo {FAKE_GH}"}], "queries": ["x"]}
            self.assertEqual(run_guard("secret_guard.py", agent, CTX_NAMES[agent] + "batch", batch_obj), "block", agent)

    def test_secret_guard_still_scans_every_argument_not_only_the_code(self):
        """Regression: adding the code to the scanned text must not drop intent, queries, language, file and the like."""
        for agent in CTX_NAMES:
            execute = CTX_NAMES[agent] + "execute"
            batch = CTX_NAMES[agent] + "batch"
            for args in ({"language": "shell", "code": "echo hi", "intent": f"find {FAKE_GH}"},
                         {"language": "shell", "code": "echo hi", "file": f"x/{FAKE_GH}.log"},
                         {"language": "shell", "code": "echo hi", "summary": FAKE_ASSIGN},
                         {"language": "shell", "intent": f"find {FAKE_GH}"}):
                self.assertEqual(run_guard("secret_guard.py", agent, execute, args), "block", (agent, sorted(args)))
            for args in ({"commands": ["echo hi"], "queries": [f"token {FAKE_GH}"]},
                         {"commands": [{"command": "echo hi", "label": FAKE_ASSIGN}], "queries": ["x"]},
                         {"queries": [f"token {FAKE_GH}"]}):
                self.assertEqual(run_guard("secret_guard.py", agent, batch, args), "block", (agent, sorted(args)))
            self.assertEqual(run_guard("secret_guard.py", agent, CTX_NAMES[agent] + "search", {"queries": [f"token {FAKE_GH}"]}), "block", agent)
            for args in ({"language": "shell", "code": "echo hi", "intent": "count the lines"}, {"commands": ["echo hi"], "queries": ["recent changes"]}):
                self.assertEqual(run_guard("secret_guard.py", agent, execute if "code" in args else batch, args), "allow", agent)

    def test_secret_guard_has_no_false_positive_on_placeholders_or_plain_code(self):
        for agent in CTX_NAMES:
            for text in ("echo ${GITHUB_TOKEN}", "import os; print(os.environ['API_KEY'])", "grep -rn token src", "echo hello world"):
                shell, ctx = self.verdicts("secret_guard.py", agent, text)
                self.assertEqual((shell, ctx), ("allow", {"execute": "allow", "batch": "allow"}), (agent, text))

    def test_registry_applies_the_ctx_guards_to_exactly_the_runners_and_keeps_existing_matchers(self):
        import re
        registry = {h["id"]: h for h in json.loads((REPO_ROOT / "hooks" / "manifests" / "hooks.registry.json").read_text(encoding="utf-8"))["hooks"]}
        existing = {"agent-harness-secret-guard": {"claude": "Bash|PowerShell|Write|Edit|MultiEdit|mcp__.*", "codex": "Bash|exec|apply_patch|mcp__.*",
                                                    "gemini": "write_file|replace|run_shell_command", "antigravity": "run_command|write_file|edit_file|mcp_.*"},
                    "agent-harness-risky-ops-guard": {"claude": "Bash|PowerShell", "codex": "Bash|exec|exec_command", "gemini": "run_shell_command", "antigravity": "run_command"}}
        for hid, matchers in existing.items():  # Codex matchers stay unchanged so already trusted Codex guards stay valid; Claude includes PowerShell
            self.assertEqual(registry[hid]["matchers"], matchers)
        match = lambda pattern, name: bool(re.search(f"^(?:{pattern})$", name))  # noqa: E731
        for agent, prefix in CTX_NAMES.items():
            risky = registry["agent-harness-risky-ops-guard-ctx"]["matchers"][agent]
            for name, expected in (("execute", True), ("batch", True), ("search", False), ("index", False), ("stats", False)):
                self.assertEqual(match(risky, prefix + name), expected, (agent, name))
            covered = any(match(m, prefix + "execute") for m in (registry["agent-harness-secret-guard"]["matchers"][agent],
                                                                 registry["agent-harness-secret-guard-ctx"]["matchers"].get(agent, "$^")))
            self.assertTrue(covered, agent)
        plugin_claude = "mcp__plugin_context-mode_context-mode__ctx_execute"
        self.assertTrue(match(registry["agent-harness-risky-ops-guard-ctx"]["matchers"]["claude"], plugin_claude))
        for hid in ("agent-harness-risky-ops-guard-ctx", "agent-harness-secret-guard-ctx"):
            self.assertTrue(registry[hid]["fail_closed"])
            self.assertNotIn("opt_in", registry[hid])
            self.assertNotIn("antigravity", registry[hid]["agents"])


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
            expected_ctx = {"claude": "mcp__.*context-mode__ctx_(execute|batch)", "codex": "mcp__.*context_mode__ctx_(execute|batch)", "gemini": "mcp_context-mode_ctx_(execute|batch)"}
            for agent, (path, events) in files.items():
                groups = json.loads(path.read_text(encoding="utf-8"))["hooks"][events[0]]
                ctx_risky = [g for g in groups if "risky_ops_guard.py" in g["hooks"][0]["command"] and g.get("matcher") == expected_ctx[agent]]
                self.assertEqual(len(ctx_risky), 1, agent)
                self.assertEqual(sum("secret_guard.py" in g["hooks"][0]["command"] and g.get("matcher") == "mcp_context-mode_ctx_.*" for g in groups), 1 if agent == "gemini" else 0)
                plain = [g for g in groups if "risky_ops_guard.py" in g["hooks"][0]["command"] and g is not ctx_risky[0]]
                self.assertEqual([g["matcher"] for g in plain], [{"claude": "Bash|PowerShell", "codex": "Bash|exec|exec_command", "gemini": "run_shell_command"}[agent]], agent)
                if agent == "claude":
                    self.assertEqual(ctx_risky[0]["hooks"][0].get("onFailure"), "block")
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

    def test_verify_reports_same_group_duplicates_and_the_untrusted_codex_guard(self):
        with tempfile.TemporaryDirectory() as td:
            home = self.render(td)
            enabled = subprocess.run([sys.executable, "-B", str(OPT), "enable", NAME, "--agents", "claude,codex", "--apply", "--home", td, "--python-bin", sys.executable],
                                     capture_output=True, text=True, encoding="utf-8", check=False)
            self.assertEqual(enabled.returncode, 0, enabled.stderr)
            claude = home / ".claude" / "settings.json"
            data = json.loads(claude.read_text(encoding="utf-8"))
            group = next(g for g in data["hooks"]["PostToolUse"] if "context_mode_hook.py" in json.dumps(g))
            group["hooks"].append(json.loads(json.dumps(group["hooks"][0])))
            claude.write_text(json.dumps(data), encoding="utf-8")
            proc = subprocess.run([sys.executable, "-B", str(OPT), "verify", NAME, "--home", td, "--no-handshake"], capture_output=True, text=True, encoding="utf-8", check=False)
            self.assertEqual(proc.returncode, 1, proc.stdout)
            self.assertIn("브리지 중복 claude: PostToolUse", proc.stdout)
            if optional_mcp.sync.tomllib is not None:
                self.assertIn(f"pre_tool_use:{optional_mcp.CTX_GUARD_LABEL}", proc.stdout)
                self.assertIn("위험 명령 검사를 받지 않습니다", proc.stdout)
                self.assertNotIn("trusted_hash", (home / ".codex" / "config.toml").read_text(encoding="utf-8"))  # never approved by the tool

    def test_status_wiring_trust_and_duplicate_detection(self):
        with tempfile.TemporaryDirectory() as td:
            home = self.render(td)
            self.assertEqual(optional_mcp.hook_wiring(home, "claude"), [])
            self.assertEqual(optional_mcp.hook_references(home, NAME), [])
            hooks_json = home / ".codex" / "hooks.json"
            if optional_mcp.sync.tomllib is not None:
                guard = f"pre_tool_use:{optional_mcp.CTX_GUARD_LABEL}"
                missing, modified, recorded = optional_mcp.codex_trust_records(home)
                other = ["pre_tool_use:secret_guard.py", "pre_tool_use:risky_ops_guard.py",
                         "pre_tool_use:storage_advisor.py", "stop:constraint_diff_gate.py",
                         "user_prompt_submit:auto_sync.py"]
                self.assertCountEqual(missing, ["post_tool_use", "pre_tool_use", guard, "stop", *other])
                self.assertEqual(modified, [])
                self.assertEqual(recorded, [])
                data = json.loads(hooks_json.read_text(encoding="utf-8"))["hooks"]
                lines = {}
                for ev, snake in (("PreToolUse", "pre_tool_use"), ("PostToolUse", "post_tool_use"), ("Stop", "stop")):
                    for gi, group in enumerate(data[ev]):
                        command = group["hooks"][0]["command"]
                        key = guard if "risky_ops_guard.py" in command and "context_mode__ctx" in group.get("matcher", "") else snake if "context_mode_hook.py" in command else None
                        if key:
                            lines[key] = f"[hooks.state.'{hooks_json}:{snake}:{gi}:0']\ntrusted_hash = 'sha256:x'\n"
                config = home / ".codex" / "config.toml"
                config.write_text("".join(v for k, v in lines.items() if k != guard), encoding="utf-8")
                missing, modified, recorded = optional_mcp.codex_trust_records(home)
                self.assertCountEqual(missing, [guard, *other])
                self.assertCountEqual(modified, ["pre_tool_use", "post_tool_use", "stop"])
                self.assertEqual(recorded, [])
                state_file = home / ".agent-harness" / "state.json"
                state_file.write_text(json.dumps({**json.loads(state_file.read_text(encoding="utf-8")), "optional_mcp": {NAME: {"agents": ["codex"]}}}), encoding="utf-8")
                shown = subprocess.run([sys.executable, "-B", str(OPT), "status", "--home", td], capture_output=True, text=True, encoding="utf-8", check=False).stdout
                self.assertIn(guard, shown)
                self.assertIn("Codex 승인 해시 불일치 (modified): pre_tool_use,post_tool_use,stop", shown)
                config.write_text("".join(lines.values()), encoding="utf-8")
                self.assertCountEqual(optional_mcp.codex_trust_records(home)[0], other)
                self.assertIn(guard, optional_mcp.codex_trust_records(home)[1])
            claude = home / ".claude" / "settings.json"
            data = json.loads(claude.read_text(encoding="utf-8"))
            data["hooks"]["PreToolUse"].append({"hooks": [{"type": "command", "command": 'node "/x/context-mode/hook.mjs" --agent claude-code'}]})
            claude.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(optional_mcp.hook_references(home, NAME), ["settings.json"])
            self.assertEqual(optional_mcp.hook_duplicates(home, "claude"), [])
            bridge_group = next(g for g in data["hooks"]["PreToolUse"] if "context_mode_hook.py" in json.dumps(g))
            data["hooks"]["PreToolUse"].append(json.loads(json.dumps(bridge_group)))  # a second copy of the bridge
            claude.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(optional_mcp.hook_duplicates(home, "claude"), ["PreToolUse"])
            data["hooks"]["PreToolUse"].pop()  # two handlers inside one group are duplicates too
            next(g for g in data["hooks"]["PreToolUse"] if "context_mode_hook.py" in json.dumps(g))["hooks"].append(json.loads(json.dumps(bridge_group["hooks"][0])))
            claude.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(optional_mcp.hook_duplicates(home, "claude"), ["PreToolUse"])
            gemini_file = home / ".gemini" / "settings.json"
            gdata = json.loads(gemini_file.read_text(encoding="utf-8"))
            grp = next(g for g in gdata["hooks"]["AfterTool"] if "context_mode_hook.py" in json.dumps(g))
            grp["hooks"].append(json.loads(json.dumps(grp["hooks"][0])))
            gemini_file.write_text(json.dumps(gdata), encoding="utf-8")
            self.assertEqual(optional_mcp.hook_duplicates(home, "gemini"), ["AfterTool"])
            self.assertEqual(optional_mcp.hook_duplicates(home, "codex"), [])  # command + commandWindows of one handler is not a duplicate
            state = home / ".agent-harness" / "state.json"
            state.write_text(json.dumps({**json.loads(state.read_text(encoding="utf-8")), "optional_mcp": {NAME: {"agents": ["claude"]}}}), encoding="utf-8")
            status = subprocess.run([sys.executable, "-B", str(OPT), "status", "--home", td], capture_output=True, text=True, encoding="utf-8", check=False).stdout
            self.assertIn("훅: 연결됨", status)
            claude_data = json.loads(claude.read_text(encoding="utf-8"))
            for ev in claude_data["hooks"]:
                claude_data["hooks"][ev] = [g for g in claude_data["hooks"][ev] if "context_mode_hook.py" not in json.dumps(g)]
            claude.write_text(json.dumps(claude_data), encoding="utf-8")
            self.assertIn("훅: 누락", subprocess.run([sys.executable, "-B", str(OPT), "status", "--home", td], capture_output=True, text=True, encoding="utf-8", check=False).stdout)


@unittest.skipUnless(REAL_CACHE_PACKAGE is not None and node_ok_for_package(), "the pinned official package and Node >= 24.15 are required")
class TestRealOfficialHook(unittest.TestCase):
    """Runs the real pinned official hook through the bridge in a temporary HOME."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.env = Env(self.td.name, package=False)
        self.work = self.env.work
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
