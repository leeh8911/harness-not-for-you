#!/usr/bin/env python3
"""P0 Risky-Ops Guard: blocks or requires explicit user approval for destructive, history-rewriting, network-switching, or remote-service-mutating shell commands."""

from __future__ import annotations

import argparse
import re
import sys

from common import ctx_scripts, emit_allow, emit_block, extract_command, extract_tool_info, read_payload

RISKY_COMMAND_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("Destructive recursive delete (rm -rf)", re.compile(r"(?i)(?:^|[;&|]\s*)(?:sudo\s+)?rm\s+(?:-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|-r\s+-f|-f\s+-r)\b")),
    ("Windows destructive delete (Remove-Item -Recurse -Force)", re.compile(r"(?i)\b(?:Remove-Item|ri|del|rd)\b[^\n;]*-(?:Recurse|r)\b[^\n;]*-(?:Force|fo)\b")),
    ("Workspace clean build wipe (build/install/log)", re.compile(r"(?i)\b(?:rm\s+-rf|Remove-Item\b[^\n;]*-Recurse)\s+[^\n;]*\b(?:build|install|log)\b")),
    ("Git hard reset", re.compile(r"(?i)\bgit\s+reset\s+--hard\b")),
    ("Git force push", re.compile(r"(?i)\bgit\s+push\b[^\n;]*(?:--force\b|--force-with-lease\b|\s-f\b)")),
    ("Git clean -fd", re.compile(r"(?i)\bgit\s+clean\s+-[a-z]*f[a-z]*d\b")),
    ("Network interface/route mutation", re.compile(r"(?i)\b(?:nmcli\s+(?:con|connection|dev|device)\s+(?:up|down|mod|modify|add|delete)|netplan\s+apply|ip\s+(?:route|addr|link)\s+(?:add|del|change|replace|set))\b")),
    ("Systemd service mutation", re.compile(r"(?i)\b(?:sudo\s+)?systemctl\s+(?:start|stop|restart|reload|enable|disable|mask|daemon-reload)\b")),
    ("Database drop/truncate", re.compile(r"(?i)\b(?:DROP\s+(?:DATABASE|TABLE|SCHEMA)|TRUNCATE\s+TABLE)\b")),
]


def check_command(cmd: str) -> str | None:
    if not cmd:
        return None
    for label, pattern in RISKY_COMMAND_RULES:
        if pattern.search(cmd):
            return label
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Require explicit approval for risky shell operations.")
    parser.add_argument("--agent", choices=["claude", "codex", "gemini", "antigravity"], default="claude")
    parser.add_argument("--event", default="PreToolUse")
    args = parser.parse_args()

    payload = read_payload()
    if "_raw" in payload:
        return emit_block(args.agent, args.event, "risky-ops-guard: malformed hook payload (fail-closed).")

    tool_name, tool_args, _ = extract_tool_info(payload)
    cmd = extract_command(tool_args)
    hit = check_command(cmd)
    for script in ctx_scripts(tool_name, tool_args):  # ctx_execute code / ctx_batch commands run in a shell too
        hit = hit or check_command(script) or next((h for line in script.splitlines() if (h := check_command(line.strip()))), None)
    if hit:
        reason = (
            f"[risky-ops-guard] High-risk operation detected: {hit}. "
            "Explain the rationale and impact clearly and obtain explicit user approval before running."
        )
        return emit_block(args.agent, args.event, reason, ask_user=True)

    return emit_allow(args.agent, args.event)


if __name__ == "__main__":
    sys.exit(main())
