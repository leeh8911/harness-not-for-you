#!/usr/bin/env python3
"""Automatic version-triggered harness sync hook & CLI.

Runs fast (~3ms) when within TTL, checks origin/main VERSION on SessionStart / UserPromptSubmit,
and automatically fast-forward pulls + runs sync.py --apply --backup when VERSION increases.
Hooks report errors without blocking agent work. The CLI returns a nonzero status.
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
    peer_home: str | None = None,
    local_only: bool = False,
) -> str | None:
    state_path = home / ".agent-harness" / "state.json"
    state = _read_state(state_path)
    repo_str = state.get("repo_dir")
    if not repo_str:
        raise RuntimeError("Installation state missing. Bootstrap this environment first.")

    repo = pathlib.Path(repo_str)
    if not (repo / ".git").exists():
        raise RuntimeError("The recorded checkout is unavailable.")

    now = time.time()
    effective_ttl = ttl_sec if ttl_sec is not None else int(state.get("auto_sync_ttl_sec", DEFAULT_TTL_SEC))
    last_checked = float(state.get("last_checked_at", 0))
    if not force and (now - last_checked) < effective_ttl:
        return None

    # Record check timestamp immediately to prevent repeated slow checks when offline
    state["last_checked_at"] = now
    _write_state(state_path, state)

    fetch = _git(repo, "fetch", remote, branch, "--quiet", timeout=FETCH_TIMEOUT_SEC)
    if fetch.returncode != 0:
        raise RuntimeError("Could not fetch the release. Installation unchanged.")

    ver_proc = _git(repo, "show", f"{remote}/{branch}:VERSION")
    if ver_proc.returncode != 0:
        raise RuntimeError("Cannot read the release VERSION.")
    remote_version = ver_proc.stdout.strip()
    local_version = str(state.get("synced_version") or "0.0.0").strip()

    if parse_semver(remote_version) < parse_semver(local_version):
        raise RuntimeError("Remote version is older than the installation. Refusing downgrade.")
    if not force and remote_version == local_version:
        return None

    # Safety check: never overwrite dirty worktree or non-main feature branch
    cur_branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    status = _git(repo, "status", "--porcelain")
    if cur_branch != branch or status.returncode or status.stdout.strip():
        raise RuntimeError(
            f"[harness-auto-sync] New harness version v{remote_version} available "
            f"(current v{local_version}), skipped auto-pull because {repo} is on branch '{cur_branch}' or has local edits."
        )

    target = _git(repo, "rev-parse", f"{remote}/{branch}").stdout.strip()
    pull = _git(repo, "merge", "--ff-only", target, timeout=10)
    if pull.returncode or _git(repo, "rev-parse", "HEAD").stdout.strip() != target:
        raise RuntimeError("Checkout cannot fast-forward to the exact release. Local commits were preserved.")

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
    if peer_home:
        cmd.extend(["--peer-home", peer_home])
    if local_only:
        cmd.append("--local-only")
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                         env={**os.environ, "PYTHONUTF8": "1"}, check=False)
    verified = [s for s in res.stdout.splitlines() if s.startswith("[verified]")]
    if res.returncode != 0:
        errors = [s for s in res.stderr.splitlines() if s.startswith(("[peer]", "[sync]"))]
        details = " ".join([*verified, *errors])
        raise RuntimeError(f"v{remote_version} sync incomplete. {details} Retry with --force.")

    return "\n".join([f"[harness-auto-sync] v{local_version} -> v{remote_version} from {remote}/{branch}.", *verified])


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-sync agent harness when origin/main VERSION increases.")
    parser.add_argument("--agent", choices=["cli", "claude", "codex", "gemini", "antigravity"], default="cli")
    parser.add_argument("--event", default="SessionStart")
    parser.add_argument("--home", default=None)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--peer-home", help="Absolute peer HOME for paired integration tests.")
    scope.add_argument("--local-only", action="store_true", help="Update only this installation.")
    parser.add_argument("--force", action="store_true", help="Reconcile and verify even at the current version.")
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
        notice = check_and_sync(home=home, force=args.force, ttl_sec=args.ttl,
                                peer_home=args.peer_home, local_only=args.local_only)
    except Exception as exc:
        # Hooks report problems without blocking the session. The update CLI must fail.
        notice = f"[harness-auto-sync] {exc}"
        if args.agent == "cli":
            print(notice, file=sys.stderr)
            return 1

    return emit_notice(args.agent, notice)


if __name__ == "__main__":
    raise SystemExit(main())
