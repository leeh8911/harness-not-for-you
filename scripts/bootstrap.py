#!/usr/bin/env python3
"""One-shot bootstrap CLI: clone/update harness-not-for-you from a Git URL and install it locally."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys

DEFAULT_REPO_URL = "https://github.com/leeh8911/harness-not-for-you.git"


def run_git(args: list[str], cwd: pathlib.Path | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Bootstrap harness-not-for-you from a Git URL.")
    parser.add_argument("--repo-url", default=DEFAULT_REPO_URL, help="Git repository URL to clone.")
    parser.add_argument("--install-dir", default=None, help="Use this clone instead of the registered or default checkout.")
    parser.add_argument("--use-current-repo", action="store_true", help="Use this script's repository directory instead of cloning.")
    parser.add_argument("--home", default=None, help="Override target HOME directory.")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--local-only", action="store_true")
    scope.add_argument("--peer-home", help="Absolute peer HOME for paired integration tests.")
    parser.add_argument("--agents", default="all")
    parser.add_argument("--only", default="all")
    parser.add_argument("--apply", action="store_true", help="Apply sync immediately (default is --dry-run).")
    parser.add_argument("--backup", action="store_true", default=True, help="Back up overwritten files (default: true).")
    args = parser.parse_args()

    home = pathlib.Path(args.home).expanduser().resolve() if args.home else pathlib.Path.home()

    if args.use_current_repo:
        repo_dir = pathlib.Path(__file__).resolve().parent.parent
    else:
        registered = home / ".agent-harness" / "state.json"
        default = home / ".harness-not-for-you"
        if not args.install_dir and registered.is_file():
            try:
                state = json.loads(registered.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                state = None
            if not isinstance(state, dict):
                print(f"Cannot read {registered}. Restore a valid JSON object before updating.", file=sys.stderr)
                return 1
            path = state.get("repo_dir")
            if isinstance(path, str) and path.strip():
                default = pathlib.Path(path)
        repo_dir = pathlib.Path(args.install_dir).expanduser().resolve() if args.install_dir else default
        if not repo_dir.exists():
            print(f"[bootstrap] Cloning {args.repo_url} -> {repo_dir}")
            res = run_git(["clone", args.repo_url, str(repo_dir)])
            if res.returncode != 0:
                print(res.stderr or res.stdout, file=sys.stderr)
                return res.returncode
        else:
            status = run_git(["status", "--porcelain"], cwd=repo_dir)
            dirty = status.returncode != 0 or bool(status.stdout.strip())
            cur_branch = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_dir).stdout.strip()
            if not dirty and cur_branch == "main":
                print(f"[bootstrap] Updating existing clean clone at {repo_dir}")
                if (run_git(["pull", "--ff-only", "origin", "main"], cwd=repo_dir).returncode or
                        run_git(["rev-parse", "HEAD"], cwd=repo_dir).stdout !=
                        run_git(["rev-parse", "origin/main"], cwd=repo_dir).stdout):
                    print("Unable to fast-forward main. Installation unchanged.", file=sys.stderr)
                    return 1
            elif args.apply:
                print("Cannot update a dirty checkout or a feature branch. Local changes preserved.", file=sys.stderr)
                return 1
            else:
                print(f"[bootstrap] Using existing clone at {repo_dir} (branch={cur_branch}, dirty={dirty})")

    sync_cmd = [
        sys.executable,
        "-B",
        str(repo_dir / "scripts" / "sync.py"),
        "--apply" if args.apply else "--dry-run",
        "--home",
        str(home),
        "--agents",
        args.agents,
        "--only",
        args.only,
    ]
    if args.apply and args.backup:
        sync_cmd.append("--backup")
    if args.local_only:
        sync_cmd.append("--local-only")
    if args.peer_home:
        sync_cmd.extend(["--peer-home", args.peer_home])

    res = subprocess.run(sync_cmd, check=False)
    return res.returncode


if __name__ == "__main__":
    raise SystemExit(main())
