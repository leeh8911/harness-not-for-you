#!/usr/bin/env python3
"""Opt-in management for registry MCP servers marked `opt_in` (for example context-mode).

Default is a dry-run. `--apply` writes only the MCP entry of the selected agents and the machine-local
opt-in name in ~/.agent-harness/state.json. Hooks, plugins and instruction files are never touched.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import sync  # noqa: E402

AGENT_CHOICES = ("claude", "codex", "gemini")
REQUIRED_TOOLS = ("ctx_execute", "ctx_index", "ctx_search")
PROTOCOL_VERSION = "2025-06-18"


def load_specs() -> dict[str, dict[str, Any]]:
    reg = json.loads((sync.REPO_ROOT / "mcp" / "registry.json").read_text(encoding="utf-8"))
    return {n: s for n, s in reg.get("servers", {}).items() if s.get("opt_in")}


def parse_agents(value: str, spec: dict[str, Any]) -> set[str]:
    allowed = tuple(a for a in AGENT_CHOICES if a in spec.get("targets", []))
    return sync.parse_csv_choice(value, allowed)


def make_planner(home: pathlib.Path, apply: bool, python_bin: str) -> sync.SyncPlanner:
    return sync.SyncPlanner(home=home, apply=apply, backup=apply, show_diff=False, python_bin=python_bin)


def update_opt_in(planner: sync.SyncPlanner, name: str, enabled: bool) -> set[str]:
    state_path = planner.home / ".agent-harness" / "state.json"
    if not state_path.is_file():
        raise SystemExit(f"[optional-mcp] {state_path} 이(가) 없습니다. 먼저 sync.py로 하네스를 설치하세요.")
    state = sync._read_json_safe(state_path)
    names = {n for n in state.get(sync.OPT_IN_STATE_KEY, []) if isinstance(n, str)}
    names = names | {name} if enabled else names - {name}
    state[sync.OPT_IN_STATE_KEY] = sorted(names)
    planner.write_text(state_path, json.dumps(state, indent=2, ensure_ascii=False) + "\n", f"opt-in:{name}")
    return names


def run_change(args: argparse.Namespace, enabled: bool) -> int:
    specs = load_specs()
    if args.name not in specs:
        print(f"[optional-mcp] opt-in 서버가 아닙니다: {args.name} (가능: {', '.join(sorted(specs))})", file=sys.stderr)
        return 2
    home = pathlib.Path(args.home).expanduser().resolve() if args.home else pathlib.Path.home()
    agents = parse_agents(args.agents, specs[args.name])
    planner = make_planner(home, args.apply, args.python_bin)
    opted = update_opt_in(planner, args.name, enabled)
    if enabled:
        sync.sync_mcp(planner, agents, opted)
    else:
        sync.remove_optional_mcp(planner, agents, {args.name})
        sync.sync_mcp(planner, agents & {"codex"}, opted)
    print(f"=== optional-mcp {'enable' if enabled else 'disable'} {args.name} ({'APPLY' if args.apply else 'DRY-RUN'}) | home={home} ===")
    for line in planner.actions:
        print(line)
    if args.apply and planner.backup_root.exists():
        print(f"백업: {planner.backup_root}")
    if not args.apply:
        print("미리보기입니다. 실제 적용은 --apply를 추가하세요.")
    return 0


def registered_agents(home: pathlib.Path, name: str, spec: dict[str, Any]) -> dict[str, bool]:
    """Whether the harness-managed entry is present per agent config."""
    result: dict[str, bool] = {}
    for agent, path in (("claude", home / ".claude.json"), ("gemini", home / ".gemini" / "settings.json")):
        if agent in spec["targets"]:
            entry = (sync._read_json_safe(path).get("mcpServers") or {}).get(name) if path.exists() else None
            result[agent] = sync._is_managed_entry(spec, entry)
    if "codex" in spec["targets"]:
        toml = home / ".codex" / "config.toml"
        text = toml.read_text(encoding="utf-8") if toml.exists() else ""
        block = re.search(re.escape(sync.BEGIN_TOML) + r"[\s\S]*?" + re.escape(sync.END_TOML), text)
        result["codex"] = bool(block) and sync._has_codex_table(block.group(0), name) and f"{spec['package']}@" in block.group(0)
    return result


def hook_references(home: pathlib.Path, token: str) -> list[str]:
    """Hook config files that mention the server. context-mode must not appear there."""
    candidates = [
        home / ".claude" / "settings.json",
        home / ".codex" / "hooks.json",
        home / ".gemini" / "settings.json",
        home / ".gemini" / "config" / "hooks.json",
    ]
    found = []
    for path in candidates:
        if not path.exists():
            continue
        hooks = sync._read_json_safe(path).get("hooks", sync._read_json_safe(path) if path.name == "hooks.json" else {})
        if token in json.dumps(hooks):
            found.append(path.name)
    return found


class McpProbe:
    """Minimal stdio JSON-RPC client: one process, newline-delimited messages."""

    def __init__(self, command: str, args: list[str], env: dict[str, str], cwd: str) -> None:
        self.proc = subprocess.Popen(
            [command, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, cwd=cwd, text=True, encoding="utf-8", start_new_session=(os.name != "nt"),
        )
        self.lines: queue.Queue[str] = queue.Queue()
        self.next_id = 0
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        assert self.proc.stdout
        for line in self.proc.stdout:
            self.lines.put(line)

    def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        assert self.proc.stdin
        self.next_id += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                msg = json.loads(self.lines.get(timeout=max(0.1, deadline - time.monotonic())))
            except queue.Empty:
                raise TimeoutError(f"{method} 응답 없음 ({timeout:.0f}s)") from None
            except json.JSONDecodeError:
                continue
            if msg.get("id") == self.next_id:
                return msg

    def notify(self, method: str) -> None:
        assert self.proc.stdin
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": {}}) + "\n")
        self.proc.stdin.flush()

    def close(self) -> None:
        # npx and the CLI spawn the real server as a child; end the whole tree so the temp HOME can be removed.
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True, check=False)
        else:
            import signal
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.proc.wait(timeout=10)
        for pipe in (self.proc.stdin, self.proc.stdout):
            if pipe:
                pipe.close()


def handshake(command: str, args: list[str], env: dict[str, str], cwd: str, timeout: float = 90.0) -> dict[str, Any]:
    probe = McpProbe(command, args, env, cwd)
    try:
        t0 = time.monotonic()
        init = probe.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "harness-verify", "version": "0"},
        }, timeout)
        probe.notify("notifications/initialized")
        tools = probe.request("tools/list", {}, timeout)
        return {
            "ms": round((time.monotonic() - t0) * 1000),
            "server": init["result"].get("serverInfo", {}),
            "tools": [t["name"] for t in tools["result"]["tools"]],
            "tools_list_bytes": len(json.dumps(tools["result"], separators=(",", ":"))),
        }
    finally:
        probe.close()


def probe_env(probe_home: pathlib.Path) -> dict[str, str]:
    env = dict(os.environ)
    env.update({"HOME": str(probe_home), "USERPROFILE": str(probe_home)})
    return env


def run_verify(args: argparse.Namespace) -> int:
    specs = load_specs()
    if args.name not in specs:
        print(f"[optional-mcp] opt-in 서버가 아닙니다: {args.name}", file=sys.stderr)
        return 2
    spec = specs[args.name]
    home = pathlib.Path(args.home).expanduser().resolve() if args.home else pathlib.Path.home()
    agents = parse_agents(args.agents, spec)
    problems: list[str] = []

    opted = args.name in sync.opted_in_mcp(home)
    print(f"opt-in 상태: {'켜짐' if opted else '꺼짐'} (home={home})")
    if opted:
        for agent, ok in registered_agents(home, args.name, spec).items():
            if agent in agents:
                print(f"  등록 {agent}: {'OK' if ok else '없음 또는 사용자 항목과 충돌'}")
                if not ok:
                    problems.append(f"{agent} 등록 누락")
    leaks = hook_references(home, args.name)
    print(f"훅 연결: {'없음 (정상)' if not leaks else ', '.join(leaks)}")
    if leaks:
        problems.append(f"훅 파일에 {args.name} 참조: {', '.join(leaks)}")

    if not args.no_handshake:
        with tempfile.TemporaryDirectory(prefix="ctxmode-verify-", ignore_cleanup_errors=True) as tmp:
            tmp_home = pathlib.Path(tmp)
            for agent in sorted(agents):
                command, cmd_args = sync._launch(spec, agent)
                try:
                    res = handshake(command, cmd_args, probe_env(tmp_home), tmp, args.timeout)
                except (OSError, TimeoutError, KeyError, ValueError, subprocess.SubprocessError) as exc:
                    print(f"  MCP 호출 {agent}: 실패 ({exc})")
                    problems.append(f"{agent} MCP 호출 실패")
                    continue
                missing = [t for t in REQUIRED_TOOLS if t not in res["tools"]]
                print(f"  MCP 호출 {agent}: {'OK' if not missing else '필수 도구 누락 ' + ','.join(missing)} | "
                      f"{res['ms']}ms | 도구 {len(res['tools'])}개 | tools/list {res['tools_list_bytes']}B")
                if missing:
                    problems.append(f"{agent} 필수 도구 누락")
    if problems:
        print("검증 실패: " + "; ".join(problems))
        return 1
    print("검증 통과")
    return 0


def run_status(args: argparse.Namespace) -> int:
    home = pathlib.Path(args.home).expanduser().resolve() if args.home else pathlib.Path.home()
    opted = sync.opted_in_mcp(home)
    for name, spec in sorted(load_specs().items()):
        regs = registered_agents(home, name, spec)
        print(f"{name}: opt-in {'켜짐' if name in opted else '꺼짐'} | 등록 " + ", ".join(f"{a}={'Y' if ok else 'N'}" for a, ok in regs.items()))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage opt-in MCP servers from mcp/registry.json (default: dry-run).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("enable", "disable", "verify", "status"):
        p = sub.add_parser(cmd)
        p.add_argument("--home", default=None, help="Target HOME (use a temp directory for tests).")
        if cmd == "status":
            continue
        p.add_argument("name", nargs="?", default="context-mode")
        p.add_argument("--agents", default="all", help="claude,codex,gemini or all")
        if cmd in ("enable", "disable"):
            p.add_argument("--apply", action="store_true", help="Write changes (default is a preview).")
            p.add_argument("--python-bin", default=sys.executable)
        else:
            p.add_argument("--no-handshake", action="store_true", help="Skip the real MCP call.")
            p.add_argument("--timeout", type=float, default=90.0)
    args = parser.parse_args()
    if args.cmd == "enable":
        return run_change(args, True)
    if args.cmd == "disable":
        return run_change(args, False)
    if args.cmd == "verify":
        return run_verify(args)
    return run_status(args)


if __name__ == "__main__":
    raise SystemExit(main())
