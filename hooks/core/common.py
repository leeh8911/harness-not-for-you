"""Shared stdin/stdout adapter for Claude Code, Codex, Gemini CLI, and Antigravity hooks."""

from __future__ import annotations

import json
import sys
from typing import Any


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

    # Claude Code & Codex: exit code 2 blocks tool/stop and surfaces reason to the model
    print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    print(reason, file=sys.stderr)
    return 2
