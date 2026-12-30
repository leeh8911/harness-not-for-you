#!/usr/bin/env python3
"""P0 Risky-Ops Guard: blocks or requires explicit user approval for destructive, history-rewriting, network-switching, or remote-service-mutating shell commands."""

from __future__ import annotations

import argparse
import re
import sys

from common import ctx_scripts, emit_allow, emit_block, extract_command, extract_tool_info, read_payload

GIT_GLOBAL_OPTS = r"(?:\s+(?:-[Cc]\s+\S+|--git-dir(?:=|\s+)\S+|--work-tree(?:=|\s+)\S+))*"

READONLY_SEARCH_PREFIX = re.compile(r"^\s*(?:grep|egrep|fgrep|rg|Select-String|findstr)\b", re.IGNORECASE)

RISKY_COMMAND_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("Destructive recursive delete (rm -rf)", re.compile(r"(?i)(?:^|[;&|]\s*|\b(?:bash|sh|zsh|dash)\b[^\n;]*\s-[a-z]*c\s+['\"])(?:sudo\s+)?rm\s+(?:-[a-z]*r[a-z]*f[a-z]*|-[a-z]*f[a-z]*r[a-z]*|-r\s+-f|-f\s+-r|--recursive\s+--force|--force\s+--recursive)\b")),
    ("Windows destructive delete (Remove-Item -Recurse -Force)", re.compile(r"(?i)\b(?:Remove-Item|ri|del|rd)\b[^\n;]*-(?:Recurse|r)\b[^\n;]*-(?:Force|fo)\b")),
    ("Workspace clean build wipe (build/install/log)", re.compile(r"(?i)(?:^|[;&|]\s*|\b(?:bash|sh|zsh|dash)\b[^\n;]*\s-[a-z]*c\s+['\"])(?:sudo\s+)?(?:rm\s+(?:-[a-z]*r[a-z]*|--recursive)|Remove-Item\b[^\n;]*-Recurse)\s+[^\n;]*\b(?:build|install|log)\b")),
    ("Git hard reset", re.compile(rf"(?i)\bgit{GIT_GLOBAL_OPTS}\s+reset\s+--hard\b")),
    ("Git force push", re.compile(rf"(?i)\bgit{GIT_GLOBAL_OPTS}\s+push\b[^\n;]*(?:--force\b|--force-with-lease\b|\s-f\b)")),
    ("Git remote branch delete", re.compile(rf"(?i)\bgit{GIT_GLOBAL_OPTS}\s+push\b[^\n;]*--delete\b")),
    ("Git direct push to main/master", re.compile(rf"(?i)\bgit{GIT_GLOBAL_OPTS}\s+push\b(?:\s+\S+)*\s+(?:main|master)(?:\s|$|[;&|])")),
    ("Git clean -fd", re.compile(rf"(?i)\bgit{GIT_GLOBAL_OPTS}\s+clean\s+-[a-z]*(?:f[a-z]*d|d[a-z]*f)[a-z]*\b")),
    ("Forge PR/MR/issue close or auto-merge", re.compile(r"(?i)\b(?:gh\s+(?:pr|issue)\s+close|glab\s+(?:mr|issue)\s+close|gh\s+pr\s+merge[^\n;]*--auto\b|glab\s+mr\s+merge[^\n;]*--auto-merge\b)")),
    ("Network interface/route mutation", re.compile(r"(?i)\b(?:nmcli\s+(?:con|connection|dev|device)\s+(?:up|down|mod|modify|add|delete)|netplan\s+apply|ip\s+(?:route|addr|link)\s+(?:add|del|change|replace|set))\b")),
    ("Systemd service mutation", re.compile(r"(?i)\b(?:sudo\s+)?systemctl\s+(?:start|stop|restart|reload|enable|disable|mask|daemon-reload)\b")),
    ("Database drop/truncate", re.compile(r"(?i)\b(?:DROP\s+(?:DATABASE|TABLE|SCHEMA)|TRUNCATE\s+TABLE)\b")),
]


def _split_shell_segments(line: str) -> list[str]:
    """Split a single shell line on unquoted command separators (&&, ||, ;, |, &)."""
    segments: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                i += 1
                buf.append(line[i])
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(line[i + 1])
            i += 2
            continue
        if line[i : i + 2] in ("&&", "||"):
            segments.append("".join(buf))
            buf.clear()
            i += 2
            continue
        if ch == ";":
            segments.append("".join(buf))
            buf.clear()
            i += 1
            continue
        if ch == "|":
            segments.append("".join(buf))
            buf.clear()
            i += 1
            continue
        if ch == "&":
            # Keep fd redirections like 2>&1, >&2, &>, <&0 inside the same segment.
            prev_ch = line[i - 1] if i > 0 else ""
            next_ch = line[i + 1] if i + 1 < n else ""
            if prev_ch in (">", "<") or next_ch == ">":
                buf.append(ch)
                i += 1
                continue
            segments.append("".join(buf))
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        segments.append("".join(buf))
    return segments


def _check_segment(segment: str) -> str | None:
    stripped = segment.strip()
    if not stripped:
        return None
    if (
        READONLY_SEARCH_PREFIX.match(stripped)
        and "$(" not in stripped
        and "`" not in stripped
        and "<(" not in stripped
        and ">(" not in stripped
    ):
        return None
    for label, pattern in RISKY_COMMAND_RULES:
        if pattern.search(stripped):
            return label
    return None


def _check_single_line(line: str) -> str | None:
    for seg in _split_shell_segments(line):
        hit = _check_segment(seg)
        if hit:
            return hit
    return None


def check_command(cmd: str) -> str | None:
    if not cmd:
        return None
    for line in cmd.splitlines():
        hit = _check_single_line(line)
        if hit:
            return hit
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
