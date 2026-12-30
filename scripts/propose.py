#!/usr/bin/env python3
"""Create a feature branch, bump VERSION, run verification + unit tests, commit, push, and open a PR/MR."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import pathlib
import re
import shutil
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def run_cmd(cmd: list[str], *, cwd: pathlib.Path = REPO_ROOT, allow_prompt: bool = False) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if not allow_prompt:
        env["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, env=env, check=False)


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:40] or "update"


def bump_semver(current: str, part: str) -> str:
    m = re.match(r"^\s*(\d+)\.(\d+)\.(\d+)\s*$", current)
    if not m:
        raise ValueError(f"Invalid VERSION format: {current!r}")
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"
    return f"{major}.{minor}.{patch}"


def compare_pr_url(remote_url: str, base: str, branch: str) -> str | None:
    url = remote_url.strip()
    if url.endswith(".git"):
        url = url[:-4]
    ssh_m = re.match(r"^git@([^:]+):(.+)$", url)
    if ssh_m:
        host, path = ssh_m.group(1), ssh_m.group(2)
        url = f"https://{host}/{path}"
    if "github.com" in url:
        return f"{url}/compare/{base}...{branch}?expand=1"
    if "gitlab" in url:
        return f"{url}/-/merge_requests/new?merge_request[source_branch]={branch}&merge_request[target_branch]={base}"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Branch, bump VERSION, test, push, and create a PR/MR for harness edits.")
    parser.add_argument("--topic", required=True, help="Short slug for the branch name (e.g. tighten-secret-guard).")
    parser.add_argument("--title", required=True, help="Commit and PR/MR title.")
    parser.add_argument("--body", default="Updated shared agent harness configuration.", help="PR/MR description.")
    parser.add_argument("--bump", choices=["patch", "minor", "major", "none"], default="patch", help="SemVer bump (default: patch).")
    parser.add_argument("--base", default="main", help="Target base branch (default: main).")
    parser.add_argument("--remote", default="origin", help="Git remote (default: origin).")
    parser.add_argument("--no-push", action="store_true", help="Commit locally on the feature branch without pushing.")
    parser.add_argument("--dry-run", action="store_true", help="Show planned branch/version actions without modifying git.")
    args = parser.parse_args()

    status = run_cmd(["git", "status", "--porcelain"]).stdout.strip()
    if not status:
        print("No local modifications to propose.", file=sys.stderr)
        return 1

    cur_branch = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
    ts = dt.datetime.now().strftime("%Y%m%d-%H%M")
    target_branch = cur_branch if cur_branch != args.base else f"harness/{slugify(args.topic)}-{ts}"

    ver_file = REPO_ROOT / "VERSION"
    cur_ver = ver_file.read_text(encoding="utf-8").strip() if ver_file.exists() else "0.1.0"
    next_ver = bump_semver(cur_ver, args.bump) if args.bump != "none" else cur_ver

    if args.dry_run:
        print(f"[DRY-RUN] branch: {cur_branch} -> {target_branch}")
        print(f"[DRY-RUN] VERSION: {cur_ver} -> {next_ver}")
        print(f"[DRY-RUN] title: {args.title}")
        return 0

    # 1. Switch to feature branch if currently on base
    if cur_branch == args.base:
        chk = run_cmd(["git", "checkout", "-b", target_branch])
        if chk.returncode != 0:
            print(chk.stderr, file=sys.stderr)
            return chk.returncode

    # 2. Bump VERSION
    if next_ver != cur_ver:
        ver_file.write_text(f"{next_ver}\n", encoding="utf-8", newline="\n")

    # 3. Hard verification gate (verify.py + unit tests)
    ver_res = run_cmd([sys.executable, "-B", str(REPO_ROOT / "scripts" / "verify.py")])
    if ver_res.returncode != 0:
        print("verify.py failed; aborting commit:\n" + ver_res.stdout + ver_res.stderr, file=sys.stderr)
        return ver_res.returncode

    test_env = os.environ.copy()
    test_env["HARNESS_PROPOSE_RUNNING"] = "1"
    test_res = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        env=test_env,
        check=False,
    )
    if test_res.returncode != 0:
        print("Unit tests failed; aborting commit:\n" + test_res.stdout + test_res.stderr, file=sys.stderr)
        return test_res.returncode

    mjs_tests = sorted(str(p.relative_to(REPO_ROOT)) for p in (REPO_ROOT / "tests").glob("*.test.mjs"))
    if mjs_tests:
        node_bin = shutil.which("node")
        if not node_bin:
            print("Node.js not found; cannot run workflow tests: " + ", ".join(mjs_tests), file=sys.stderr)
            return 1
        node_res = subprocess.run(
            [node_bin, "--test", *mjs_tests],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            env=test_env,
            check=False,
        )
        if node_res.returncode != 0:
            print("Node workflow tests failed; aborting commit:\n" + node_res.stdout + node_res.stderr, file=sys.stderr)
            return node_res.returncode

    # 4. Stage & commit
    run_cmd(["git", "add", "-A"])
    commit_msg = f"{args.title} (v{next_ver})" if next_ver != cur_ver else args.title
    cmt = run_cmd(["git", "commit", "-m", commit_msg])
    if cmt.returncode != 0:
        print(cmt.stderr or cmt.stdout, file=sys.stderr)
        return cmt.returncode

    sha = run_cmd(["git", "rev-parse", "--short", "HEAD"]).stdout.strip()
    print(f"Committed {sha} on branch {target_branch} (VERSION={next_ver})")

    if args.no_push:
        return 0

    # 5. Push branch
    push = run_cmd(["git", "push", "-u", args.remote, target_branch])
    if push.returncode != 0:
        print("git push failed:\n" + push.stderr, file=sys.stderr)
        return push.returncode

    remote_url = run_cmd(["git", "remote", "get-url", args.remote]).stdout.strip()

    # 6. Create PR/MR via gh or glab if available; otherwise emit compare link
    if "github.com" in remote_url and shutil.which("gh"):
        pr = run_cmd(
            ["gh", "pr", "create", "--base", args.base, "--head", target_branch, "--title", commit_msg, "--body", args.body]
        )
        if pr.returncode == 0:
            print(f"PR created: {pr.stdout.strip()}")
            return 0
        print(f"gh pr create failed ({pr.stderr.strip()}); falling back to compare URL.", file=sys.stderr)
    elif "gitlab" in remote_url and shutil.which("glab"):
        mr = run_cmd(
            ["glab", "mr", "create", "--target-branch", args.base, "--source-branch", target_branch, "--title", commit_msg, "--description", args.body, "--yes"]
        )
        if mr.returncode == 0:
            print(f"MR created: {mr.stdout.strip()}")
            return 0
        print(f"glab mr create failed ({mr.stderr.strip()}); falling back to compare URL.", file=sys.stderr)

    url = compare_pr_url(remote_url, args.base, target_branch)
    if url:
        print(f"Open PR/MR: {url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
