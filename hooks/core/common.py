"""Shared stdin/stdout adapter for Claude Code, Codex, Gemini CLI, and Antigravity hooks."""

from __future__ import annotations

import json
import re
import sys
from typing import Any

# context-mode MCP tool names: Claude mcp__context-mode__ctx_x (plugin: mcp__plugin_context-mode_context-mode__ctx_x),
# Codex mcp__context_mode__ctx_x, Gemini mcp_context-mode_ctx_x.
CTX_TOOL = re.compile(r"^mcp__?(?:plugin_context-mode_)?context[-_]mode__?ctx_([a-z]+)$")
CTX_RUNNERS = ("execute", "batch")  # tools that run caller-supplied code or commands


def ctx_scripts(name: str, args: dict[str, Any]) -> list[str]:
    """Shell/code text a ctx_execute (code) or ctx_batch (commands) call would run; [] for any other tool."""
    hit = CTX_TOOL.match(name or "")
    if not hit or hit.group(1) not in CTX_RUNNERS:
        return []
    out: list[str] = []
    code = args.get("code")
    if isinstance(code, str) and code.strip():
        out.append(code)
    commands = args.get("commands")
    for item in commands if isinstance(commands, list) else []:
        cmd = item.get("command") if isinstance(item, dict) else item
        if isinstance(cmd, str) and cmd.strip():
            out.append(cmd)
    return out


def read_payload() -> dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {"_raw": raw}


def extract_tool_info(payload: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
    """Return (tool_name, tool_args_dict, combined_text_to_inspect)."""
    # Antigravity camelCase format: {"toolCall": {"name": ..., "args": {...}}, ...}
    if isinstance(payload.get("toolCall"), dict):
        tc = payload["toolCall"]
        name = str(tc.get("name") or "")
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    else:
        # Claude Code / Codex / Gemini CLI snake_case format
        name = str(payload.get("tool_name") or payload.get("toolName") or "")
        args = payload.get("tool_input") or payload.get("toolInput") or payload.get("input") or {}
        if not isinstance(args, dict):
            args = {"raw": str(args)}

    # Also capture user prompt text if invoked on UserPromptSubmit / PreInvocation
    prompt = str(
        payload.get("prompt")
        or payload.get("user_prompt")
        or payload.get("lastUserInput")
        or ""
    )

    chunks: list[str] = []
    if prompt:
        chunks.append(prompt)
    for key in (
        "command",
        "CommandLine",
        "cmd",
        "content",
        "Content",
        "new_string",
        "Replacement",
        "body",
        "message",
        "description",
        "text",
        "patch",
    ):
        val = args.get(key)
        if isinstance(val, str) and val:
            chunks.append(val)
    if not chunks and args:
        chunks.append(json.dumps(args, ensure_ascii=False))

    return name, args, "\n".join(chunks)


def extract_command(args: dict[str, Any]) -> str:
    for key in ("command", "CommandLine", "cmd"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def extract_cwd(payload: dict[str, Any]) -> str:
    cwd = payload.get("cwd") or payload.get("working_directory")
    if isinstance(cwd, str) and cwd.strip():
        return cwd.strip()
    ws = payload.get("workspacePaths")
    if isinstance(ws, list) and ws and isinstance(ws[0], str):
        return ws[0]
    return "."


def emit_allow(agent: str, event: str) -> int:
    if agent == "antigravity":
        if event == "PreToolUse":
            print(json.dumps({"decision": "allow"}))
        elif event == "Stop":
            print(json.dumps({"decision": "allow"}))
        else:
            print("{}")
    elif agent == "gemini":
        if event in ("BeforeTool", "PreToolUse"):
            print(json.dumps({"decision": "allow"}))
        else:
            print("{}")
    else:
        # Claude Code / Codex: empty stdout + exit 0 means allow
        print("{}")
    return 0


def emit_advisory(agent: str, event: str, message: str) -> int:
    """Allow the call and attach a non-blocking notice. Never blocks: always returns 0.

    Claude gets `additionalContext` (the model sees it) plus `systemMessage` (the user sees it). Codex and Gemini get
    `systemMessage` only, because their PreToolUse/BeforeTool contracts do not guarantee `additionalContext`.
    ASCII-escaped JSON keeps the output independent of the host's stdout encoding."""
    if agent == "antigravity":
        out: dict[str, Any] = {"decision": "allow", "reason": message}
    elif agent == "gemini":
        out = {"decision": "allow", "systemMessage": message}
    elif agent == "codex":
        out = {"systemMessage": message}
    else:
        out = {"systemMessage": message, "hookSpecificOutput": {"hookEventName": event, "additionalContext": message}}
    print(json.dumps(out, ensure_ascii=True))
    return 0


def emit_block(agent: str, event: str, reason: str, *, ask_user: bool = False) -> int:
    if agent == "antigravity":
        if event == "Stop":
            print(json.dumps({"decision": "continue", "reason": reason}, ensure_ascii=False))
        else:
            decision = "ask" if ask_user else "deny"
            print(json.dumps({"decision": decision, "reason": reason}, ensure_ascii=False))
        return 0

    if agent == "gemini":
        decision = "ask" if ask_user else "deny"
        print(json.dumps({"decision": decision, "reason": reason}, ensure_ascii=False))
        return 0

    if agent == "claude" and ask_user and event == "PreToolUse":
        # Claude Code native PreToolUse ask protocol prompts the user and permits execution once approved.
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "ask",
                        "permissionDecisionReason": reason,
                    }
                },
                ensure_ascii=False,
            )
        )
        return 0

    # Claude Code (hard deny / Stop) & Codex: exit code 2 blocks tool/stop and surfaces reason to the model
    print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    print(reason, file=sys.stderr)
    return 2
