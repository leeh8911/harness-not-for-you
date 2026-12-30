#!/usr/bin/env python3
"""P0 Constraint-Diff Gate: detects newly added thresholds, clamps, throws, or defensive guards in git diff and asks the agent to verify basis via design-gap-check."""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys

from common import emit_advisory, emit_allow, emit_block, extract_cwd, read_payload

# Added lines (+) that introduce new restrictions, clamps, exceptions, or magic safety thresholds
CONSTRAINT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Explicit exception throw/raise", re.compile(r"^\+[^+].*\b(?:throw\s+std::|throw\s+new\b|raise\s+(?:ValueError|RuntimeError|PermissionError))")),
    ("Numeric clamp / saturation", re.compile(r"^\+[^+].*\b(?:std::clamp|np\.clip|math\.clamp|clamp\s*\()")),
    ("Safety / limit threshold constant", re.compile(r"(?i)^\+[^+].*\b(?:safety_margin|min_clearance|max_velocity|max_speed|timeout_sec|retry_limit|robot_radius|inflation_radius)\s*[:=]\s*[\d.]")),
]

CODE_EXTENSIONS = (".py", ".cpp", ".cc", ".cxx", ".hpp", ".h", ".ts", ".tsx", ".js", ".rs", ".go", ".yaml", ".yml")
CPP_EXTENSIONS = (".cpp", ".cc", ".cxx", ".hpp", ".h")
ROBOTICS_MARKERS = ("package.xml", "CMakeLists.txt", "colcon.meta")


def resolve_gate_mode(cwd: str, hits: list[str]) -> str:
    """Return 'block' | 'advisory' | 'off' based on .agent/profile.json or robotics/C++ domain markers."""
    root = pathlib.Path(cwd)
    profile_path = root / ".agent" / "profile.json"
    if profile_path.is_file():
        try:
            mode = json.loads(profile_path.read_text(encoding="utf-8")).get("constraint_gate")
            if mode in ("block", "advisory", "off"):
                return mode
        except (OSError, ValueError):
            pass
    if any((root / marker).exists() for marker in ROBOTICS_MARKERS):
        return "block"
    if any(hit.split(":", 1)[0].endswith(CPP_EXTENSIONS) for hit in hits):
        return "block"
    return "advisory"


def get_added_constraint_hits(cwd: str) -> list[str]:
    try:
        proc = subprocess.run(
            ["git", "diff", "--unified=0", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []

    if proc.returncode != 0 or not proc.stdout:
        return []

    hits: list[str] = []
    current_file = ""
    for line in proc.stdout.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].strip()
            continue
        if not current_file.endswith(CODE_EXTENSIONS):
            continue
        # Skip test files and hook scripts themselves
        lower = current_file.lower()
        if "test" in lower or "hooks/core/" in lower:
            continue
        if not line.startswith("+") or line.startswith("+++"):
            continue
        for label, pat in CONSTRAINT_PATTERNS:
            if pat.search(line):
                hits.append(f"{current_file}: {label} -> {line[1:].strip()[:90]}")
                break
        if len(hits) >= 5:
            break
    return hits


def main() -> int:
    parser = argparse.ArgumentParser(description="Gate Stop/commit when diff adds unverified constraints.")
    parser.add_argument("--agent", choices=["claude", "codex", "gemini", "antigravity"], default="claude")
    parser.add_argument("--event", default="Stop")
    args = parser.parse_args()

    payload = read_payload()

    # Prevent infinite Stop-hook loops across all harnesses
    if payload.get("stop_hook_active") or payload.get("continuationActive"):
        return emit_allow(args.agent, args.event)

    cwd = extract_cwd(payload)
    hits = get_added_constraint_hits(cwd)
    if hits:
        mode = resolve_gate_mode(cwd, hits)
        if mode == "off":
            return emit_allow(args.agent, args.event)
        summary = "; ".join(hits[:3])
        reason = (
            "[constraint-diff-gate] New restriction/threshold/exception detected in diff "
            f"({summary}). Verify every added constraint against the design-gap-check basis table "
            "(explicit user request / external contract / reproduced failure) and drop unsupported guards before finishing."
        )
        if mode == "advisory":
            return emit_advisory(args.agent, args.event, reason)
        return emit_block(args.agent, args.event, reason, ask_user=False)

    return emit_allow(args.agent, args.event)


if __name__ == "__main__":
    sys.exit(main())
