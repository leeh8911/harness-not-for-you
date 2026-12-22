#!/usr/bin/env python3
"""Storage Advisor (advisory only, fail-open): warns before commands that create large data on the system drive.

Never blocks. Reads only the command text and fast local filesystem facts (disk usage, path existence); it never runs
`docker` or any other external command. Per-machine settings live in ~/.agent-harness/storage.json (see the
storage-policy skill): {"bulk_root": str | {"windows": str, "wsl": str}, "min_free_gb": number, "paths": {...}}.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Callable

from common import emit_advisory, emit_allow, extract_command, extract_cwd, extract_tool_info, read_payload

DEFAULT_MIN_FREE_GB = 20.0
GB = 1024**3

SEGMENT_SPLIT = re.compile(r"\|\||&&|[;|&\n]")
TOKEN = re.compile(r"\"[^\"]*\"|'[^']*'|\S+")
PREFIXES = {"sudo", "time", "env", "exec", "nohup", "command"}
WRAPPERS = {"wsl", "bash", "sh", "zsh", "cmd", "powershell", "pwsh"}  # may carry the real command as a later token

PREFIX_VALUE_OPTS = {  # sudo/env options that take a separate value
    "-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "--user", "--group", "--host", "--prompt", "--chdir", "--unset",
}
BUILDX_VALUE_OPTS = {"--builder"}
COLCON_VALUE_OPTS = {"--log-base", "--log-level"}
PIP_EXE = re.compile(r"^pip\d*(?:\.\d+)?$")
PY_EXE = re.compile(r"^(?:python|py)\d*(?:\.\d+)?$")
WSL_VALUE_OPTS = {"-d", "--distribution", "-u", "--user", "--cd", "--distribution-id"}
HELP_FLAGS = {"--help", "-h", "-help", "--version", "-version", "-V"}
FFMPEG_INFO_FLAGS = {
    "-formats", "-muxers", "-demuxers", "-codecs", "-decoders", "-encoders", "-bsfs", "-protocols", "-filters", "-pix_fmts",
    "-sample_fmts", "-layouts", "-colors", "-devices", "-sources", "-sinks", "-hwaccels", "-buildconf", "-license", "-L",
}
SHELL_VALUE_OPTS = {"--rcfile", "--init-file", "-o", "+o", "-O", "+O"}
RUN_VALUE_OPTS = {  # every `docker run` option that takes a separate value (so the value is not mistaken for the image)
    "--add-host", "-a", "--attach", "--annotation", "--blkio-weight", "--blkio-weight-device", "--cap-add", "--cap-drop",
    "--cgroup-parent", "--cgroupns", "--cidfile", "--cpu-period", "--cpu-quota", "--cpu-rt-period", "--cpu-rt-runtime", "-c",
    "--cpu-shares", "--cpus", "--cpuset-cpus", "--cpuset-mems", "--detach-keys", "--device", "--device-cgroup-rule",
    "--device-read-bps", "--device-read-iops", "--device-write-bps", "--device-write-iops", "--dns", "--dns-option",
    "--dns-search", "--domainname", "--entrypoint", "-e", "--env", "--env-file", "--expose", "--gpus", "--group-add",
    "--health-cmd", "--health-interval", "--health-retries", "--health-start-interval", "--health-start-period",
    "--health-timeout", "-h", "--hostname", "--ip", "--ip6", "--ipc", "--isolation", "--kernel-memory", "-l", "--label",
    "--label-file", "--link", "--link-local-ip", "--log-driver", "--log-opt", "--mac-address", "-m", "--memory",
    "--memory-reservation", "--memory-swap", "--memory-swappiness", "--mount", "--name", "--network", "--net",
    "--network-alias", "--net-alias", "--oom-score-adj", "--pid", "--pids-limit", "--platform", "-p", "--publish", "--pull",
    "--restart", "--runtime", "--security-opt", "--shm-size", "--stop-signal", "--stop-timeout", "--storage-opt", "--sysctl",
    "--tmpfs", "-u", "--user", "--userns", "--uts", "--ulimit", "-v", "--volume", "--volume-driver", "--volumes-from",
    "-w", "--workdir",
}
COMPOSE_RUN_VALUE_OPTS = {
    "-e", "--env", "--env-from-file", "-u", "--user", "-w", "--workdir", "-p", "--publish", "-v", "--volume", "--name",
    "--entrypoint", "-l", "--label", "--cap-add", "--cap-drop",
}
PURPOSES = ("sim_results", "cache", "reports", "docker_outputs")
# Which purpose paths a command kind writes to; the setup notice appears when none of them can be resolved.
KIND_PURPOSES = {
    "ros2_bag": ("sim_results",),
    "ffmpeg": ("reports", "sim_results"),
    "colcon_build": (),  # build/install/log stay in the workspace; only the system drive free space is checked
    "pkg_install": ("cache",),
    "docker_run": ("docker_outputs", "cache"),
    "docker_build": ("docker_outputs", "cache"),
    "docker_pull": ("docker_outputs", "cache"),
    "compose_up": ("docker_outputs", "cache"),
    "compose_build": ("docker_outputs", "cache"),
    "compose_run": ("docker_outputs", "cache"),
}
DOCKER_VALUE_OPTS = {"-H", "--host", "--context", "-c", "--config", "-l", "--log-level"}
COMPOSE_VALUE_OPTS = {"-f", "--file", "-p", "--project-name", "--profile", "--env-file", "--project-directory", "--ansi", "--parallel"}
BUILD_VALUE_OPTS = {
    "-f", "--file", "-t", "--tag", "--build-arg", "--target", "--platform", "--cache-from", "--cache-to", "-o", "--output",
    "--progress", "--secret", "--ssh", "--label", "--network", "--add-host", "--builder", "--iidfile", "--metadata-file",
    "--build-context", "--provenance", "--sbom", "--shm-size", "-m", "--memory", "--ulimit", "--security-opt",
}
DRIVE_RELATIVE = re.compile(r"^[A-Za-z]:(?![\\/])")
WIN_DRIVE = re.compile(r"^([A-Za-z]):[\\/]+(.*)$")  # drive + separator only: `D:bags` is drive-relative, not absolute
WSL_MOUNT = re.compile(r"^/mnt/([A-Za-z])(?:/(.*))?$")


def host_path(raw: str, windows: bool) -> str:
    """Translate a Windows drive path <-> WSL /mnt/<drive> path so one config works from both sides."""
    raw = os.path.expanduser(raw.strip())
    if windows:
        m = WSL_MOUNT.match(raw)
        return f"{m.group(1).upper()}:\\" + (m.group(2) or "").replace("/", "\\") if m else raw
    m = WIN_DRIVE.match(raw)
    return f"/mnt/{m.group(1).lower()}/" + m.group(2).replace("\\", "/") if m else raw


def load_config(home: Path) -> tuple[dict[str, Any], bool]:
    """Return (config, broken). Missing file -> ({}, False); unreadable or non-object JSON -> ({}, True)."""
    path = home / ".agent-harness" / "storage.json"
    if not path.is_file():
        return {}, False
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}, True
    return (data, False) if isinstance(data, dict) else ({}, True)


def bulk_root_setting(cfg: dict[str, Any], windows: bool) -> str | None:
    """The configured `bulk_root` text for this host, before any path translation."""
    raw = cfg.get("bulk_root")
    if isinstance(raw, dict):
        pick = raw.get("windows") if windows else (raw.get("wsl") or raw.get("linux"))
        raw = pick or raw.get("windows") or raw.get("wsl") or raw.get("linux")
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def is_drive_relative(raw: str) -> bool:
    """`D:bags` / `C:` : a drive letter without a separator. Neither a subfolder of anything nor an absolute path."""
    return bool(DRIVE_RELATIVE.match(raw.strip()))


def resolve_bulk_root(cfg: dict[str, Any], windows: bool) -> str | None:
    raw = bulk_root_setting(cfg, windows)
    return None if raw is None or is_drive_relative(raw) else host_path(raw, windows)


def path_settings(cfg: dict[str, Any]) -> dict[str, str]:
    """Purpose -> configured text (the purpose name itself when unset or not a non-empty string)."""
    configured = cfg.get("paths") if isinstance(cfg.get("paths"), dict) else {}
    return {
        purpose: configured[purpose].strip() if isinstance(configured.get(purpose), str) and configured[purpose].strip() else purpose
        for purpose in PURPOSES
    }


def min_free_gb(cfg: dict[str, Any]) -> float:
    val = cfg.get("min_free_gb")
    return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0 else DEFAULT_MIN_FREE_GB


def is_dir(path: str) -> bool:
    try:
        return os.path.isdir(path)
    except OSError:
        return False


def norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def under(path: str, root: str) -> bool:
    p, r = norm(path), norm(root)
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


def exe_name(token: str) -> str:
    base = re.split(r"[\\/]", token.strip("\"'"))[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


def split_segments(cmd: str) -> list[str]:
    """Split a command line at `;`, `|`, `||`, `&`, `&&` and newlines that are outside quotes.

    `echo "a && docker run x"` stays one segment. With an unbalanced quote the whole line is split naively instead."""
    segments: list[str] = []
    cur: list[str] = []
    quote = ""
    i = 0
    while i < len(cmd):
        c = cmd[i]
        if quote:
            cur.append(c)
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
            cur.append(c)
        elif c in ";\n&|":
            segments.append("".join(cur))
            cur = []
            i += 1 if cmd[i + 1:i + 2] == c and c in "&|" else 0
        else:
            cur.append(c)
        i += 1
    if quote:
        return SEGMENT_SPLIT.split(cmd)
    segments.append("".join(cur))
    return segments


def command_token_lists(cmd: str, depth: int = 0) -> list[list[str]]:
    """Token lists of every command in `cmd`, with `sudo`/`env` prefixes removed and launcher payloads
    (`wsl -- bash -lc "..."`, `cmd /c ...`) expanded into the commands they run."""
    out: list[list[str]] = []
    for seg in split_segments(cmd or ""):
        tokens = [t.strip("\"'") for t in TOKEN.findall(seg)]
        while tokens and (tokens[0] in PREFIXES or re.match(r"^\w+=", tokens[0])):
            prefix = tokens.pop(0)
            while prefix in PREFIXES and tokens and tokens[0].startswith("-"):  # `sudo -E -u root`, `env -i`, `sudo --`
                if tokens.pop(0) in PREFIX_VALUE_OPTS and tokens:
                    tokens.pop(0)
        inner = wrapped_command(exe_name(tokens[0]), tokens[1:]) if tokens and exe_name(tokens[0]) in WRAPPERS else []
        if inner and depth < 8:
            # re-parse the payload as text: a quoted `-c "docker run x && ls"` becomes separate commands again
            out.extend(command_token_lists(" ".join(inner), depth + 1))
        elif tokens:
            out.append(tokens)
    return out


def wrapped_command(wrapper: str, args: list[str]) -> list[str]:
    """The command a launcher runs: after `wsl [opts] [--]`, or the payload after a shell's `-c`/`-lc` (`cmd /c`,
    `powershell -Command`). [] when no command is found, so e.g. `bash script.sh` is not mistaken for one."""
    if wrapper == "wsl":
        i = 0
        while i < len(args):
            if args[i] in ("--", "-e", "--exec"):
                return args[i + 1:]
            if not args[i].startswith("-"):
                return args[i:]
            i += 2 if args[i] in WSL_VALUE_OPTS else 1
        return []
    if wrapper in ("cmd", "powershell", "pwsh"):
        pattern = re.compile(r"^/[ck]$" if wrapper == "cmd" else r"^-(?:c|command)$", re.I)
        return next((args[i + 1:] for i, a in enumerate(args) if pattern.match(a)), [])
    i = 0  # bash/sh/zsh: `-c` must be an option; the first positional argument is a script file and ends option parsing
    while i < len(args):
        if re.match(r"^-[A-Za-z]*c$", args[i]):
            return args[i + 1:]
        if not args[i].startswith(("-", "+")):
            return []
        i += 2 if args[i] in SHELL_VALUE_OPTS else 1
    return []


def pre_command_args(args: list[str], value_opts: set[str]) -> list[str]:
    """Options before the first positional argument (image or service name); what follows belongs to the container.

    In a clustered short flag the first value-taking letter ends the cluster: text after it is that option's value
    (`-uapp`), and only when nothing follows (`-itv`, `-u`) does the next argument supply it."""
    short_values = {o[1] for o in value_opts if len(o) == 2}
    i = 0
    while i < len(args) and args[i].startswith("-"):
        arg = args[i]
        i += 2 if arg in value_opts or short_cluster_wants_next(arg, short_values) else 1
    return args[:i]


def short_cluster_wants_next(arg: str, short_values: set[str]) -> bool:
    """True for `-u` / `-itv`: the first value-taking letter is the last character, so the next argument is its value."""
    if arg.startswith("--") or not arg[1:2].isalpha():
        return False
    for pos, letter in enumerate(arg[1:], 1):
        if letter in short_values:
            return pos == len(arg) - 1
        if not letter.isalpha():
            return False
    return False


def is_true_flag(arg: str, name: str) -> bool:
    """`--rm` or `--rm=true` (Docker boolean flags also accept `=1`/`=t`); `--rm=false` does not enable it."""
    if arg == name:
        return True
    head, sep, value = arg.partition("=")
    return head == name and bool(sep) and value.lower() in ("true", "t", "1")


def is_help_or_version(kind: str, args: list[str]) -> bool:
    """Help/version/listing calls print text and write nothing.

    `docker -h` is a hostname, so Docker kinds only accept the long `--help`. For `docker run` / `compose run` only an
    option placed before the image or service counts: `docker run ubuntu tool --help` still creates a container.
    ffmpeg's listing flags (`-formats`, `-codecs`, ...) only count without an input (`-i`)."""
    if kind in ("docker_run", "compose_run"):
        opts = RUN_VALUE_OPTS if kind == "docker_run" else COMPOSE_RUN_VALUE_OPTS
        return "--help" in pre_command_args(args, opts)
    if kind.startswith(("docker", "compose")):
        return "--help" in args
    if kind == "ffmpeg" and "-i" not in args and any(a in FFMPEG_INFO_FLAGS for a in args):
        return True
    return any(a in HELP_FLAGS for a in args)


def skip_options(args: list[str], value_opts: set[str]) -> list[str]:
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in value_opts else 1
    return args[i:]


def classify(tokens: list[str]) -> tuple[str, list[str]] | None:
    """Return (kind, args after the sub-command) for large-output commands, else None."""
    if not tokens:
        return None
    exe, rest = exe_name(tokens[0]), tokens[1:]
    if exe == "ros2":
        return ("ros2_bag", rest[2:]) if rest[:2] == ["bag", "record"] else None
    if exe == "colcon":
        return ("colcon_build", rest) if skip_options(rest, COLCON_VALUE_OPTS)[:1] == ["build"] else None
    if exe == "ffmpeg":
        return "ffmpeg", rest
    if exe in ("conda", "mamba", "micromamba"):
        return ("pkg_install", rest) if skip_options(rest, set())[:1] == ["install"] else None
    if exe == "uv":
        return ("pkg_install", rest) if rest[:2] == ["pip", "install"] else None
    if PIP_EXE.match(exe) or (PY_EXE.match(exe) and rest[:2] == ["-m", "pip"]):
        pip_args = rest[2:] if PY_EXE.match(exe) else rest
        return ("pkg_install", pip_args) if skip_options(pip_args, set())[:1] == ["install"] else None
    if exe == "docker-compose":
        sub = skip_options(rest, COMPOSE_VALUE_OPTS)
    elif exe == "docker":
        sub = skip_options(rest, DOCKER_VALUE_OPTS)
        if sub[:1] == ["compose"]:
            sub = skip_options(sub[1:], COMPOSE_VALUE_OPTS)
        else:
            if sub[:1] in (["container"], ["image"], ["buildx"], ["builder"]):
                inner = skip_options(sub[1:], BUILDX_VALUE_OPTS)  # `docker buildx --builder mine build ...`
                if inner[:1] in (["run"], ["build"], ["pull"]):
                    sub = inner
            kind = {"run": "docker_run", "build": "docker_build", "pull": "docker_pull"}.get(sub[0]) if sub else None
            return (kind, sub[1:]) if kind else None
    else:
        return None
    kind = {"up": "compose_up", "build": "compose_build", "run": "compose_run"}.get(sub[0]) if sub else None
    return (kind, sub[1:]) if kind else None


def option_value(args: list[str], names: tuple[str, ...]) -> str | None:
    for i, a in enumerate(args):
        if a in names and i + 1 < len(args):
            return args[i + 1]
        for n in names:
            if n.startswith("--") and a.startswith(n + "="):
                return a[len(n) + 1:]
    return None


def build_context(args: list[str]) -> str | None:
    positional: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("-"):
            i += 2 if a in BUILD_VALUE_OPTS else 1
        else:
            positional.append(a)
            i += 1
    return positional[-1] if positional else None


def command_hints(kind: str, args: list[str], cwd: str, sim_results: str | None, windows: bool) -> list[str]:
    hints: list[str] = []
    if kind in ("docker_run", "compose_run"):
        # only Docker's own options count: `docker run ubuntu tool --rm` passes --rm to the tool, not to Docker
        own = pre_command_args(args, RUN_VALUE_OPTS if kind == "docker_run" else COMPOSE_RUN_VALUE_OPTS)
        keeps_container = any(is_true_flag(a, "--rm") for a in own) or any(a.startswith("--restart") for a in own)
    if kind in ("docker_run", "compose_run") and not keeps_container:
        label = "docker run" if kind == "docker_run" else "docker compose run"
        hints.append(f"`{label}`에 `--rm`이 없습니다. 일회성 컨테이너는 `--rm`으로 종료 시 정리하세요(쓰기 레이어 누적 방지).")
    if kind in ("docker_build", "compose_build") and any(a in ("--no-cache", "--no-cache=true") for a in args):
        hints.append("`--no-cache`는 레이어 캐시를 매번 새로 만들어 BuildKit 캐시를 빠르게 불리고 빌드도 느려집니다. 꼭 필요한 경우에만 쓰세요.")
    if kind == "docker_build":
        ctx = build_context(args)
        ctx_dir = os.path.join(cwd, ctx) if ctx else ""
        if ctx and is_dir(ctx_dir):
            dockerfile = option_value(args, ("-f", "--file"))
            candidates = [os.path.join(ctx_dir, ".dockerignore")]
            if dockerfile:
                candidates.append(os.path.join(cwd, dockerfile) + ".dockerignore")
            if not any(os.path.isfile(c) for c in candidates):
                hints.append(f"빌드 컨텍스트 `{ctx}`에 `.dockerignore`가 없습니다. build/install/log, 데이터, .git 등이 컨텍스트로 복사되어 캐시가 커질 수 있습니다.")
    if kind == "ros2_bag" and sim_results:
        out = option_value(args, ("-o", "--output"))
        if not out or not under(os.path.join(cwd, host_path(out, windows)), sim_results):
            hints.append(f"`ros2 bag record` 출력이 설정된 sim_results 경로(`{sim_results}`) 밖입니다. mcap은 `-o`로 그 아래를 지정하세요.")
    return hints


def is_absolute_setting(raw: str) -> bool:
    """True for `D:\\x` / `D:/x`, a POSIX/WSL absolute path, a UNC path, or `~`; false for a bulk_root-relative name
    (including drive-relative `D:bags`, which depends on that drive's current directory)."""
    return bool(WIN_DRIVE.match(raw)) or raw.startswith(("/", "\\\\", "~"))


def resolve_paths(cfg: dict[str, Any], bulk_root: str | None, windows: bool) -> dict[str, str | None]:
    """Purpose -> host path. Relative entries (default: the purpose name) live under bulk_root, absolute ones are used as
    given (Windows <-> WSL translated). None when a relative entry has no bulk_root to hang off, or when the entry is a
    drive-relative path such as `C:reports`."""
    out: dict[str, str | None] = {}
    for purpose, raw in path_settings(cfg).items():
        if is_drive_relative(raw):  # would make os.path.join() drop bulk_root on Windows: unusable, never guessed
            out[purpose] = None
        elif is_absolute_setting(raw):
            out[purpose] = host_path(raw, windows)
        else:
            out[purpose] = os.path.join(bulk_root, raw) if bulk_root else None
    return out


def existing_ancestor(path: str) -> str | None:
    """Nearest existing directory at or above `path` (None when even the drive root is missing)."""
    cur = path
    while not is_dir(cur):
        parent = os.path.dirname(cur.rstrip("\\/")) or None
        if parent is None or parent == cur:
            return None
        cur = parent
    return cur


def detect_wsl() -> bool:
    if sys.platform == "win32":
        return False
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        return "microsoft" in Path("/proc/version").read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        return False


def wsl_mount_of(path: str) -> str | None:
    """`/mnt/<drive>` that `path` lives on, or None when `path` is not under a WSL drive mount."""
    m = WSL_MOUNT.match(path.replace("\\", "/"))
    return f"/mnt/{m.group(1)}" if m else None


def is_leftover_mountpoint(mount: str, stat_fn: Callable[[str], Any] = os.stat) -> bool:
    """True when `mount` is an empty directory left behind after the drive was detached.

    A mounted Windows drive has its own st_dev; a leftover directory shares the device of its parent `/mnt`."""
    try:
        return stat_fn(mount).st_dev == stat_fn("/mnt").st_dev
    except OSError:
        return False


def location_problem(label: str, path: str, *, strict: bool, wsl: bool, stat_fn: Callable[[str], Any]) -> tuple[str | None, str | None]:
    """Return (problem message, directory to measure free space on); the first is None when the location is usable.

    `strict` locations (bulk_root) must exist as given; others may be created on demand, so the nearest existing
    parent is checked instead."""
    probe = path if strict else existing_ancestor(path)
    mount = wsl_mount_of(path) if wsl else None
    if probe is None or (strict and not is_dir(path)) or (mount and not is_dir(mount)):
        return (f"외부 저장소 {label}(`{path}`)에 접근할 수 없습니다. 외장 드라이브 연결 여부를 확인하고, 연결 전에는 C 드라이브로 임의 우회하지 마세요.", None)
    if mount and is_leftover_mountpoint(mount, stat_fn):
        return (f"외부 저장소 {label}(`{path}`)의 `{mount}`가 마운트되지 않은 빈 디렉터리입니다. 외장 드라이브가 분리된 것으로 보이니 다시 연결하고, 그 전에는 임의로 우회하지 마세요.", None)
    return None, probe


def system_anchors(windows: bool) -> list[str]:
    """Paths whose free space matters: the Windows system drive, or in WSL both `/` and the Windows C drive (`/mnt/c`).

    WSL's own disk image lives on C:, so `/` having room says nothing about C: itself."""
    if windows:
        return [os.environ.get("SystemDrive", "C:") + "\\"]
    return ["/", "/mnt/c"] if is_dir("/mnt/c") else ["/"]


def advise(
    cmd: str,
    cwd: str,
    home: Path,
    *,
    windows: bool | None = None,
    disk_usage: Callable[[str], Any] = shutil.disk_usage,
    anchors: list[str] | None = None,
    wsl: bool | None = None,
    stat_fn: Callable[[str], Any] = os.stat,
) -> list[str]:
    """Advisory lines for `cmd`; [] when the command is not a large-output command or nothing needs a warning."""
    windows = sys.platform == "win32" if windows is None else windows
    wsl = (not windows and detect_wsl()) if wsl is None else wsl
    found = [c for tokens in command_token_lists(cmd) if (c := classify(tokens)) and not is_help_or_version(*c)]
    if not found:
        return []

    cfg, broken = load_config(home)
    notes: list[str] = []
    external = any(KIND_PURPOSES[kind] for kind, _ in found)  # colcon build alone only checks the system drive
    if broken and external:
        notes.append("`~/.agent-harness/storage.json`을 읽을 수 없어(JSON 형식 오류) 기본값을 사용합니다.")

    limit = min_free_gb(cfg)
    for anchor in system_anchors(windows) if anchors is None else anchors:
        try:
            free_gb = disk_usage(anchor).free / GB
        except (OSError, ValueError):
            continue
        if free_gb < limit:
            action = (
                "대용량 출력은 외부 저장소(bulk_root)로 보내고, 임의로 우회하지 말고 중단 후 사용자에게 보고하세요."
                if external
                else "빌드 산출물(build/install/log)은 워크스페이스에 두므로, 새 빌드를 시작하기 전에 중단하고 사용자에게 보고하세요."
            )
            notes.append(f"시스템 드라이브({anchor}) 여유 공간이 {free_gb:.1f}GB로 기준({limit:g}GB) 미만입니다. {action}")

    bulk_root = resolve_bulk_root(cfg, windows)
    paths = resolve_paths(cfg, bulk_root, windows)
    settings = path_settings(cfg)
    used = list(dict.fromkeys(purpose for kind, _ in found for purpose in KIND_PURPOSES[kind]))  # only what these commands write to
    needs_bulk = any(not is_absolute_setting(settings[purpose]) for purpose in used)  # some used purpose hangs off bulk_root
    checked = [("bulk_root", bulk_root_setting(cfg, windows))] if needs_bulk else []
    checked += [(f"paths.{purpose}", settings[purpose]) for purpose in used]
    for name, raw in checked:
        if raw and is_drive_relative(raw):
            notes.append(f"`storage.json`의 {name} 값 `{raw}`은 드라이브 상대 경로라 사용할 수 없습니다. `D:\\경로`처럼 구분자를 포함한 절대 경로나 bulk_root 하위 상대 경로로 고치세요.")
    locations: list[tuple[str, str, bool]] = [("bulk_root", bulk_root, True)] if needs_bulk and bulk_root else []
    for purpose in used:  # absolute settings are separate storage locations, unless an already-checked root contains them
        path = paths[purpose]
        if path and is_absolute_setting(settings[purpose]) and not any(under(path, loc[1]) for loc in locations):
            locations.append((f"paths.{purpose}", path, False))
    missing = [  # purposes of the detected commands, for commands none of whose purpose paths resolves
        f"paths.{purpose}" for kind, _ in found if KIND_PURPOSES[kind] and not any(paths.get(x) for x in KIND_PURPOSES[kind]) for purpose in KIND_PURPOSES[kind]
    ]
    if missing and not broken:
        needed = " 또는 ".join(dict.fromkeys(["bulk_root", *missing]))
        notes.append(
            f"`~/.agent-harness/storage.json`이 아직 설정되지 않았습니다(필요한 설정: {needed}). "
            "대용량 출력과 캐시를 둘 위치를 사용자에게 확인하세요. 드라이브를 임의로 선택하지 마세요."
        )

    usable: dict[str, bool] = {}
    measured: set[str] = set()
    for label, path, strict in locations:
        problem, probe = location_problem(label, path, strict=strict, wsl=wsl, stat_fn=stat_fn)
        usable[norm(path)] = problem is None
        if problem:
            notes.append(problem)
        elif probe is not None and norm(probe) not in measured:
            measured.add(norm(probe))
            try:
                free_gb = disk_usage(probe).free / GB
            except (OSError, ValueError):
                continue
            if free_gb < limit:
                notes.append(f"외부 저장소 {label}(`{path}`)의 여유 공간이 {free_gb:.1f}GB로 기준({limit:g}GB) 미만입니다. 다른 저장 위치를 사용자에게 확인하세요.")

    sim = paths.get("sim_results")
    owner = norm(sim) if sim and norm(sim) in usable else (norm(bulk_root) if bulk_root else None)
    sim_ok = sim if sim and owner and usable.get(owner) else None

    seen: set[str] = set()
    for kind, args in found:
        for hint in command_hints(kind, args, cwd, sim_ok, windows):
            if hint not in seen:
                seen.add(hint)
                notes.append(hint)
    return notes


def main() -> int:
    parser = argparse.ArgumentParser(description="Advisory storage warnings for large-output commands (never blocks).", add_help=False)
    parser.add_argument("--agent", default="claude")
    parser.add_argument("--event", default="PreToolUse")
    try:
        args, _ = parser.parse_known_args()
    except SystemExit:  # argparse exits 2 on a missing value; an advisory hook must still exit 0
        args = argparse.Namespace(agent="claude", event="PreToolUse")

    notes: list[str] = []
    try:
        payload = read_payload()
        if "_raw" not in payload:
            _, tool_args, _ = extract_tool_info(payload)
            notes = advise(extract_command(tool_args), extract_cwd(payload), Path.home())
    except Exception:  # fail-open: an advisory hook must never break the tool call
        notes = []

    if not notes:
        return emit_allow(args.agent, args.event)
    message = "[storage-advisor] 대용량 생성 명령 점검 (차단 아님, 세부 절차는 storage-policy 스킬)\n" + "\n".join(f"- {n}" for n in notes)
    return emit_advisory(args.agent, args.event, message)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print("{}")
        sys.exit(0)
