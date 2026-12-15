"""Opt-in Windows + Ubuntu-22.04 integration test. Uses only temporary homes and a local Git remote."""

import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
WSL = ["wsl.exe", "--distribution", "Ubuntu-22.04", "--exec"]


def run(*cmd, fails=False):
    result = subprocess.run([str(arg) for arg in cmd], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", env={**os.environ, "PYTHONUTF8": "1", "GIT_TERMINAL_PROMPT": "0"})
    if bool(result.returncode) != fails:
        raise AssertionError(f"{cmd}: exit {result.returncode}\n{result.stderr}\n{result.stdout[-800:]}")
    return (result.stderr + result.stdout).strip() if fails else result.stdout.strip()


def exercise(root, linux):
    remote, source = root / "remote.git", root / "source"
    win, ubuntu = root / "windows home", linux / "linux home"
    win_repo, linux_repo = root / "Windows checkout", linux / "Linux checkout"
    shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    run("git", "init", "--bare", "-b", "main", remote)
    run("git", "init", "-b", "main", source)
    git = ["git", "-C", source]
    run(*git, "remote", "add", "origin", remote)

    def publish(version):
        (source / "VERSION").write_text(version + "\n")
        base = source / "instructions/base.md"
        lines = base.read_text(encoding="utf-8").splitlines()
        lines[0] = f"# Test release {version}"
        base.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        run(*git, "add", "-A")
        run(*git, "-c", "user.name=Tester", "-c", "user.email=test@example.com", "commit", "-m", version)
        run(*git, "push", "origin", "main")
        return run(*git, "rev-parse", "HEAD")

    publish("1.0.0")
    run("git", "clone", remote, win_repo)
    run(*WSL, "git", "clone", run(*WSL, "wslpath", "-u", remote), linux_repo)
    windows = [sys.executable, "-B"]
    wsl = [*WSL, "python3", "-B"]
    installs = [(windows, win, win_repo), (wsl, ubuntu, linux_repo)]
    for python, home, repo in installs:
        run(*python, repo / "scripts/sync.py", "--apply", "--backup", "--home", home)
    native = win / ".codex/AGENTS.md"
    native.write_text("Keep this local note.\n" + native.read_text(encoding="utf-8"), encoding="utf-8")
    extra = win / ".agents/skills/autonomous-dev/local.md"
    extra.write_text("keep")

    def update(index, fails=False):
        python, home, repo = installs[index]
        other = installs[1 - index][1]
        cmd = [*python, home / ".agent-harness/hooks/auto_sync.py", "--force", "--home", home, "--peer-home", other]
        print(">", subprocess.list2cmdline([str(x) for x in cmd]), flush=True)
        result = run(*cmd, fails=fails)
        print(result, flush=True)
        if not fails:
            assert result.count("[verified]") == 2
        return result

    def check(version, sha):
        for python, home, repo in installs:
            result = run(*python, repo / "scripts/sync.py", "--check", "--home", home)
            assert f"v{version} ({sha})" in result
            run(*python, repo / "scripts/verify.py", "--installed", "--home", home)
        assert native.read_text(encoding="utf-8").startswith("Keep this local note.")
        assert extra.read_text() == "keep"

    sha = publish("1.0.1")
    preview = run(*windows, win_repo / "scripts/sync.py", "--dry-run", "--home", win, "--peer-home", ubuntu)
    assert preview.count("DRY-RUN") == 2
    assert json.loads((win / ".agent-harness/state.json").read_text())["synced_version"] == "1.0.0"
    update(0)
    check("1.0.1", sha)
    update(0)
    check("1.0.1", sha)
    sha = publish("1.0.2")
    update(1)
    check("1.0.2", sha)
    # Force a failure after the peer has already upgraded. Retry from the updated side.
    settings = win / ".gemini/settings.json"
    saved = settings.read_bytes()
    settings.write_text("{")
    sha = publish("1.0.3")
    failure = update(0, fails=True)
    assert "incomplete" in failure and f"[verified] {ubuntu} v1.0.3 ({sha})" in failure
    assert str(settings) in failure
    assert json.loads((win / ".agent-harness/state.json").read_text())["synced_version"] == "1.0.2"
    assert sha in run(*wsl, linux_repo / "scripts/sync.py", "--check", "--home", ubuntu)
    settings.write_bytes(saved)
    update(1)
    check("1.0.3", sha)
    stale = win / ".t3/workflows/cross-review.ts"
    stale.write_text("stale")
    assert "workflow:cross-review.ts" in run(*windows, win_repo / "scripts/verify.py", "--installed",
                                            "--home", win, fails=True)
    update(0)
    check("1.0.3", sha)
    sha = publish("1.0.4")
    result = run(*windows, win_repo / "scripts/bootstrap.py", "--apply", "--backup",
                 "--home", win, "--peer-home", ubuntu)
    assert result.count("[verified]") == 2
    check("1.0.4", sha)
    sha = publish("1.0.5")
    hook = run(*wsl, ubuntu / ".agent-harness/hooks/auto_sync.py", "--ttl", "0", "--agent", "codex",
               "--home", ubuntu, "--peer-home", win)
    assert json.loads(hook)["additionalContext"].count("[verified]") == 2
    check("1.0.5", sha)
    # Explicit peer targets must never silently fall back to an unpaired update.
    missing = run(*windows, win / ".agent-harness/hooks/auto_sync.py", "--force", "--home", win,
                  "--peer-home", linux / "missing home", fails=True)
    assert "Peer sync failed" in missing
    check("1.0.5", sha)
    # A dirty peer is an error even when the initiating side is up to date.
    local = win_repo / "untracked.txt"
    local.write_text("keep")
    assert "clean on main" in update(1, fails=True)
    assert local.read_text() == "keep"
    print("PASS: both directions, replay, partial failure/recovery, content drift, bootstrap, hook, missing/dirty peer")


if __name__ == "__main__":
    if os.name != "nt":
        sys.exit("Run from Windows with Ubuntu-22.04 installed.")
    with tempfile.TemporaryDirectory(prefix="paired harness ") as td:
        linux = PurePosixPath(run(*WSL, "mktemp", "-d", "/tmp/paired-harness.XXXXXXXX"))
        if linux.parent != PurePosixPath("/tmp") or not linux.name.startswith("paired-harness."):
            sys.exit("Unexpected temporary directory")
        try:
            exercise(Path(td), linux)
        finally:
            run(*WSL, "python3", "-c", "import shutil,sys; shutil.rmtree(sys.argv[1])", linux)
