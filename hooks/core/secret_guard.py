#!/usr/bin/env python3
"""P0 Secret Guard: blocks plaintext credentials/tokens/private keys from leaking into files, commits, or external tools."""

from __future__ import annotations

import argparse
import re
import sys

from common import ctx_scripts, emit_allow, emit_block, extract_tool_info, read_payload

# High-precision patterns (avoid false positives on env-var placeholders like ${TOKEN} or [REDACTED])
SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Private Key Block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----")),
    ("GitHub Token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("GitLab PAT", re.compile(r"\bglpat-[A-Za-z0-9_\-]{16,}\b")),
    ("OpenAI / Anthropic Key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}\b")),
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b")),
    ("Inline sshpass password", re.compile(r"(?i)\bsshpass\s+-p\s+(?!\$\{?|\$env:|\[REDACTED\])\S{4,}")),
    (
        "Hardcoded Secret Assignment",
        re.compile(
            r"""(?i)\b(?:password|passwd|api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token)\b"""
            r"""\s*[:=]\s*(?:"""
            r"""["'](?!\$\{?|\$env:|\[REDACTED\]|<|YOUR_|REPLACE_|example|changeme|dummy|test|true|false|null|none)([A-Za-z0-9!@#$%^&*_\-+=.?/]{8,})["']?"""
            r"""|"""
            r"""(?!["']|\$\{?|\$env:|\[REDACTED\]|<|YOUR_|REPLACE_|example|changeme|dummy|test|true|false|null|none|os\.environ(?:\s*\[|\.get\s*\()|os\.getenv\s*\(|getpass\.getpass\s*\(|process\.env(?:\.[A-Za-z_][A-Za-z0-9_]*|\s*\[)|env::var\s*\(|System\.getenv\s*\(|\$_ENV\s*\[)([A-Za-z0-9!@#$%^&*_\-+=.?/]{8,})"""
            r""")"""
        ),
    ),
]


def detect_secret(text: str) -> str | None:
    if not text:
        return None
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return label
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Block plaintext secret leaks in agent tool calls.")
    parser.add_argument("--agent", choices=["claude", "codex", "gemini", "antigravity"], default="claude")
    parser.add_argument("--event", default="PreToolUse")
    args = parser.parse_args()

    payload = read_payload()
    if "_raw" in payload:
        # Fail-closed on malformed JSON payload for security guard
        return emit_block(args.agent, args.event, "secret-guard: malformed hook payload (fail-closed).")

    tool_name, tool_args, text = extract_tool_info(payload)
    # Every argument is still scanned (extract_tool_info). ctx_execute code and ctx_batch commands are added verbatim,
    # because the JSON form escapes quotes and hides patterns such as `api_key = '...'`.
    text = "\n".join([text, *ctx_scripts(tool_name, tool_args)])

    # Ignore read-only file reads (reading files may encounter docs/tests about patterns)
    if tool_name.lower() in {"read", "read_file", "view_file", "grep", "glob", "list_dir"}:
        return emit_allow(args.agent, args.event)

    hit = detect_secret(text)
    if hit:
        reason = (
            f"[secret-guard] Blocked potential plaintext credential ({hit}). "
            "Use environment variables (e.g. ${TOKEN}) or request_secret instead of writing credentials in plaintext."
        )
        return emit_block(args.agent, args.event, reason, ask_user=False)

    return emit_allow(args.agent, args.event)


if __name__ == "__main__":
    sys.exit(main())
