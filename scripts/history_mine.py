#!/usr/bin/env python3
"""Read-only local telemetry and redacted friction-pattern miner for agent-harness.

Reads local T3 Code (statev2.sqlite), Codex (thread_history_1.sqlite), and Claude Code
(projects/*.jsonl) history to produce compact, secret-scrubbed summary reports under
~/.agent-harness/reports/ without ever copying raw prompts, paths, or credentials into Git.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import sys
from typing import Any

SECRET_REDACT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bglpat-[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"),
    re.compile(r"(?i)\bBearer\s+\S+"),
    re.compile(r"(?i)\b(?:password|passwd|api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token)\s*[:=]\s*\S+"),
    re.compile(r"[A-Za-z]:\\Users\\[A-Za-z0-9_.\-]+\\"),
    re.compile(r"/home/[A-Za-z0-9_.\-]+/"),
    re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b"),
)


def scrub(text: str, max_len: int = 120) -> str:
    if not text:
        return ""
    out = str(text)
    for pat in SECRET_REDACT_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out[:max_len]


SAFE_MCP_PREFIXES: tuple[str, ...] = (
    "mcp__context-mode__",
    "mcp__context_mode__",
    "mcp__plugin_context-mode_context-mode__",
    "mcp__context7__",
    "mcp__t3-code__",
    "mcp__playwright__",
)


def sanitize_tool_name(name: str) -> str:
    raw = str(name or "unknown").strip()
    if raw.startswith("mcp__") and not raw.startswith(SAFE_MCP_PREFIXES):
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
        return f"mcp__custom__{digest}"
    return scrub(raw, max_len=64) or "unknown"


def _dir_bytes(path: pathlib.Path) -> tuple[int, int]:
    if not path.exists():
        return 0, 0
    files, total = 0, 0
    for root, _, names in os.walk(path):
        for name in names:
            p = pathlib.Path(root) / name
            try:
                total += p.stat().st_size
                files += 1
            except OSError:
                pass
    return files, total


def mine_storage(home: pathlib.Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in (".t3", ".codex", ".claude", ".gemini", ".agent-harness"):
        files, size = _dir_bytes(home / name)
        out[name] = {"files": files, "mib": round(size / (1024 * 1024), 2)}
    csettings = home / ".claude" / "settings.json"
    retention = None
    if csettings.is_file():
        try:
            retention = json.loads(csettings.read_text(encoding="utf-8")).get("cleanupPeriodDays")
        except (OSError, ValueError):
            retention = "invalid"
    out["claude_cleanupPeriodDays"] = retention
    return out


def mine_t3(home: pathlib.Path) -> dict[str, Any]:
    db = home / ".t3" / "userdata" / "statev2.sqlite"
    if not db.is_file():
        return {"present": False}
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    cur = con.cursor()
    tables = {r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    result: dict[str, Any] = {"present": True, "size_mib": round(db.stat().st_size / (1024 * 1024), 2)}
    if "orchestration_v2_projection_runs" in tables:
        runs = cur.execute(
            "SELECT COALESCE(provider_instance_id, provider, 'unknown'), status, COUNT(*) "
            "FROM orchestration_v2_projection_runs GROUP BY 1, 2"
        ).fetchall()
        result["runs"] = {f"{scrub(str(p), 40)}:{scrub(str(s), 40)}": c for p, s, c in runs}
    if "workflow_runs" in tables:
        wf = cur.execute("SELECT status, COUNT(*) FROM workflow_runs GROUP BY 1").fetchall()
        result["workflow_runs"] = {scrub(str(s), 40): c for s, c in wf}
    if "orchestration_v2_projection_nodes" in tables:
        nodes = cur.execute(
            "SELECT kind, status, COUNT(*) FROM orchestration_v2_projection_nodes GROUP BY 1, 2"
        ).fetchall()
        result["nodes"] = {f"{scrub(str(k), 40)}:{scrub(str(s), 40)}": c for k, s, c in nodes}
    con.close()
    return result


def mine_codex(home: pathlib.Path) -> dict[str, Any]:
    db = home / ".codex" / "thread_history_1.sqlite"
    if not db.is_file():
        return {"present": False}
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    cur = con.cursor()
    tables = {r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    result: dict[str, Any] = {"present": True, "size_mib": round(db.stat().st_size / (1024 * 1024), 2)}
    if "thread_items" in tables:
        buckets: dict[str, list[Any]] = collections.defaultdict(lambda: [0, 0, 0.0])  # count, fail, sec
        for s_ms, e_ms, ijson in cur.execute(
            "SELECT started_at_ms, completed_at_ms, item_json FROM thread_items WHERE item_type='commandExecution'"
        ):
            try:
                obj = json.loads(ijson) if ijson else {}
                cmd = str(obj.get("command") or obj.get("cmd") or "").lower()
                rc = obj.get("exitCode")
                dur = ((e_ms - s_ms) / 1000.0) if (s_ms and e_ms and e_ms >= s_ms) else 0.0
                if "docker" in cmd:
                    b = "docker"
                elif "wsl" in cmd:
                    b = "wsl"
                elif "colcon" in cmd or "ros2" in cmd:
                    b = "ros2/colcon"
                elif "pytest" in cmd or "unittest" in cmd or "ctest" in cmd:
                    b = "test"
                elif "git " in cmd or "glab" in cmd or "gh " in cmd:
                    b = "git/forge"
                elif "python" in cmd:
                    b = "python"
                else:
                    b = "other"
                st = buckets[b]
                st[0] += 1
                if rc not in (None, 0):
                    st[1] += 1
                st[2] += dur
            except (ValueError, TypeError):
                pass
        result["command_buckets"] = {
            k: {"count": v[0], "failed": v[1], "total_sec": round(v[2], 1)}
            for k, v in sorted(buckets.items(), key=lambda x: -x[1][2])
        }
    con.close()
    return result


def mine_claude(home: pathlib.Path) -> dict[str, Any]:
    proj = home / ".claude" / "projects"
    if not proj.is_dir():
        return {"present": False}
    tools: collections.Counter[str] = collections.Counter()
    error_count = 0
    files = list(proj.rglob("*.jsonl"))
    for fp in files:
        try:
            for line in fp.read_text(encoding="utf-8", errors="ignore").splitlines():
                if not line.strip():
                    continue
                obj = json.loads(line)
                msg = obj.get("message") or {}
                content = msg.get("content")
                if not isinstance(content, list):
                    continue
                for blk in content:
                    if not isinstance(blk, dict):
                        continue
                    if blk.get("type") == "tool_use":
                        tools[sanitize_tool_name(str(blk.get("name") or "unknown"))] += 1
                    elif blk.get("type") == "tool_result" and blk.get("is_error"):
                        error_count += 1
        except (OSError, ValueError):
            pass
    return {
        "present": True,
        "jsonl_files": len(files),
        "top_tools": dict(tools.most_common(12)),
        "tool_errors": error_count,
    }


def collect_report(home: pathlib.Path) -> dict[str, Any]:
    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "storage": mine_storage(home),
        "t3": mine_t3(home),
        "codex": mine_codex(home),
        "claude": mine_claude(home),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Mine redacted local agent telemetry into ~/.agent-harness/reports/.")
    parser.add_argument("--home", default=None, help="Override HOME directory.")
    parser.add_argument("--write", action="store_true", help="Write report JSON to ~/.agent-harness/reports/.")
    args = parser.parse_args()

    home = pathlib.Path(args.home).expanduser().resolve() if args.home else pathlib.Path.home()
    report = collect_report(home)
    rendered = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.write:
        out_dir = home / ".agent-harness" / "reports"
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        out_path = out_dir / f"telemetry-{stamp}.json"
        out_path.write_text(rendered, encoding="utf-8", newline="\n")
        print(f"Wrote redacted telemetry report: {out_path}")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
