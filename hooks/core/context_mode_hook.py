#!/usr/bin/env python3
"""Opt-in bridge to the pinned context-mode hook, plus a per-session usage ledger.

Runs only for agents switched on with scripts/optional_mcp.py. It calls the official hook (`hook.mjs`) of the
pinned package that is already in the npm cache, never downloads or installs anything, and fails open: any
missing piece, error, timeout, or non-JSON answer leaves the tool call untouched.

Events: PreToolUse/BeforeTool (official redirect to ctx_*), PostToolUse/AfterTool (official output replacement
and ctx call accounting), Stop/SessionEnd (write the session summary). Only tool names and byte counts are
recorded, never commands, paths, prompts, or output.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from typing import Any

PINNED = "2.2.20"  # keep equal to mcp/registry.json (tests enforce it)
NAME = "context-mode"
AGENT_ID = {"claude": "claude-code", "codex": "codex", "gemini": "gemini"}
PLUGIN_PREFIX = "mcp__plugin_context-mode_context-mode__"
CLAUDE_PREFIX = "mcp__context-mode__"
REPLACE_TRIGGER_BYTES = 4096  # upstream REPLACE_TRIGGER_BYTES: smaller output is never replaced
HOOK_TIMEOUT_SEC = 5
MATCH_WINDOW_MS = HOOK_TIMEOUT_SEC * 1000  # the hook runs right after the call, so its official row is at most this old
WORK_TOOLS = ("execute", "batch", "index", "search")
SANDBOX_TOOLS = ("execute", "batch", "index")  # tools whose output stays in the sandbox, so savings apply
CTX_TOOL = re.compile(r"^mcp__?(?:plugin_context-mode_)?context[-_]mode__?ctx_([a-z]+)$")


def harness_dir() -> pathlib.Path:
    return pathlib.Path.home() / ".agent-harness"


def enabled_for(agent: str) -> bool:
    try:
        state = json.loads((harness_dir() / "state.json").read_text(encoding="utf-8"))
        return agent in state["optional_mcp"][NAME]["agents"]
    except (OSError, ValueError, KeyError, TypeError):
        return False


def cache_roots() -> list[pathlib.Path]:
    roots = [os.environ.get("npm_config_cache"), os.environ.get("NPM_CONFIG_CACHE")]
    if os.name == "nt":
        roots.append(str(pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "npm-cache"))
    roots.append(str(pathlib.Path.home() / ".npm"))
    return [pathlib.Path(r) for r in roots if r]


def find_package() -> pathlib.Path | None:
    for root in cache_roots():
        for hit in glob.glob(str(root / "_npx" / "*" / "node_modules" / NAME / "package.json")):
            pkg = pathlib.Path(hit).parent
            try:
                if json.loads((pkg / "package.json").read_text(encoding="utf-8")).get("version") == PINNED and (pkg / "hook.mjs").is_file():
                    return pkg
            except (OSError, ValueError):
                continue
    return None


def text_bytes(value: Any) -> int:
    """UTF-8 bytes of the text fields a model would read in a tool response."""
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, list):
        return sum(text_bytes(v) for v in value)
    if isinstance(value, dict):
        parts = [value[k] for k in ("stdout", "stderr", "llmContent", "output", "content", "result", "text") if k in value]
        return sum(text_bytes(p) for p in parts) if parts else len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
    return len(str(value).encode("utf-8"))


def run_official(agent: str, raw: str, cwd: str | None, env: dict[str, str] | None = None) -> tuple[str | None, str]:
    """Return (stdout, status). stdout None means: do nothing."""
    pkg = find_package()
    if pkg is None:
        return None, "unavailable"
    node = shutil.which("node")
    if node is None:
        return None, "no-node"
    try:
        proc = subprocess.run(
            [node, str(pkg / "hook.mjs"), "--agent", AGENT_ID[agent]],
            input=raw.encode("utf-8"), capture_output=True, timeout=HOOK_TIMEOUT_SEC,
            cwd=cwd if cwd and os.path.isdir(cwd) else None, env=env, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None, "error"
    out = proc.stdout.decode("utf-8", "replace").strip()
    if proc.returncode != 0:
        return None, "error"
    if out:
        try:
            if not isinstance(json.loads(out), dict):
                return None, "error"
        except ValueError:
            return None, "error"
    return out, "ok"


def decision_of(out: dict[str, Any]) -> tuple[str | None, str]:
    inner = out.get("hookSpecificOutput")
    if isinstance(inner, dict):
        return inner.get("permissionDecision"), str(inner.get("permissionDecisionReason") or "")
    return out.get("decision"), str(out.get("reason") or "")


def official_rows(agent: str, session: str, tool: str, returned: int, now_ms: int) -> list[tuple[str, int, bool]]:
    """Rows (claim key, sandbox_bytes, is_this_agent_session) the official MCP server wrote for this call.

    The server keys rows by the agent session when the agent passes it (Codex) and by its own process (`mcp:<id>`) otherwise."""
    found: list[tuple[str, int, bool]] = []
    dbs = sorted(glob.glob(str(pathlib.Path.home() / ".context-mode" / "projects" / "*" / "context.db")), key=os.path.getmtime, reverse=True)
    for db in dbs[:5]:
        try:
            con = sqlite3.connect(f"file:{pathlib.Path(db).as_posix()}?mode=ro", uri=True, timeout=1)
            try:
                rows = con.execute(
                    "SELECT seq, sandbox_bytes, session_id FROM events WHERE kind='cmd' AND tool=? AND agent=? "
                    "AND returned_bytes=? AND (session_id=? OR session_id LIKE 'mcp:%') AND created_at>=?",
                    (f"ctx_{tool}", AGENT_ID[agent], returned, session, now_ms - MATCH_WINDOW_MS),
                ).fetchall()
            finally:
                con.close()
        except sqlite3.Error:
            continue
        found += [(f"{pathlib.Path(db).parent.name}:{seq}", int(sb), sid == session) for seq, sb, sid in rows]
    return found


def ledger_path(agent: str, session: str) -> pathlib.Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session)[:80]
    return harness_dir() / NAME / f"{agent}-{safe}.jsonl"


def read_events(path: pathlib.Path) -> list[dict[str, Any]]:
    events = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                events.append(item)
    except OSError:
        pass
    return events


def append_event(path: pathlib.Path, event: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, separators=(",", ":")) + "\n")


def summarize(agent: str, session: str, events: list[dict[str, Any]]) -> dict[str, Any]:
    by_tool: dict[str, int] = {}
    ctx = [e for e in events if e.get("k") == "ctx"]
    for e in ctx:
        by_tool[e["t"]] = by_tool.get(e["t"], 0) + 1
    matched = [e for e in ctx if e.get("s") is not None]
    repl = [e for e in events if e.get("k") == "replace"]
    sandbox = sum(e["s"] for e in matched)
    returned = sum(e["r"] for e in matched)
    return {
        "schema": 1,
        "agent": agent,
        "session": session,
        "package": f"{NAME}@{PINNED}",
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "scope": "this agent session only (hook-observed executions)",
        "ctx_calls": {"by_tool": by_tool, "work_calls": sum(by_tool.get(t, 0) for t in WORK_TOOLS)},
        "ctx_measured": {
            "matched_calls": len(matched),
            "unmeasurable_calls": sum(1 for e in ctx if e["t"] in SANDBOX_TOOLS and e.get("s") is None),
            "sandbox_bytes": sandbox,
            "returned_bytes": returned,
            "net_bytes_kept_out": sandbox - returned,
        } if matched else None,
        "redirects": sum(1 for e in events if e.get("k") == "redirect"),
        "replacements": {
            "count": len(repl),
            "original_bytes": sum(e["o"] for e in repl),
            "replacement_bytes": sum(e["n"] for e in repl),
            "net_bytes_kept_out": sum(e["o"] - e["n"] for e in repl),
        } if repl else None,
        "hook_unavailable": sum(1 for e in events if e.get("k") == "unavailable"),
    }


def write_summary(agent: str, session: str, path: pathlib.Path) -> None:
    summary = summarize(agent, session, read_events(path))
    target = path.with_suffix(".summary.json")
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)


def handle(agent: str, event: str, raw: str) -> str:
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    session = str(payload.get("session_id") or "")
    ledger = ledger_path(agent, session) if session else None
    tool = str(payload.get("tool_name") or "")
    ctx_match = CTX_TOOL.match(tool)
    now_ms = int(time.time() * 1000)

    if event in ("Stop", "SessionEnd"):
        if ledger and ledger.exists():
            write_summary(agent, session, ledger)
        return ""

    post = event in ("PostToolUse", "AfterTool")
    response = payload.get("tool_response")
    if post and not ctx_match and text_bytes(response) <= REPLACE_TRIGGER_BYTES:
        return ""  # short output: nothing to replace, nothing journaled

    if post and ctx_match and ledger:
        shown = response.get("returnDisplay") if agent == "gemini" and isinstance(response, dict) else None
        returned = text_bytes(response if shown is None else shown)  # Gemini wraps llmContent; returnDisplay is the server's text
        claimed = {e.get("claim") for e in read_events(ledger) if e.get("claim")}
        rows = [r for r in official_rows(agent, session, ctx_match.group(1), returned, now_ms) if r[0] not in claimed]
        rows = [r for r in rows if r[2]] or rows
        entry: dict[str, Any] = {"k": "ctx", "t": ctx_match.group(1), "ts": now_ms, "r": returned}
        if len(rows) == 1 and rows[0][1] > 0:
            entry.update({"claim": rows[0][0], "s": rows[0][1]})
        append_event(ledger, entry)

    out, status = run_official(agent, raw, str(payload.get("cwd") or "") or None)
    if out is None:
        if ledger:
            append_event(ledger, {"k": "unavailable", "why": status, "ts": now_ms})
        return ""
    if agent == "claude":
        out = out.replace(PLUGIN_PREFIX, CLAUDE_PREFIX)
    parsed = json.loads(out) if out else {}

    if ledger and out and not ctx_match:
        decision, reason = decision_of(parsed)
        if not post and decision == "deny":
            append_event(ledger, {"k": "redirect", "t": tool, "ts": now_ms})
        elif post:
            inner = parsed.get("hookSpecificOutput") if isinstance(parsed.get("hookSpecificOutput"), dict) else {}
            new = text_bytes(inner["updatedToolOutput"]) if "updatedToolOutput" in inner else (len(reason.encode("utf-8")) if decision == "deny" else None)
            if new is not None:
                append_event(ledger, {"k": "replace", "t": tool, "ts": now_ms, "o": text_bytes(response), "n": new})
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Opt-in context-mode hook bridge.")
    parser.add_argument("--agent", choices=sorted(AGENT_ID), required=True)
    parser.add_argument("--event", required=True)
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        if enabled_for(args.agent):
            out = handle(args.agent, args.event, raw)
            if out:
                sys.stdout.buffer.write((out + "\n").encode("utf-8"))
    except Exception:  # noqa: BLE001 - a bridge problem must never block the agent
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
