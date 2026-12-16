#!/usr/bin/env python3
"""Opt-in management for registry MCP servers marked `opt_in` (for example context-mode).

Default is a dry-run. `--apply` writes only the MCP entry of the selected agents and the machine-local
opt-in name in ~/.agent-harness/state.json. Hooks come from sync.py (they stay inert until an agent is opted in);
plugins and instruction files are never touched.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import queue
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "hooks" / "core"))
import context_mode_hook as bridge  # noqa: E402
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


def run_change(args: argparse.Namespace, enabled: bool) -> int:
    specs = load_specs()
    if args.name not in specs:
        print(f"[optional-mcp] opt-in 서버가 아닙니다: {args.name} (가능: {', '.join(sorted(specs))})", file=sys.stderr)
        return 2
    home = pathlib.Path(args.home).expanduser().resolve() if args.home else pathlib.Path.home()
    state_path = home / ".agent-harness" / "state.json"
    if not state_path.is_file():
        print(f"[optional-mcp] {state_path} 이(가) 없습니다. 먼저 sync.py로 하네스를 설치하세요.", file=sys.stderr)
        return 1
    agents = parse_agents(args.agents, specs[args.name])
    planner = make_planner(home, args.apply, args.python_bin)
    entry = sync.opt_in_entry(planner, args.name)
    entry["agents"] = sorted(set(entry["agents"]) | agents if enabled else set(entry["agents"]) - agents)
    sync.sync_mcp(planner, agents, opt_in_only=True)
    print(f"=== optional-mcp {'enable' if enabled else 'disable'} {args.name} {','.join(sorted(agents))} ({'APPLY' if args.apply else 'DRY-RUN'}) | home={home} ===")
    for line in planner.actions:
        print(line)
    if args.apply and planner.backup_root.exists():
        print(f"백업: {planner.backup_root}")
    if not args.apply:
        print("미리보기입니다. 실제 적용은 --apply를 추가하세요.")
    return 0


STATE_TEXT = {
    "ok": "OK (하네스가 등록, 레지스트리와 일치)",
    "outdated": "하네스 등록분이지만 레지스트리와 다름 (sync로 갱신)",
    "foreign": "수동 등록 또는 등록 후 편집됨 (하네스가 건드리지 않음)",
    "absent": "없음",
    "invalid": "설정 파일을 읽을 수 없음 (구문 오류 또는 중복 정의)",
    "unsupported": "TOML 파서가 없어 확인 불가 (Python 3.11 이상 또는 tomli 필요)",
}


HOOK_FILES = {
    "claude": (pathlib.Path(".claude") / "settings.json", ("PreToolUse", "PostToolUse", "Stop")),
    "codex": (pathlib.Path(".codex") / "hooks.json", ("PreToolUse", "PostToolUse", "Stop")),
    "gemini": (pathlib.Path(".gemini") / "settings.json", ("BeforeTool", "AfterTool", "SessionEnd")),
}


def _commands(node: Any) -> list[str]:
    if isinstance(node, dict):
        return [v for k, v in node.items() if k in ("command", "commandWindows") and isinstance(v, str)] + [c for v in node.values() for c in _commands(v)]
    if isinstance(node, list):
        return [c for v in node for c in _commands(v)]
    return []


def hook_references(home: pathlib.Path, token: str) -> list[str]:
    """Hook commands that start the server's own hook outside the harness bridge (a duplicate install)."""
    found = []
    for path in (home / ".claude" / "settings.json", home / ".codex" / "hooks.json", home / ".gemini" / "settings.json", home / ".gemini" / "config" / "hooks.json"):
        if not path.exists():
            continue
        try:
            data = sync._read_json_safe(path)
        except ValueError:
            found.append(f"{path.name}(읽기 실패)")
            continue
        if any(token in c and "context_mode_hook.py" not in c for c in _commands(data.get("hooks", data))):
            found.append(path.name)
    return found


def hook_wiring(home: pathlib.Path, agent: str) -> list[str]:
    """Events (of the harness bridge) that are missing from the agent's hook file."""
    rel, events = HOOK_FILES[agent]
    try:
        hooks = sync._read_json_safe(home / rel).get("hooks", {})
    except ValueError:
        return list(events)
    return [ev for ev in events if not any("context_mode_hook.py" in c for g in hooks.get(ev, []) for c in _commands(g))]


def codex_untrusted(home: pathlib.Path) -> list[str] | None:
    """Bridge hooks in codex hooks.json without a trusted_hash entry (Codex runs only trusted hooks). None: cannot tell."""
    cfg, hooks_path = home / ".codex" / "config.toml", home / ".codex" / "hooks.json"
    try:
        trusted = sync._toml_load(cfg.read_text(encoding="utf-8"), cfg).get("hooks", {}).get("state", {}) if cfg.exists() else {}
        hooks = sync._read_json_safe(hooks_path).get("hooks", {})
    except (ValueError, OSError):
        return None
    missing = []
    for ev, snake in (("PreToolUse", "pre_tool_use"), ("PostToolUse", "post_tool_use"), ("Stop", "stop")):
        for gi, group in enumerate(hooks.get(ev, [])):
            for hi, handler in enumerate(group.get("hooks", [])):
                if "context_mode_hook.py" in str(handler.get("command", "")) and "trusted_hash" not in trusted.get(f"{hooks_path}:{snake}:{gi}:{hi}", {}):
                    missing.append(snake)
    return missing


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


def probe_hook(agent: str, tmp: str) -> str:
    """Run the pinned official hook with a 20 KB file read in a temporary HOME; it must redirect to ctx_execute."""
    if bridge.find_package() is None:
        return f"공식 훅 패키지({bridge.NAME}@{bridge.PINNED})가 npm 캐시에 없음 (MCP를 한 번 실행하면 생김)"
    big = pathlib.Path(tmp) / "probe.txt"
    big.write_text("x" * 20000, encoding="utf-8")
    tool, tool_input, event = {
        "claude": ("Read", {"file_path": str(big)}, "PreToolUse"),
        "codex": ("Bash", {"command": "cat probe.txt"}, "PreToolUse"),
        "gemini": ("read_file", {"file_path": str(big)}, "BeforeTool"),
    }[agent]
    payload = {"session_id": "harness-verify", "cwd": tmp, "hook_event_name": event, "tool_name": tool, "tool_input": tool_input}
    out, status = bridge.run_official(agent, json.dumps(payload), tmp, {**os.environ, "HOME": tmp, "USERPROFILE": tmp, "CLAUDE_PROJECT_DIR": tmp})
    if out is None:
        return f"실행 실패 ({status})"
    decision, reason = bridge.decision_of(json.loads(out)) if out else (None, "")
    if decision != "deny" or "ctx_execute" not in reason:
        return "큰 파일 읽기가 차단되지 않음"
    return "OK"


def run_stats(args: argparse.Namespace) -> int:
    home = pathlib.Path(args.home).expanduser().resolve() if args.home else pathlib.Path.home()
    files = sorted((home / ".agent-harness" / bridge.NAME).glob("*.summary.json"), key=lambda f: f.stat().st_mtime, reverse=True)
    rows = [json.loads(f.read_text(encoding="utf-8")) for f in files]
    rows = [r for r in rows if not args.session or r["session"].startswith(args.session)][: args.limit]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("기록된 세션이 없습니다. (opt-in된 에이전트에서 세션이 끝나면 생깁니다)")
    for r in rows:
        calls = r["ctx_calls"]
        print(f"[{r['agent']}] 세션 {r['session']} (갱신 {r['updated_at']})")
        print("  ctx 호출: " + (", ".join(f"{k} {v}" for k, v in sorted(calls["by_tool"].items())) or "0회") + f" (작업 호출 {calls['work_calls']}회)")
        m = r["ctx_measured"]
        print("  ctx 절감: " + (f"측정 {m['matched_calls']}회, 측정 불가 {m['unmeasurable_calls']}회 | 샌드박스 {m['sandbox_bytes']} B → 반환 {m['returned_bytes']} B (순 {m['net_bytes_kept_out']} B)" if m else "측정 불가 (공식 DB 행과 1:1로 맞은 호출 없음)"))
        rp = r["replacements"]
        print(f"  훅 안내(큰 읽기·덤프 차단): {r['redirects']}회 | 출력 대체: " + (f"{rp['count']}회, 원문 {rp['original_bytes']} B → {rp['replacement_bytes']} B (순 {rp['net_bytes_kept_out']} B)" if rp else "없음"))
        if r["hook_unavailable"]:
            print(f"  공식 훅 미실행: {r['hook_unavailable']}회 (패키지 캐시 없음 또는 오류)")
    return 0


def run_verify(args: argparse.Namespace) -> int:
    specs = load_specs()
    if args.name not in specs:
        print(f"[optional-mcp] opt-in 서버가 아닙니다: {args.name}", file=sys.stderr)
        return 2
    spec = specs[args.name]
    home = pathlib.Path(args.home).expanduser().resolve() if args.home else pathlib.Path.home()
    selected = parse_agents(args.agents, spec)
    enabled = selected & set(sync.load_opt_in(home).get(args.name, {}).get("agents", []))
    problems: list[str] = []

    print(f"대상 {home}")
    for agent in sorted(selected - enabled):
        print(f"  {agent}: opt-in 꺼짐 (확인 생략)")
    if not enabled:
        print("opt-in이 켜진 에이전트가 없어 확인할 설치 구성이 없습니다.")
        return 1
    leaks = hook_references(home, args.name)
    print(f"중복 훅(공식 setup, 플러그인): {'없음 (정상)' if not leaks else ', '.join(leaks)}")
    if leaks:
        problems.append(f"공식 훅이 하네스 훅과 중복 등록됨: {', '.join(leaks)}")
    for agent in sorted(enabled):
        missing = hook_wiring(home, agent)
        print(f"  훅 연결 {agent}: {'정상' if not missing else '누락 ' + ','.join(missing) + ' (sync.py로 갱신)'}")
        if missing:
            problems.append(f"{agent} 하네스 훅 누락")
    if "codex" in enabled and (untrusted := codex_untrusted(home)):
        print(f"  Codex 신뢰 승인 필요: {','.join(untrusted)} (Codex에서 훅을 직접 승인하기 전에는 실행되지 않음)")

    runnable = []
    for agent in sorted(enabled):
        state = sync.mcp_install_state(home, args.name, spec, agent)
        print(f"  등록 {agent}: {STATE_TEXT[state]}")
        if state == "ok":
            runnable.append(agent)
        else:
            problems.append(f"{agent} 설치 구성 불일치({state})")

    if not args.no_handshake and runnable:
        # Only entries that are harness-written, unedited and equal to the registry reach this point,
        # so the command below is exactly the registry-defined launch, never a user-supplied one.
        with tempfile.TemporaryDirectory(prefix="ctxmode-verify-", ignore_cleanup_errors=True) as tmp:
            for agent in runnable:
                command, cmd_args = sync._launch(spec, agent)
                try:
                    res = handshake(command, cmd_args, probe_env(pathlib.Path(tmp)), tmp, args.timeout)
                except (OSError, TimeoutError, KeyError, ValueError, subprocess.SubprocessError) as exc:
                    print(f"  MCP 호출 {agent}: 실패 ({exc})")
                    problems.append(f"{agent} MCP 호출 실패")
                    continue
                missing = [t for t in REQUIRED_TOOLS if t not in res["tools"]]
                print(f"  MCP 호출 {agent}: {'OK' if not missing else '필수 도구 누락 ' + ','.join(missing) + ' (노출: ' + ','.join(res['tools']) + ')'} | "
                      f"{res['ms']}ms | 도구 {len(res['tools'])}개 | tools/list {res['tools_list_bytes']}B")
                if missing:
                    problems.append(f"{agent} 필수 도구 누락 (Node 버전 확인)")
    with tempfile.TemporaryDirectory(prefix="ctxmode-hook-", ignore_cleanup_errors=True) as tmp:
        for agent in sorted(enabled):
            result = probe_hook(agent, tmp)
            print(f"  공식 훅 발동 {agent}: {result}")
            if result != "OK":
                problems.append(f"{agent} 공식 훅 프로브 실패")
    if problems:
        print("검증 실패: " + "; ".join(problems))
        return 1
    print("검증 통과")
    return 0


def run_status(args: argparse.Namespace) -> int:
    home = pathlib.Path(args.home).expanduser().resolve() if args.home else pathlib.Path.home()
    opt = sync.load_opt_in(home)
    for name, spec in sorted(load_specs().items()):
        on = set(opt.get(name, {}).get("agents", []))
        print(f"{name}:")
        for agent in AGENT_CHOICES:
            if agent in spec["targets"]:
                state = sync.mcp_install_state(home, name, spec, agent)
                print(f"  {agent}: opt-in {'켜짐' if agent in on else '꺼짐'} | {STATE_TEXT[state]}")
                if agent in on:
                    missing = hook_wiring(home, agent)
                    print(f"    훅: {'연결됨' if not missing else '누락 ' + ','.join(missing)}")
        if "codex" in on and (untrusted := codex_untrusted(home)):
            print(f"  Codex 신뢰 승인 필요: {','.join(untrusted)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage opt-in MCP servers from mcp/registry.json (default: dry-run).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("enable", "disable", "verify", "status", "stats"):
        p = sub.add_parser(cmd)
        p.add_argument("--home", default=None, help="Target HOME (use a temp directory for tests).")
        if cmd == "stats":
            p.add_argument("--session", default=None, help="Session id (prefix) to show.")
            p.add_argument("--limit", type=int, default=10)
            p.add_argument("--json", action="store_true")
        if cmd in ("status", "stats"):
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
    try:
        if args.cmd == "enable":
            return run_change(args, True)
        if args.cmd == "disable":
            return run_change(args, False)
        if args.cmd == "verify":
            return run_verify(args)
        if args.cmd == "stats":
            return run_stats(args)
        return run_status(args)
    except (ValueError, OSError) as exc:
        print(f"[optional-mcp] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
