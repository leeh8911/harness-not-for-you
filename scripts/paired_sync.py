"""Coordinate two native installs. Only the initiating sync.py discovers a peer."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


DEFAULT_DISTRO = "Ubuntu-22.04"
DISTRO = DEFAULT_DISTRO
IGNORED_DISTROS = {"docker-desktop", "docker-desktop-data"}
STATE = Path(".agent-harness") / "state.json"


def _list_wsl_distros() -> list[str]:
    listing = subprocess.run(["wsl.exe", "--list", "--quiet"], capture_output=True)
    if listing.returncode:
        return []
    raw = listing.stdout.decode("utf-16-le" if b"\x00" in listing.stdout else "utf-8-sig", errors="replace")
    names = []
    for line in raw.splitlines():
        name = line.strip().lstrip("\ufeff").replace("\x00", "").strip()
        if name and name.lower() not in IGNORED_DISTROS:
            names.append(name)
    return names


def resolve_wsl_distro(preferred: str | None = None) -> list[str]:
    """Return candidate WSL distros in priority order (explicit -> env -> Ubuntu-22.04 -> others)."""
    available = _list_wsl_distros()
    if not available:
        return []
    ordered: list[str] = []
    for cand in (preferred, os.environ.get("HARNESS_WSL_DISTRO"), DISTRO):
        if cand and cand in available and cand not in ordered:
            ordered.append(cand)
    for name in available:
        if name not in ordered:
            ordered.append(name)
    return ordered


def output(cmd, cwd=None):
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if proc.returncode:
        # Do not relay transport diagnostics that may include credential-bearing URLs.
        raise RuntimeError(f"{Path(cmd[0]).name} {cmd[1]} failed (exit {proc.returncode})")
    return proc.stdout.decode("utf-8-sig").strip()


def git(repo, *args):
    return output(["git", *args], cwd=repo)


def require_clean_main(repo):
    if git(repo, "branch", "--show-current") != "main" or git(repo, "status", "--porcelain"):
        raise RuntimeError(f"{repo}: working tree must be clean on main. Local changes were preserved.")


def peer_command(peer_home, preferred_distro: str | None = None):
    # Use the distribution's default account, not an account name embedded in the repository.
    script = str(Path(__file__).resolve())
    if os.name == "nt" and shutil.which("wsl.exe"):
        candidates = resolve_wsl_distro(preferred_distro)
        if not candidates:
            return None
        for distro in candidates:
            wsl = ["wsl.exe", "--distribution", distro, "--exec"]
            target_home = peer_home
            if not target_home:
                try:
                    target_home = output([*wsl, "printenv", "HOME"])
                except RuntimeError:
                    continue
                exists = subprocess.run([*wsl, "test", "-f", f"{target_home}/.agent-harness/state.json"])
                if exists.returncode == 1:
                    continue
                if exists.returncode:
                    raise RuntimeError(f"Cannot inspect the WSL installation ({distro})")
            translated = output([*wsl, "wslpath", "-u", script])
            return [*wsl, "python3", "-B", "-X", "utf8", translated, target_home]
        return None
    wsl_distro = os.environ.get("WSL_DISTRO_NAME", "").strip()
    if wsl_distro and wsl_distro.lower() not in IGNORED_DISTROS and shutil.which("powershell.exe"):
        win_home = peer_home or output([
            "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; [Environment]::GetFolderPath('UserProfile')",
        ])
        state = Path(output(["wslpath", "-u", win_home])) / STATE
        if not state.is_file():
            return None
        python = json.loads(state.read_text(encoding="utf-8"))["python_bin"]
        return [output(["wslpath", "-u", python]), "-B", "-X", "utf8",
                output(["wslpath", "-w", script]), win_home]
    return None


def sync_peer(repo, home, peer_home, apply, show_diff=False):
    state_path = home / STATE
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    required = bool(peer_home or state.get("paired"))
    cmd = peer_command(peer_home, preferred_distro=state.get("peer_distro"))
    if cmd:
        sha = git(repo, "rev-parse", "HEAD")
        version = (repo / "VERSION").read_text(encoding="utf-8").strip()
        if apply:
            require_clean_main(repo)
            if sha != git(repo, "rev-parse", "origin/main"):
                raise RuntimeError("Source is not at origin/main. Update the release checkout first.")
        mode = "apply" if apply else ("diff" if show_diff else "preview")
        proc = subprocess.run([*cmd, sha, version, mode], stdin=subprocess.DEVNULL)
        if proc.returncode:
            raise RuntimeError(f"Peer sync failed (exit {proc.returncode}). Resolve the error and rerun the same update.")
        if apply:
            require_clean_main(repo)
            if git(repo, "rev-parse", "HEAD") != sha:
                raise RuntimeError("Source changed during the peer update. Retry from the current release.")
        return True
    if required:
        raise RuntimeError("Paired installation is unavailable. Restore interop and the peer state, then retry.")
    print("[sync] No paired installation detected. Updating this environment only.")
    return False


def receive(home_arg, sha, version, mode):
    home = Path(home_arg)
    if not home.is_absolute():
        raise RuntimeError("Expected an absolute native peer home")
    state_path = home / STATE
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if state.get("agents", "all") != "all" or state.get("components", "all") != "all":
        raise RuntimeError("Peer uses a partial installation. Preserve it with --local-only or configure a full install.")
    repo = Path(state["repo_dir"])
    print(f"[peer] {home} v{state.get('synced_version')} -> v{version} ({sha})", flush=True)
    if mode == "apply":
        require_clean_main(repo)
        if git(repo, "rev-parse", "HEAD") != sha:
            git(repo, "fetch", "--quiet", "origin", "main")
            if git(repo, "rev-parse", "FETCH_HEAD") != sha:
                raise RuntimeError("Peer origin/main differs from the requested release. Retry from the latest main.")
            git(repo, "merge", "--ff-only", sha)
        require_clean_main(repo)
        if git(repo, "rev-parse", "HEAD") != sha or (repo / "VERSION").read_text().strip() != version:
            raise RuntimeError("Peer release identity mismatch")
        script = repo / "scripts" / "sync.py"
    else:
        # Preview the initiating source even if the peer still has the previous release.
        script = Path(__file__).with_name("sync.py")
    cmd = [state["python_bin"], "-B", "-X", "utf8", str(script), "--home", str(home),
           "--local-only", "--paired", "--backup", "--apply" if mode == "apply" else "--dry-run"]
    if mode == "diff":
        cmd.append("--diff")
    subprocess.run(cmd, check=True, cwd=repo)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(receive(*sys.argv[1:]))
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"[peer] {exc}")
