#!/usr/bin/env python3
"""Automatic version-triggered harness sync hook & CLI.

Runs fast (~3ms) when within TTL, checks origin/main VERSION on SessionStart / UserPromptSubmit,
and automatically fast-forward pulls + runs sync.py --apply --backup when VERSION increases.
Always fail-open on network/git errors so it never blocks agent work.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from typing import Any

DEFAULT_TTL_SEC = 300
FETCH_TIMEOUT_SEC = 5


def parse_semver(v: str) -> tuple[int, int, int]:
    m = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)", v or "")
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _git(repo: pathlib.Path, *args: str, timeout: int = FETCH_TIMEOUT_SEC) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        check=False,
    )


def _read_state(state_path: pathlib.Path) -> dict[str, Any]:
    if not state_path.exists():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_state(state_path: pathlib.Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(state_path)


def emit_notice(agent: str, message: str | None) -> int:
    if not message:
        print("{}")
        return 0
    if agent == "antigravity":
        print(
            json.dumps(
                {"injectSteps": [{"systemMessage": {"systemMessage": message}}]},
                ensure_ascii=False,
            )
        )
    elif agent in ("claude", "codex", "gemini"):
        print(json.dumps({"additionalContext": message}, ensure_ascii=False))
    else:
        print(message)
    return 0


def check_and_sync(
    *,
    home: pathlib.Path,
    force: bool = False,
    ttl_sec: int | None = None,
    remote: str = "origin",
    branch: str = "main",
) -> str | None:
    state_path = home / ".agent-harness" / "state.json"
    state = _read_state(state_path)
    repo_str = state.get("repo_dir")
    if not repo_str:
        return None

    repo = pathlib.Path(repo_str)
    if not (repo / ".git").exists():
        return None

    now = time.time()
    effective_ttl = ttl_sec if ttl_sec is not None else int(state.get("auto_sync_ttl_sec", DEFAULT_TTL_SEC))
    last_checked = float(state.get("last_checked_at", 0))
    if not force and (now - last_checked) < effective_ttl:
        return None

    # Record check timestamp immediately to prevent repeated slow checks when offline
    state["last_checked_at"] = now
    _write_state(state_path, state)

    try:
        fetch = _git(repo, "fetch", remote, branch, "--quiet", timeout=FETCH_TIMEOUT_SEC)
    except (OSError, subprocess.SubprocessError):
        return None
    if fetch.returncode != 0:
        return None

    ver_proc = _git(repo, "show", f"{remote}/{branch}:VERSION")
    if ver_proc.returncode != 0:
        return None
    remote_version = ver_proc.stdout.strip()
    local_version = str(state.get("synced_version") or "0.0.0").strip()

    if parse_semver(remote_version) <= parse_semver(local_version):
        return None

    # Safety check: never overwrite dirty worktree or non-main feature branch
    cur_branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    dirty = bool(_git(repo, "status", "--porcelain").stdout.strip())
    if cur_branch != branch or dirty:
        return (
            f"[harness-auto-sync] New harness version v{remote_version} available "
            f"(current v{local_version}), skipped auto-pull because {repo} is on branch '{cur_branch}' or has local edits."
        )

    pull = _git(repo, "pull", "--ff-only", remote, branch, timeout=10)
    if pull.returncode != 0:
        return (
            f"[harness-auto-sync] New harness version v{remote_version} available, "
            f"but git pull --ff-only failed; sync manually from {repo}."
        )

    sync_script = repo / "scripts" / "sync.py"
    python_bin = str(state.get("python_bin") or sys.executable)
    agents = str(state.get("agents") or "all")
    components = str(state.get("components") or "all")

    cmd = [
        python_bin,
        "-B",
        str(sync_script),
        "--apply",
        "--backup",
        "--home",
        str(home),
        "--agents",
        agents,
        "--only",
        components,
        "--python-bin",
        python_bin,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    if res.returncode != 0:
        return f"[harness-auto-sync] Pulled v{remote_version} but sync.py failed (rc={res.returncode})."

    return (
        f"[harness-auto-sync] Automatically updated local agent harness "
        f"v{local_version} -> v{remote_version} from {remote}/{branch}."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-sync agent harness when origin/main VERSION increases.")
    parser.add_argument("--agent", choices=["cli", "claude", "codex", "gemini", "antigravity"], default="cli")
    parser.add_argument("--event", default="SessionStart")
    parser.add_argument("--home", default=None)
    parser.add_argument("--force", action="store_true", help="Ignore TTL and check remote immediately.")
    parser.add_argument("--ttl", type=int, default=None, help="Override check TTL in seconds.")
    args = parser.parse_args()

    # Drain stdin cleanly if invoked as a hook
    if args.agent != "cli":
        try:
            _ = sys.stdin.read()
        except OSError:
            pass

    home = pathlib.Path(args.home).expanduser().resolve() if args.home else pathlib.Path.home()
    try:
        notice = check_and_sync(home=home, force=args.force, ttl_sec=args.ttl)
    except Exception:
        # Auto-sync must ALWAYS fail-open so it never breaks a user session
        notice = None

    return emit_notice(args.agent, notice)


if __name__ == "__main__":
    raise SystemExit(main())
