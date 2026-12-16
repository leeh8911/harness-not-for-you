#!/usr/bin/env python3
"""Opt-in bridge to the pinned context-mode hook, plus a per-session usage ledger.

Runs only where the agent is switched on with scripts/optional_mcp.py AND its MCP entry is still the unedited,
harness-written, pinned one (see `installed`). Anything else (switched off, entry deleted, disabled, edited,
unreadable) makes the bridge do nothing: no redirect, no replacement, no official hook run, no ledger.
It calls the official hook (`hook.mjs`) of the pinned package that is already in the npm cache, never downloads or
installs anything, and fails open: any missing piece, error, timeout, or non-JSON answer leaves the tool call alone.

Events: PreToolUse/BeforeTool (official redirect to ctx_*), PostToolUse/AfterTool (official output replacement
and ctx call accounting), Stop/SessionEnd (response boundary). Only tool names and byte counts are recorded, never
commands, paths, prompts, or output. The existing secret/risky-ops guards are separate hooks and are not touched.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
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

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

from common import CTX_TOOL

PINNED = "2.2.20"  # keep equal to mcp/registry.json (tests enforce it)
NAME = "context-mode"
AGENT_ID = {"claude": "claude-code", "codex": "codex", "gemini": "gemini"}
PLUGIN_PREFIX = "mcp__plugin_context-mode_context-mode__"
CLAUDE_PREFIX = "mcp__context-mode__"
REPLACE_TRIGGER_BYTES = 4096  # upstream REPLACE_TRIGGER_BYTES: smaller output is never replaced
HOOK_TIMEOUT_SEC = 5
WORK_TOOLS = ("execute", "batch", "index", "search")
SANDBOX_TOOLS = ("execute", "batch", "index")  # tools whose output stays in the sandbox, so savings apply
ROW_KINDS = ("cmd", "index")  # official event kinds written by ctx_execute/ctx_batch/ctx_search and ctx_index


def harness_dir() -> pathlib.Path:
    return pathlib.Path.home() / ".agent-harness"


def digest(value: Any) -> str:
    """Same ownership digest as scripts/sync.py (_digest); a test keeps the two equal."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _json(path: pathlib.Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(path.name)
    return data


def _under(path: str | None, cwd: str | None) -> bool:
    """True when `cwd` is `path` or inside it."""
    if not path or not cwd:
        return False
    norm = lambda p: os.path.normcase(os.path.realpath(p))  # noqa: E731
    a, b = norm(path), norm(cwd)
    return b == a or b.startswith(a.rstrip("\\/") + os.sep)


def installed(agent: str, cwd: str | None = None) -> bool:
    """True only when the agent's MCP entry for context-mode is the unedited one this harness wrote (digest equal
    to state.json), pinned to PINNED, and not switched off in the agent's own settings. Unsure means False."""
    try:
        home = pathlib.Path.home()
        opt = _json(harness_dir() / "state.json")["optional_mcp"][NAME]
        if agent not in opt["agents"]:
            return False
        managed = opt["managed"][agent]
        if agent == "codex":
            if tomllib is None:
                return False
            cfg = home / ".codex" / "config.toml"
            text = cfg.read_text(encoding="utf-8")
            table = (tomllib.loads(text).get("mcp_servers") or {}).get(NAME)
            block = re.search(rf"\n?^# BEGIN AGENT-HARNESS OPT-IN MCP {NAME}\n([\s\S]*?)^# END AGENT-HARNESS OPT-IN MCP {NAME}\n?", text, re.MULTILINE)
            if not isinstance(table, dict) or not block or digest({"effective": table, "text": block.group(1).strip()}) != managed:
                return False
        else:
            settings_path = home / ".claude.json" if agent == "claude" else home / ".gemini" / "settings.json"
            settings = _json(settings_path)
            table = settings["mcpServers"][NAME]
            if not isinstance(table, dict) or digest(table) != managed:
                return False
            if agent == "gemini":
                mcp = settings.get("mcp") if isinstance(settings.get("mcp"), dict) else {}
                if NAME in (mcp.get("excluded") or []) or (mcp.get("allowed") and NAME not in mcp["allowed"]):
                    return False
            else:
                for root, project in (settings.get("projects") or {}).items():
                    if _under(root, cwd) and isinstance(project, dict) and NAME in (project.get("disabledMcpServers") or []):
                        return False
        return f"{NAME}@{PINNED}" in (table.get("args") or [])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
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


def official_rows(agent: str, session: str, call_id: str | None, tool: str, returned: int, cwd: str | None) -> list[tuple[str, int]]:
    """Rows (claim key, sandbox_bytes) the official MCP server wrote for exactly this call, or [].

    A row counts only with a proof that it belongs to this agent session and project: its session_id equals the
    agent's session id (Codex, and Claude when the server sees CLAUDE_CODE_SESSION_ID), or its call_id equals the
    hook's tool_use_id (Claude). Gemini rows are keyed by the server process (`mcp:<id>`), which the hook cannot tie to
    a session, so they never match. The row's worktree must contain the hook's cwd. No time window, no guessing."""
    found: list[tuple[str, int]] = []
    sql = ("SELECT seq, sandbox_bytes, worktree FROM events WHERE agent=? AND tool=? AND returned_bytes=? "
           f"AND kind IN ({','.join('?' * len(ROW_KINDS))}) AND ")
    for db in glob.glob(str(pathlib.Path.home() / ".context-mode" / "projects" / "*" / "context.db")):
        try:
            con = sqlite3.connect(f"file:{pathlib.Path(db).as_posix()}?mode=ro", uri=True, timeout=1)
            try:
                rows = con.execute(sql + "session_id=?", (AGENT_ID[agent], f"ctx_{tool}", returned, *ROW_KINDS, session)).fetchall()
                if call_id:
                    rows += con.execute(sql + "call_id=?", (AGENT_ID[agent], f"ctx_{tool}", returned, *ROW_KINDS, call_id)).fetchall()
            finally:
                con.close()
        except sqlite3.Error:
            continue
        seen = set()
        for seq, sandbox, worktree in rows:
            if seq not in seen and _under(worktree, cwd):
                seen.add(seq)
                found.append((f"{pathlib.Path(db).parent.name}:{seq}", int(sandbox)))
    return found


def cwd_tag(cwd: str | None) -> str:
    return hashlib.sha256(os.path.normcase(os.path.realpath(cwd or "")).encode("utf-8")).hexdigest()[:12] if cwd else ""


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
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(event, separators=(",", ":")) + "\n")


def since(events: list[dict[str, Any]], boundary: str, label: str | None = None) -> list[dict[str, Any]] | None:
    """Events after the last `turn` (response end) or the last `mark` with this label. None: no such boundary."""
    index = None
    for i, e in enumerate(events):
        if e.get("k") == boundary and (boundary == "turn" or e.get("label") == label):
            index = i
    if index is None:
        return events if boundary == "turn" else None
    return events[index + 1:]


def summarize(events: list[dict[str, Any]]) -> dict[str, Any]:
    by_tool: dict[str, int] = {}
    ctx = [e for e in events if e.get("k") == "ctx"]
    for e in ctx:
        by_tool[e["t"]] = by_tool.get(e["t"], 0) + 1
    matched = [e for e in ctx if e.get("s") is not None]
    repl = [e for e in events if e.get("k") == "replace"]
    sandbox = sum(e["s"] for e in matched)
    returned = sum(e["r"] for e in matched)
    return {
        "ctx_calls": {"by_tool": by_tool, "work_calls": sum(by_tool.get(t, 0) for t in WORK_TOOLS)},
        "ctx_measured": {
            "matched_calls": len(matched),
            "unmeasurable_calls": sum(1 for e in ctx if e["t"] in SANDBOX_TOOLS and e.get("s") is None),
            "sandbox_bytes": sandbox,
            "returned_bytes": returned,
            "net_bytes_kept_out": sandbox - returned,
        } if matched or any(e["t"] in SANDBOX_TOOLS for e in ctx) else None,
        "redirects": sum(1 for e in events if e.get("k") == "redirect"),
        "replacements": {
            "count": len(repl),
            "original_bytes": sum(e["o"] for e in repl),
            "replacement_bytes": sum(e["n"] for e in repl),
            "net_bytes_kept_out": sum(e["o"] - e["n"] for e in repl),
        } if repl else None,
        "hook_unavailable": sum(1 for e in events if e.get("k") == "unavailable"),
    }


def handle(agent: str, event: str, raw: str) -> str:
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    cwd = str(payload.get("cwd") or "") or None
    if not installed(agent, cwd):
        return ""
    session = str(payload.get("session_id") or "")
    ledger = ledger_path(agent, session) if session else None
    tool = str(payload.get("tool_name") or "")
    ctx_match = CTX_TOOL.match(tool)
    now_ms = int(time.time() * 1000)

    if event in ("Stop", "SessionEnd"):
        if ledger and ledger.exists():
            append_event(ledger, {"k": "turn", "ts": now_ms})
        return ""

    post = event in ("PostToolUse", "AfterTool")
    response = payload.get("tool_response")
    if post and not ctx_match and text_bytes(response) <= REPLACE_TRIGGER_BYTES:
        return ""  # short output: nothing to replace, nothing journaled
    if ledger and not ledger.exists():
        append_event(ledger, {"k": "meta", "agent": agent, "session": session, "cwd": cwd_tag(cwd), "ts": now_ms})

    if post and ctx_match and ledger:
        returned = text_bytes(response)
        claimed = {e.get("claim") for e in read_events(ledger) if e.get("claim")}
        call_id = str(payload.get("tool_use_id") or "") or None
        rows = [r for r in official_rows(agent, session, call_id, ctx_match.group(1), returned, cwd) if r[0] not in claimed]
        entry: dict[str, Any] = {"k": "ctx", "t": ctx_match.group(1), "ts": now_ms, "r": returned}
        if len(rows) == 1:
            entry.update({"claim": rows[0][0], "s": rows[0][1]})
        append_event(ledger, entry)

    out, status = run_official(agent, raw, cwd)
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
        out = handle(args.agent, args.event, raw)
        if out:
            sys.stdout.buffer.write((out + "\n").encode("utf-8"))
    except Exception:  # noqa: BLE001 - a bridge problem must never block the agent
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
