#!/usr/bin/env python3
"""Non-destructive cross-platform sync CLI for agent-harness (Claude, Codex, Gemini CLI, Antigravity, T3 Workflows)."""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import hashlib
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import time
from typing import Any

try:
    import tomllib
except ImportError:  # Python 3.10: use the tomli package when present; Codex opt-in work stops without a parser
    try:
        import tomli as tomllib
    except ImportError:
        tomllib = None

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

BEGIN_MD = "<!-- BEGIN AGENT-HARNESS MANAGED -->"
END_MD = "<!-- END AGENT-HARNESS MANAGED -->"
BEGIN_TOML = "# BEGIN AGENT-HARNESS MANAGED MCP"
END_TOML = "# END AGENT-HARNESS MANAGED MCP"

ALL_AGENTS = ("claude", "codex", "gemini", "antigravity", "t3")
ALL_COMPONENTS = ("instructions", "skills", "hooks", "mcp", "workflows")


class SyncPlanner:
    def __init__(
        self,
        *,
        home: pathlib.Path,
        apply: bool,
        backup: bool,
        show_diff: bool,
        python_bin: str,
    ) -> None:
        self.home = home
        self.apply = apply
        self.backup = backup
        self.show_diff = show_diff
        self.python_bin = python_bin
        self.backup_root = home / ".agent-harness-backups" / dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.actions: list[str] = []
        self.changes: list[str] = []
        self.opt_in: dict[str, dict[str, Any]] | None = None
        self.releasing = False  # an ownership record is being dropped: write it after the files

    def _backup_file(self, path: pathlib.Path, *, required: bool = False) -> None:
        if not (self.backup or required) or not path.exists():
            return
        try:
            rel = path.relative_to(self.home)
        except ValueError:
            rel = pathlib.Path(path.name)
        dest = self.backup_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if path.is_dir():
            shutil.copytree(path, dest, dirs_exist_ok=True)
        else:
            if not dest.exists():
                shutil.copy2(path, dest)

    def write_text(self, target: pathlib.Path, new_text: str, label: str, raw: bool = False) -> None:
        """raw=True compares and writes the exact bytes, so a CRLF file the user edited keeps its line endings."""
        old_text = None
        if target.exists():
            with target.open(encoding="utf-8", newline="" if raw else None) as fh:
                old_text = fh.read()
        if old_text == new_text or (
            target.suffix == ".json" and old_text and old_text.strip()
            and json.loads(old_text) == json.loads(new_text)
        ):
            self.actions.append(f"[unchanged] {label}: {target}")
            return

        status = "create" if old_text is None else "update"
        self.changes.append(label)
        self.actions.append(f"[{status}] {label}: {target}")
        if self.show_diff and old_text is not None and target.suffix not in {".json", ".toml"}:
            diff = difflib.unified_diff(
                old_text.splitlines(keepends=True),
                new_text.splitlines(keepends=True),
                fromfile=f"a/{target.name}",
                tofile=f"b/{target.name}",
            )
            diff_str = "".join(list(diff)[:80])
            if diff_str:
                self.actions.append(diff_str.rstrip())

        if self.apply:
            self._backup_file(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(new_text, encoding="utf-8", newline="\n")

    def copy_tree(self, src_dir: pathlib.Path, dst_dir: pathlib.Path, label: str) -> None:
        changed = False
        if not dst_dir.exists():
            changed = True
        else:
            for item in src_dir.rglob("*"):
                if "__pycache__" in item.relative_to(src_dir).parts:
                    continue
                if item.is_file():
                    rel = item.relative_to(src_dir)
                    dst_item = dst_dir / rel
                    if not dst_item.exists() or dst_item.read_bytes() != item.read_bytes():
                        changed = True
                        break
        if not changed:
            self.actions.append(f"[unchanged] {label}: {dst_dir}")
            return

        status = "create" if not dst_dir.exists() else "update"
        self.changes.append(label)
        self.actions.append(f"[{status}] {label}: {dst_dir}")
        if self.apply:
            self._backup_file(dst_dir)
            dst_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src_dir, dst_dir, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))


def render_managed_markdown(existing: str | None, body: str) -> str:
    block = f"{BEGIN_MD}\n{body.strip()}\n{END_MD}\n"
    if not existing or not existing.strip():
        return block

    pat = re.compile(re.escape(BEGIN_MD) + r"[\s\S]*?" + re.escape(END_MD) + r"\n?", re.MULTILINE)
    if pat.search(existing):
        return pat.sub(lambda _: block, existing, count=1)

    sep = "\n" if existing.endswith("\n") else "\n\n"
    return f"{existing}{sep}{block}"


def render_instructions(planner: SyncPlanner, agents: set[str]) -> None:
    base_md = (REPO_ROOT / "instructions" / "base.md").read_text(encoding="utf-8").strip()
    overlay_dir = REPO_ROOT / "instructions" / "overlays"

    targets: list[tuple[str, str, pathlib.Path]] = [
        ("claude", "claude.md", planner.home / ".claude" / "CLAUDE.md"),
        ("codex", "codex.md", planner.home / ".codex" / "AGENTS.md"),
        ("gemini", "gemini.md", planner.home / ".gemini" / "GEMINI.md"),
        ("antigravity", "gemini.md", planner.home / ".gemini" / "config" / "AGENTS.md"),
    ]
    for agent_name, overlay_file, target_path in targets:
        if agent_name not in agents:
            continue
        overlay = (overlay_dir / overlay_file).read_text(encoding="utf-8").strip()
        combined = f"{base_md}\n\n{overlay}"
        existing = target_path.read_text(encoding="utf-8") if target_path.exists() else None
        rendered = render_managed_markdown(existing, combined)
        planner.write_text(target_path, rendered, f"instructions:{agent_name}")


def _linked(path: pathlib.Path) -> bool:
    # Windows junctions are reparse points even on Python versions without is_junction().
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _previous_skills(sha: str) -> dict[str, dict[str, str]]:
    """List original file blobs and directories without checking out an old release."""
    if not re.fullmatch(r"[0-9a-fA-F]+", sha):
        return {}
    try:
        tree = subprocess.check_output(
            ["git", "ls-tree", "-rtz", f"{sha}:skills"], cwd=REPO_ROOT, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return {}
    skills: dict[str, dict[str, str]] = {}
    for row in tree.split(b"\0"):
        if not row:
            continue
        metadata, path = row.split(b"\t", 1)
        mode, kind, oid = metadata.decode("ascii").split()
        name, _, rel = path.decode("utf-8", "surrogateescape").partition("/")
        if rel and pathlib.Path(name).name == name and name not in (".", ".."):
            # A link or submodule can never match an ordinary file or directory.
            skills.setdefault(name, {})[rel] = "" if kind == "tree" else (
                oid if mode.startswith("100") else "unsupported"
            )
    return {name: tree for name, tree in skills.items() if "SKILL.md" in tree}


def _matches_previous(dst: pathlib.Path, files: list[pathlib.Path], dirs: list[pathlib.Path],
                      previous: dict[str, str]) -> bool:
    if not previous or len(previous) != len(files) + len(dirs) - 1:
        return False
    if any(previous.get(d.relative_to(dst).as_posix()) != "" for d in dirs[1:]):
        return False
    if not files:
        return False
    try:
        blobs = subprocess.check_output(
            ["git", "hash-object", "--no-filters", "--", *files], cwd=REPO_ROOT, stderr=subprocess.DEVNULL,
        ).decode("ascii").splitlines()
    except (OSError, subprocess.CalledProcessError):
        return False
    return blobs == [previous.get(f.relative_to(dst).as_posix()) for f in files]


def _retire_skill_copy(planner: SyncPlanner, agent: str, src: pathlib.Path, previous: dict[str, str]) -> None:
    """Only retire exact, unmodified mirrors from an existing harness installation."""
    dst = planner.home / f".{agent}" / "skills" / src.name
    shared = planner.home / ".agents" / "skills" / src.name
    if not dst.exists():
        return
    if dst.resolve() == shared.resolve():
        planner.actions.append(f"[kept] {dst}: shares the active skill path")
        return
    if not dst.is_dir() or any(_linked(d) for d in (dst.parent.parent, dst.parent, dst)):
        planner.actions.append(f"[kept] {dst}: linked path or not a directory")
        return
    # A match must cover a complete release, never a mix of old and new files.
    current = src.is_dir() and not _linked(src)
    files, dirs = [], [dst]
    for directory in dirs:
        original = src / directory.relative_to(dst)
        entries = list(directory.iterdir())
        current = current and {f.name for f in entries} == {f.name for f in original.iterdir()}
        for copy in entries:
            entry = original / copy.name
            if _linked(copy) or not (copy.is_dir() or copy.is_file()):
                planner.actions.append(f"[kept] {dst}: link or special file")
                return
            if copy.is_dir():
                dirs.append(copy)
                current = current and not _linked(entry) and entry.is_dir()
            else:
                files.append(copy)
                current = current and not _linked(entry) and entry.is_file() and entry.read_bytes() == copy.read_bytes()
    if not current and not _matches_previous(dst, files, dirs, previous):
        planner.actions.append(f"[kept] {dst}: local changes or previous release unavailable")
        return
    label = f"skill:{agent}/{src.name}"
    planner.actions.append(f"[remove] {label}: {dst}")
    planner.changes.append(label)
    if planner.apply:
        planner._backup_file(dst, required=True)
        for file in files:
            file.unlink()
        for directory in reversed(dirs):
            directory.rmdir()


def _legacy_skill_agents(state: dict[str, Any]) -> set[str]:
    version = state.get("synced_version", "")
    if not version or "skills" not in parse_csv_choice(state.get("components", ""), ALL_COMPONENTS):
        return set()
    # Legacy versions recreate private mirrors but preserve unknown state fields.
    legacy = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version)
    if state.get("skill_layout") == "shared" and not (legacy and tuple(map(int, legacy.groups())) < (0, 7, 3)):
        return set()
    return parse_csv_choice(state.get("agents", ""), ALL_AGENTS) & {"codex", "gemini"}


def sync_skills(planner: SyncPlanner, agents: set[str]) -> None:
    skills_src = REPO_ROOT / "skills"
    skill_dirs = sorted(p for p in skills_src.iterdir() if p.is_dir() and (p / "SKILL.md").exists())

    # 1. Always sync to standard ~/.agents/skills/
    shared_root = planner.home / ".agents" / "skills"
    for sdir in skill_dirs:
        planner.copy_tree(sdir, shared_root / sdir.name, f"skill:shared/{sdir.name}")

    # Only Claude needs a private mirror. Codex and Gemini discover the shared directory.
    if "claude" in agents:
        for sdir in skill_dirs:
            planner.copy_tree(sdir, planner.home / ".claude" / "skills" / sdir.name, f"skill:claude/{sdir.name}")

    state = _read_json_safe(_state_path(planner.home))
    migrating = agents & _legacy_skill_agents(state)
    if migrating:
        previous = _previous_skills(state.get("synced_sha", ""))
        names = {d.name for d in skill_dirs} | previous.keys()
        for agent in sorted(migrating):
            candidates = names
            if agent in state.get("migrated_skill_agents", []):
                # 0.7.2 can restore every mirror without changing state.json. A single
                # matching copy created after migration still belongs to the user.
                candidates = previous.keys() or names
                private = planner.home / f".{agent}" / "skills"
                if not all((private / name / "SKILL.md").is_file() for name in candidates):
                    continue
            for name in sorted(candidates):
                if name.casefold() not in (".system", "synced"):
                    _retire_skill_copy(planner, agent, skills_src / name, previous.get(name, {}))

    # 3. For Antigravity, register ~/.agents/skills natively in ~/.gemini/config/skills.json
    if "antigravity" in agents:
        skills_json_path = planner.home / ".gemini" / "config" / "skills.json"
        data = _read_json_safe(skills_json_path)
        entries = data.get("entries")
        if not isinstance(entries, list):
            entries = []
        target = str(shared_root.absolute())
        updated = []
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                path = pathlib.Path(entry["path"].replace("\\", "/"))
                if path in (pathlib.Path("~/.agents/skills"), pathlib.Path(".agents/skills"), shared_root):
                    entry = {**entry, "path": target}
                    if entry in updated:
                        continue
            updated.append(entry)
        if not any(isinstance(e, dict) and e.get("path") == target for e in updated):
            updated.append({"path": target})
        data["entries"] = updated
        planner.write_text(
            skills_json_path,
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            "skills:antigravity/skills.json",
        )


def _read_json_safe(path: pathlib.Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {path} at line {exc.lineno}. Existing contents preserved.") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object at {path}. Existing contents preserved.")
    return data


def _hook_cmd(python_bin: str, script_path: pathlib.Path, agent: str, event: str) -> str:
    script = str(script_path)
    if agent == "claude":
        # Claude Code runs hooks through Git Bash on Windows, which strips unquoted backslashes.
        python_bin = python_bin.replace("\\", "/")
        script = script.replace("\\", "/")
    py = f'"{python_bin}"' if " " in python_bin else python_bin
    return f'{py} -B "{script}" --agent {agent} --event {event}'


ALL_HOOK_AGENTS = ("claude", "codex", "gemini", "antigravity")


def _is_managed_hook_group(group: Any) -> bool:
    if not isinstance(group, dict):
        return False
    if group.get("_managedBy") == "agent-harness":
        return True
    for h in group.get("hooks", []):
        if isinstance(h, dict) and "agent-harness" in str(h.get("command", "")):
            return True
    return False


def _merge_codex_hooks(existing: list, generated: list) -> list:
    """Trust keys contain the group index. Refresh in place and append new groups."""
    pending = generated.copy()
    slots = {i: group for i, group in enumerate(existing) if _is_managed_hook_group(group)}
    result = existing.copy()
    # Reserve exact matches globally before pairing updates. Two guards use the same script.
    for key in (lambda g: g, lambda g: (_hook_script(g), g.get("matcher")), _hook_script):
        for index, group in list(slots.items()):
            for pos, candidate in enumerate(pending):
                if key(group) == key(candidate):
                    result[index] = pending.pop(pos)
                    del slots[index]
                    break
    return [group for i, group in enumerate(result) if i not in slots] + pending


def _hook_script(group: dict) -> str | None:
    for handler in group.get("hooks", []):
        match = re.search(r'[/\\]([\w-]+\.py)\b', handler.get("command", ""))
        if match:
            return match.group(1)
    return None


MIN_CLAUDE_RETENTION_DAYS = 180


def _ensure_claude_retention(data: dict[str, Any]) -> None:
    """Keep Claude Code history for at least 180 days without lowering a longer user setting."""
    cur = data.get("cleanupPeriodDays")
    if isinstance(cur, bool) or not isinstance(cur, (int, float)) or not (cur >= MIN_CLAUDE_RETENTION_DAYS):
        data["cleanupPeriodDays"] = MIN_CLAUDE_RETENTION_DAYS


def sync_hooks(planner: SyncPlanner, agents: set[str]) -> None:
    hooks_src = REPO_ROOT / "hooks" / "core"
    hooks_dst = planner.home / ".agent-harness" / "hooks"
    planner.copy_tree(hooks_src, hooks_dst, "hooks:core")

    registry = json.loads((REPO_ROOT / "hooks" / "manifests" / "hooks.registry.json").read_text(encoding="utf-8"))
    hook_defs = registry.get("hooks", [])

    # Claude (~/.claude/settings.json) & Codex (~/.codex/hooks.json) & Gemini (~/.gemini/settings.json)
    event_map = {
        "claude": {"session_start": "SessionStart", "pre_tool": "PreToolUse", "post_tool": "PostToolUse", "stop": "Stop", "usage_stop": "Stop"},
        "codex": {"session_start": "UserPromptSubmit", "pre_tool": "PreToolUse", "post_tool": "PostToolUse", "stop": "Stop", "usage_stop": "Stop"},
        "gemini": {"session_start": "SessionStart", "pre_tool": "BeforeTool", "post_tool": "AfterTool", "stop": "AfterAgent", "usage_stop": "SessionEnd"},
    }
    target_paths = {
        "claude": planner.home / ".claude" / "settings.json",
        "codex": planner.home / ".codex" / "hooks.json",
        "gemini": planner.home / ".gemini" / "settings.json",
    }

    for agent_name in ("claude", "codex", "gemini"):
        if agent_name not in agents:
            continue
        tpath = target_paths[agent_name]
        data = _read_json_safe(tpath)
        hooks_obj = data.get("hooks")
        if not isinstance(hooks_obj, dict):
            hooks_obj = {}

        if agent_name == "gemini" and isinstance(hooks_obj.get("Stop"), list):
            remaining = [g for g in hooks_obj["Stop"] if not (
                _is_managed_hook_group(g) and _hook_script(g) == "constraint_diff_gate.py"
                and len(g.get("hooks", [])) == 1
            )]
            if remaining:
                hooks_obj["Stop"] = remaining
            else:
                del hooks_obj["Stop"]

        phases_by_event: dict[str, set[str]] = {}
        for phase, ev_name in event_map[agent_name].items():
            phases_by_event.setdefault(ev_name, set()).add(phase)
        for ev_name, phases in phases_by_event.items():
            existing_list = hooks_obj.get(ev_name)
            if not isinstance(existing_list, list):
                existing_list = []
            # Keep user's non-managed hooks intact, replace managed entries cleanly
            generated = []
            for hdef in hook_defs:
                if hdef["phase"] not in phases or agent_name not in hdef.get("agents", ALL_HOOK_AGENTS):
                    continue
                script_path = hooks_dst / hdef["script"]
                cmd = _hook_cmd(planner.python_bin, script_path, agent_name, ev_name)
                timeout = hdef.get("timeout_sec", 10)
                handler: dict[str, Any] = {
                    "type": "command",
                    "command": cmd,
                    "timeout": timeout * 1000 if agent_name == "gemini" else timeout,  # Gemini CLI counts milliseconds
                }
                if agent_name == "claude" and hdef.get("fail_closed"):
                    handler["onFailure"] = "block"
                if agent_name == "codex":
                    handler["commandWindows"] = cmd

                group: dict[str, Any] = {"hooks": [handler]}
                matcher = hdef.get("matchers", {}).get(agent_name)
                if matcher:
                    group["matcher"] = matcher
                generated.append(group)
            if agent_name == "codex":
                hooks_obj[ev_name] = _merge_codex_hooks(existing_list, generated)
            else:
                hooks_obj[ev_name] = [g for g in existing_list if not _is_managed_hook_group(g)] + generated

        data["hooks"] = hooks_obj
        if agent_name == "claude":
            _ensure_claude_retention(data)
        planner.write_text(
            tpath,
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            f"hooks:{agent_name}",
        )

    # Antigravity (~/.gemini/config/hooks.json) uses named top-level hooks
    if "antigravity" in agents:
        ag_path = planner.home / ".gemini" / "config" / "hooks.json"
        ag_data = _read_json_safe(ag_path)
        for k in list(ag_data.keys()):
            if k.startswith("agent-harness-"):
                del ag_data[k]
        for hdef in hook_defs:
            if "antigravity" not in hdef.get("agents", ALL_HOOK_AGENTS):
                continue
            hid = hdef["id"]
            script_path = hooks_dst / hdef["script"]
            if hdef["phase"] == "session_start":
                cmd = _hook_cmd(planner.python_bin, script_path, "antigravity", "SessionStart")
                ag_data[hid] = {
                    "enabled": True,
                    "SessionStart": [{"type": "command", "command": cmd, "timeout": hdef.get("timeout_sec", 12)}],
                }
            elif hdef["phase"] == "pre_tool":
                cmd = _hook_cmd(planner.python_bin, script_path, "antigravity", "PreToolUse")
                ag_data[hid] = {
                    "enabled": True,
                    "PreToolUse": [
                        {
                            "matcher": hdef["matchers"]["antigravity"],
                            "hooks": [{"type": "command", "command": cmd, "timeout": hdef.get("timeout_sec", 10)}],
                        }
                    ],
                }
            elif hdef["phase"] == "stop":
                cmd = _hook_cmd(planner.python_bin, script_path, "antigravity", "Stop")
                ag_data[hid] = {
                    "enabled": True,
                    "Stop": [{"type": "command", "command": cmd, "timeout": hdef.get("timeout_sec", 10)}],
                }
        planner.write_text(
            ag_path,
            json.dumps(ag_data, indent=2, ensure_ascii=False) + "\n",
            "hooks:antigravity",
        )


OPT_IN_STATE_KEY = "optional_mcp"
NO_TOML_PARSER = (
    "Codex opt-in handling needs a TOML parser (Python 3.11+ tomllib, or the tomli package). "
    "Nothing was written. Use --agents claude,gemini here, or run with Python 3.11+."
)


def _state_path(home: pathlib.Path) -> pathlib.Path:
    return home / ".agent-harness" / "state.json"


def load_opt_in(home: pathlib.Path) -> dict[str, dict[str, Any]]:
    """Per-machine opt-in state: {name: {"agents": [...], "managed": {agent: digest of what the harness wrote}}}."""
    raw = _read_json_safe(_state_path(home)).get(OPT_IN_STATE_KEY)
    out: dict[str, dict[str, Any]] = {}
    for name, val in (raw.items() if isinstance(raw, dict) else []):
        if not isinstance(val, dict):
            continue
        agents = val.get("agents") if isinstance(val.get("agents"), list) else []
        managed = val.get("managed") if isinstance(val.get("managed"), dict) else {}
        out[name] = {
            "agents": sorted({a for a in agents if isinstance(a, str)}),
            "managed": {a: d for a, d in managed.items() if isinstance(a, str) and isinstance(d, str)},
        }
    return out


def opt_in_of(planner: SyncPlanner) -> dict[str, dict[str, Any]]:
    if planner.opt_in is None:
        planner.opt_in = load_opt_in(planner.home)
    return planner.opt_in


def opt_in_entry(planner: SyncPlanner, name: str) -> dict[str, Any]:
    return opt_in_of(planner).setdefault(name, {"agents": [], "managed": {}})


def _opt_in_state_item(planner: SyncPlanner) -> tuple[pathlib.Path, str, str] | None:
    """The state.json write that persists selection and ownership digests, or None when nothing changed."""
    path = _state_path(planner.home)
    cleaned = {
        n: {"agents": sorted(set(v["agents"])), "managed": dict(sorted(v["managed"].items()))}
        for n, v in sorted(opt_in_of(planner).items()) if v["agents"] or v["managed"]
    }
    if cleaned == load_opt_in(planner.home) or (not path.exists() and not cleaned):
        return None
    state = _read_json_safe(path)
    if cleaned:
        state[OPT_IN_STATE_KEY] = cleaned
    else:
        state.pop(OPT_IN_STATE_KEY, None)
    return path, json.dumps(state, indent=2, ensure_ascii=False) + "\n", "opt-in:state"


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _launch(spec: dict[str, Any], agent: str | None) -> tuple[str, list[str]]:
    command = spec["command"]
    args = [*spec.get("args", []), *spec.get("target_args", {}).get(agent, [])]
    if spec.get("windows_cmd_wrapper") and sys.platform == "win32":
        # .cmd shims such as npx cannot be spawned directly by stdio MCP clients on native Windows.
        return "cmd", ["/c", command, *args]
    return command, args


def _format_mcp_json_entry(spec: dict[str, Any], agent: str | None = None) -> dict[str, Any]:
    if spec.get("transport") == "http":
        return {"url": spec["url"]}
    command, args = _launch(spec, agent)
    entry: dict[str, Any] = {"command": command, "args": args}
    if spec.get("env"):
        entry["env"] = spec["env"]
    return entry


def _codex_chunk(name: str, spec: dict[str, Any]) -> str:
    lines = [f"[mcp_servers.{name}]"]
    if spec.get("transport") == "http":
        lines.append(f'url = "{spec["url"]}"')
    else:
        command, args = _launch(spec, "codex")
        lines.append(f"command = {json.dumps(command)}")
        lines.append(f"args = [{', '.join(json.dumps(a) for a in args)}]")
        if spec.get("startup_timeout_sec"):
            lines.append(f"startup_timeout_sec = {int(spec['startup_timeout_sec'])}")
        if spec.get("env"):
            lines.append(f"[mcp_servers.{name}.env]")
            lines.extend(f'{k} = "{v}"' for k, v in spec["env"].items())
    return "\n".join(lines)


def _render_codex_block(chunks: list[str]) -> str:
    return "\n".join([BEGIN_TOML, "\n\n".join(chunks) + "\n", END_TOML]) + "\n"


def _codex_block_re() -> re.Pattern[str]:
    return re.compile(re.escape(BEGIN_TOML) + r"([\s\S]*?)" + re.escape(END_TOML) + r"\n?", re.MULTILINE)


def _codex_expected(spec: dict[str, Any]) -> dict[str, Any]:
    """The effective [mcp_servers.<name>] table a correct install parses to."""
    if spec.get("transport") == "http":
        return {"url": spec["url"]}
    command, args = _launch(spec, "codex")
    table: dict[str, Any] = {"command": command, "args": args}
    if spec.get("startup_timeout_sec"):
        table["startup_timeout_sec"] = int(spec["startup_timeout_sec"])
    if spec.get("env"):
        table["env"] = dict(spec["env"])
    return table


def _opt_block_re(name: str) -> re.Pattern[str]:
    n = re.escape(name)
    return re.compile(rf"\n?^# BEGIN AGENT-HARNESS OPT-IN MCP {n}\n([\s\S]*?)^# END AGENT-HARNESS OPT-IN MCP {n}\n?", re.MULTILINE)


def _codex_opt_block(name: str, spec: dict[str, Any]) -> str:
    return f"# BEGIN AGENT-HARNESS OPT-IN MCP {name}\n{_codex_chunk(name, spec)}\n# END AGENT-HARNESS OPT-IN MCP {name}\n"


def _toml_load(text: str, path: pathlib.Path) -> dict[str, Any]:
    if tomllib is None:
        raise ValueError(NO_TOML_PARSER)
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Invalid TOML in {path}: {exc}. Existing contents preserved.") from exc


def _codex_server_table(text: str, path: pathlib.Path, name: str) -> tuple[Any, str | None]:
    """(effective parsed table for the name, text inside its harness block). The parse covers the whole file."""
    servers = _toml_load(text, path).get("mcp_servers")
    found = _opt_block_re(name).search(text)
    return (servers.get(name) if isinstance(servers, dict) else None), (found.group(1) if found else None)


def _codex_owned_digest(table: Any, inner: str) -> str:
    return _digest({"effective": table, "text": inner.strip()})


def _mcp_servers_of(data: dict[str, Any]) -> dict[str, Any] | None:
    value = data.get("mcpServers")
    return value if isinstance(value, dict) else None


def mcp_install_state(home: pathlib.Path, name: str, spec: dict[str, Any], agent: str, planner: SyncPlanner | None = None) -> str:
    """ok | outdated (ours, differs from registry) | foreign (present, not ours or edited) | absent | invalid | unsupported."""
    managed = (load_opt_in(home) if planner is None else opt_in_of(planner)).get(name, {}).get("managed", {}).get(agent)
    try:
        if agent == "codex":
            tpath = home / ".codex" / "config.toml"
            if tomllib is None:
                return "unsupported"
            table, inner = _codex_server_table(tpath.read_text(encoding="utf-8") if tpath.exists() else "", tpath, name)
            if inner is None:
                return "foreign" if table is not None else "absent"
            if managed != _codex_owned_digest(table, inner):
                return "foreign"
            return "ok" if table == _codex_expected(spec) and inner.strip() == _codex_chunk(name, spec) else "outdated"
        tpath = home / ".claude.json" if agent == "claude" else home / ".gemini" / "settings.json"
        servers = _mcp_servers_of(_read_json_safe(tpath)) if tpath.exists() else {}
        if servers is None:
            return "invalid"
        current, desired = servers.get(name), _format_mcp_json_entry(spec, agent)
    except (OSError, ValueError):
        return "invalid"
    if current is None:
        return "absent"
    if managed is None or _digest(current) != managed:
        return "foreign"
    return "ok" if current == desired else "outdated"


def _plan_json_opt_in(planner: SyncPlanner, agent: str, mcp_obj: dict[str, Any], opt_specs: dict[str, dict[str, Any]]) -> None:
    """Reconcile opt-in entries in memory: add or update what is selected, remove only unedited harness entries."""
    for name, spec in opt_specs.items():
        entry = opt_in_entry(planner, name)
        managed, current = entry["managed"], mcp_obj.get(name)
        owned = current is not None and managed.get(agent) == _digest(current)
        if agent in entry["agents"]:
            desired = _format_mcp_json_entry(spec, agent)
            if current is None or owned:
                mcp_obj[name] = desired
                managed[agent] = _digest(desired)
            else:
                planner.actions.append(f"[skip] mcp:{agent}: '{name}' is user-owned or edited after setup; left unchanged")
        elif owned:
            del mcp_obj[name]
            managed.pop(agent)
            planner.releasing = True
        elif current is not None and agent in managed:
            managed.pop(agent)
            planner.releasing = True
            planner.actions.append(f"[keep] mcp:{agent}: '{name}' was edited after setup; left unchanged")
        elif current is None and agent in managed:
            managed.pop(agent)
            planner.releasing = True


def _plan_codex_opt_in(planner: SyncPlanner, text: str, tpath: pathlib.Path, specs: dict[str, dict[str, Any]]) -> tuple[str, dict[str, Any], bool]:
    """Return (new text, {name: expected table or None when removed}, involved). Ownership comes from the parsed file."""
    changes: dict[str, Any] = {}
    involved = False
    for name, spec in specs.items():
        entry = opt_in_entry(planner, name)
        managed, selected = entry["managed"], "codex" in entry["agents"]
        pat = _opt_block_re(name)
        if not (selected or "codex" in managed or pat.search(text)):
            continue
        involved = True
        table, inner = _codex_server_table(text, tpath, name)
        owned = inner is not None and managed.get("codex") == _codex_owned_digest(table, inner)
        if selected:
            if inner is None and table is None:
                if text and not text.endswith("\n"):
                    text += "\n"
                text += ("\n" if text else "") + _codex_opt_block(name, spec)
            elif owned:
                block = _codex_opt_block(name, spec)
                text = pat.sub(lambda m: ("\n" if m.group(0).startswith("\n") else "") + block, text, count=1)
            else:
                planner.actions.append(f"[skip] mcp:codex: '{name}' is user-owned or edited after setup; left unchanged")
                continue
            managed["codex"] = _codex_owned_digest(_codex_expected(spec), _codex_chunk(name, spec))
            changes[name] = _codex_expected(spec)
        elif owned:
            text = pat.sub("", text, count=1)
            managed.pop("codex")
            planner.releasing = True
            changes[name] = None
        else:
            if "codex" in managed:
                managed.pop("codex")
                planner.releasing = True
            if inner is not None or table is not None:
                planner.actions.append(f"[keep] mcp:codex: '{name}' is user-owned or edited after setup; left unchanged")
    return text, changes, involved


def _check_codex_result(before_text: str, after_text: str, tpath: pathlib.Path, changes: dict[str, Any], base: set[str]) -> None:
    """Refuse to write unless the parsed result differs from the original only in the servers we meant to change."""
    before, after = _toml_load(before_text, tpath), _toml_load(after_text, tpath)

    def rest(data: dict[str, Any]) -> dict[str, Any]:
        servers = data.get("mcp_servers")
        if servers is None:
            servers = {}
        kept = {k: v for k, v in servers.items() if k not in changes and k not in base} if isinstance(servers, dict) else servers
        return {**data, "mcp_servers": kept}

    if rest(before) != rest(after):
        raise ValueError(f"Refusing to change {tpath}: the update would alter other settings. Nothing was written.")
    servers = after.get("mcp_servers") if isinstance(after.get("mcp_servers"), dict) else {}
    for name, expected in changes.items():
        if servers.get(name) != expected:
            raise ValueError(f"Refusing to change {tpath}: '{name}' would not parse to the intended configuration. Nothing was written.")


def _write_all(planner: SyncPlanner, items: list[tuple[pathlib.Path, str, str, bool]]) -> None:
    """Write in order; if one write fails, put every file already touched back and re-raise (no half-applied state)."""
    if not planner.apply:
        for path, content, label, raw in items:
            planner.write_text(path, content, label, raw)
        return
    snapshots: list[tuple[pathlib.Path, bytes | None]] = []
    try:
        for path, content, label, raw in items:
            snapshots.append((path, path.read_bytes() if path.exists() else None))
            planner.write_text(path, content, label, raw)
    except BaseException:
        stuck = []
        for path, old in reversed(snapshots):
            try:
                if old is None:
                    path.unlink(missing_ok=True)
                elif not path.exists() or path.read_bytes() != old:
                    path.write_bytes(old)
            except OSError:
                stuck.append(str(path))
        if stuck:
            print(f"[sync] could not restore: {', '.join(stuck)}; copies are in {planner.backup_root}", file=sys.stderr)
        raise


def sync_mcp(planner: SyncPlanner, agents: set[str], opt_in_only: bool = False) -> None:
    """Plan every target first (any ValueError aborts before a write), then write transactionally.

    opt_in_only limits the run to opt-in servers and their ownership state; base servers are left exactly as they are.
    """
    reg = json.loads((REPO_ROOT / "mcp" / "registry.json").read_text(encoding="utf-8"))
    servers = reg.get("servers", {})
    opt = opt_in_of(planner)

    def enabled_for(agent_name: str) -> dict[str, dict[str, Any]]:
        return {
            name: spec
            for name, spec in servers.items()
            if not opt_in_only and agent_name in spec.get("targets", []) and spec.get("enabled")
        }

    def opt_specs_for(agent_name: str) -> dict[str, dict[str, Any]]:
        return {n: sp for n, sp in servers.items() if sp.get("opt_in") and agent_name in sp.get("targets", [])}

    pending: list[tuple[pathlib.Path, str, str, bool]] = []
    # JSON targets: Claude (~/.claude.json mcpServers), Gemini (~/.gemini/settings.json), Antigravity (~/.gemini/config/mcp_config.json)
    json_targets = [
        ("claude", planner.home / ".claude.json"),
        ("gemini", planner.home / ".gemini" / "settings.json"),
        ("antigravity", planner.home / ".gemini" / "config" / "mcp_config.json"),
    ]
    for agent_name, tpath in json_targets:
        if agent_name not in agents:
            continue
        selected, opt_specs = enabled_for(agent_name), opt_specs_for(agent_name)
        involved = any(agent_name in opt.get(n, {}).get("agents", []) or agent_name in opt.get(n, {}).get("managed", {}) for n in opt_specs)
        if not selected and not involved:
            continue
        data = _read_json_safe(tpath)
        mcp_obj = data["mcpServers"] if "mcpServers" in data else {}  # missing is created; anything else must be an object
        if not isinstance(mcp_obj, dict):
            raise ValueError(f"mcpServers in {tpath} is not an object; refusing to replace it. Nothing was written.")
        for name, spec in selected.items():
            mcp_obj[name] = _format_mcp_json_entry(spec, agent_name)
        previous = mcp_obj.copy()
        _plan_json_opt_in(planner, agent_name, mcp_obj, opt_specs)
        if opt_in_only and previous == mcp_obj:
            continue
        data["mcpServers"] = mcp_obj
        pending.append((tpath, json.dumps(data, indent=2, ensure_ascii=False) + "\n", f"mcp:{agent_name}", False))

    # Codex (~/.codex/config.toml): the shared block keeps base servers; each opt-in server has its own marker block.
    if "codex" in agents:
        tpath = planner.home / ".codex" / "config.toml"
        raw_existing = tpath.read_bytes().decode("utf-8") if tpath.exists() else ""
        crlf = "\r\n" in raw_existing  # plan on LF text, write back with the file's own line endings
        existing = raw_existing.replace("\r\n", "\n")
        base = enabled_for("codex")
        text = existing
        if base:
            block = _render_codex_block([_codex_chunk(n, sp) for n, sp in base.items()])
            pat = _codex_block_re()
            if pat.search(existing):
                text = pat.sub(lambda _: block, existing, count=1)
            else:
                sep = "\n" if existing and existing.endswith("\n") else ("\n\n" if existing else "")
                text = f"{existing}{sep}{block}"
        text, changes, involved = _plan_codex_opt_in(planner, text, tpath, opt_specs_for("codex"))
        if involved:
            _check_codex_result(existing, text, tpath, changes, set(base))
        if base or text != existing:
            pending.append((tpath, text.replace("\n", "\r\n") if crlf else text, "mcp:codex", True))

    state_item = _opt_in_state_item(planner)
    state_item = (*state_item, False) if state_item else None
    if state_item:  # adding ownership: record it first; dropping it: keep it until the files are done
        pending = [*pending, state_item] if planner.releasing else [state_item, *pending]
    _write_all(planner, pending)


def render_models_ts(models: dict[str, Any]) -> str:
    body = json.dumps(models, indent=2, ensure_ascii=False)
    return f"/* @models-start */\nconst MODELS = {body};\n/* @models-end */"


def sync_workflows(planner: SyncPlanner, agents: set[str]) -> None:
    if "t3" not in agents:
        return
    wf_src = REPO_ROOT / "workflows"
    models = json.loads((wf_src / "models.json").read_text(encoding="utf-8"))
    models_block = render_models_ts(models)
    pat = re.compile(r"/\* @models-start \*/[\s\S]*?/\* @models-end \*/")

    t3_wf_dir = planner.home / ".t3" / "workflows"
    for ts_file in sorted(wf_src.glob("*.ts")):
        raw = ts_file.read_text(encoding="utf-8")
        if pat.search(raw):
            rendered = pat.sub(lambda _: models_block, raw, count=1)
        else:
            rendered = raw
        planner.write_text(t3_wf_dir / ts_file.name, rendered, f"workflow:{ts_file.name}")


def _git_output(*args: str) -> str:
    try:
        res = subprocess.run(["git", *args], cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=5, check=False)
        return res.stdout.strip() if res.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def write_harness_state(planner: SyncPlanner, agents_arg: str, components_arg: str, paired: bool) -> None:
    ver_file = REPO_ROOT / "VERSION"
    version = ver_file.read_text(encoding="utf-8").strip() if ver_file.exists() else "0.1.0"
    state_path = planner.home / ".agent-harness" / "state.json"
    existing = _read_json_safe(state_path)
    core_fields = {
        "repo_dir": str(REPO_ROOT),
        "remote_url": _git_output("remote", "get-url", "origin") or existing.get("remote_url", ""),
        "synced_version": version,
        "synced_sha": _git_output("rev-parse", "HEAD") or existing.get("synced_sha", ""),
        "agents": agents_arg,
        "components": components_arg,
        "python_bin": planner.python_bin,
        "auto_sync_ttl_sec": int(existing.get("auto_sync_ttl_sec", 300)),
    }
    if "skills" in parse_csv_choice(components_arg, ALL_COMPONENTS):
        core_fields["skill_layout"] = "shared"
    if paired or existing.get("paired"):
        core_fields["paired"] = True
    unchanged_core = all(existing.get(k) == v for k, v in core_fields.items())
    last_checked = existing.get("last_checked_at") if (unchanged_core and existing.get("last_checked_at")) else time.time()
    state = {**existing, **core_fields, "last_checked_at": last_checked}
    if "skill_layout" in core_fields:
        state.pop("migrated_skill_agents", None)
    planner.write_text(
        state_path,
        json.dumps(state, indent=2, ensure_ascii=False) + "\n",
        "state:agent-harness",
    )


def parse_csv_choice(val: str, allowed: tuple[str, ...]) -> set[str]:
    if val.strip().lower() == "all":
        return set(allowed)
    items = {x.strip().lower() for x in val.split(",") if x.strip()}
    unknown = items - set(allowed)
    if unknown:
        raise SystemExit(f"Unknown selection(s): {', '.join(sorted(unknown))}. Allowed: {', '.join(allowed)}")
    return items


def render(planner: SyncPlanner, agents: set[str], components: set[str]) -> None:
    if "instructions" in components:
        render_instructions(planner, agents)
    if "skills" in components:
        sync_skills(planner, agents)
    if "hooks" in components:
        sync_hooks(planner, agents)
    if "mcp" in components:
        sync_mcp(planner, agents)
    if "workflows" in components:
        sync_workflows(planner, agents)


def main() -> int:
    parser = argparse.ArgumentParser(description="Non-destructively sync agent-harness to local agent configs.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview planned changes without writing (default).")
    mode.add_argument("--apply", action="store_true", help="Apply changes to target directories.")
    mode.add_argument("--check", action="store_true", help="Verify local installed contents and release identity without writing.")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--local-only", action="store_true", help="Use this environment only.")
    scope.add_argument("--peer-home", help="Explicit absolute HOME in the other environment (for isolated tests).")
    parser.add_argument("--paired", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--backup", action="store_true", help="Back up overwritten files before applying.")
    parser.add_argument("--diff", action="store_true", help="Print unified diffs for modified text files.")
    parser.add_argument("--agents", default="all", help=f"Comma-separated agents or 'all': {','.join(ALL_AGENTS)}")
    parser.add_argument("--only", default="all", help=f"Comma-separated components or 'all': {','.join(ALL_COMPONENTS)}")
    parser.add_argument("--home", default=None, help="Override target HOME directory (useful for testing).")
    parser.add_argument("--python-bin", default=sys.executable, help="Python executable path recorded in hook commands.")
    args = parser.parse_args()

    apply = bool(args.apply)
    agents = parse_csv_choice(args.agents, ALL_AGENTS)
    components = parse_csv_choice(args.only, ALL_COMPONENTS)
    home = pathlib.Path(args.home).expanduser().resolve() if args.home else pathlib.Path.home()
    paired = args.paired
    full = agents == set(ALL_AGENTS) and components == set(ALL_COMPONENTS)
    if full:
        args.agents = args.only = "all"
    prior = _read_json_safe(home / ".agent-harness" / "state.json")
    # A one-off subset must not narrow a full installation or mark the entire release current.
    record_release = full or not prior or (
        args.agents == prior.get("agents") and args.only == prior.get("components")
    )
    if args.peer_home and (not full or args.check):
        parser.error("--peer-home requires a full preview or update")
    if full and not args.local_only and not args.check and (args.peer_home or home == pathlib.Path.home().resolve()):
        from paired_sync import sync_peer
        try:
            paired = sync_peer(REPO_ROOT, home, args.peer_home, apply, args.diff)
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            print(f"[sync] {home}: {exc}", file=sys.stderr)
            return 1

    planner = SyncPlanner(
        home=home,
        apply=apply,
        backup=args.backup or paired,
        show_diff=args.diff,
        python_bin=args.python_bin,
    )

    render(planner, agents, components)
    if record_release:
        write_harness_state(planner, args.agents, args.only, paired)
    elif "skills" in components and (migrated := agents & _legacy_skill_agents(prior)):
        # A local migration must not claim a new release or overwrite updated MCP ownership.
        path = _state_path(home)
        state = _read_json_safe(path)
        state["migrated_skill_agents"] = sorted(migrated | set(prior.get("migrated_skill_agents", [])))
        planner.write_text(path, json.dumps(state, indent=2, ensure_ascii=False) + "\n", "state:skill-layout")
    if apply or args.check:
        check = planner
        if apply:
            check = SyncPlanner(home=home, apply=False, backup=False, show_diff=False, python_bin=args.python_bin)
            render(check, agents, components)
            if record_release:
                write_harness_state(check, args.agents, args.only, paired)
        if check.changes:
            print(f"[sync] {home}: installed content differs: {', '.join(check.changes)}", file=sys.stderr)
            return 1
        state = _read_json_safe(home / ".agent-harness" / "state.json")
        identity = f"v{state['synced_version']} ({state['synced_sha']})" if record_release else "selected components only"
        print(f"[verified] {home} {identity}")
        if args.check:
            return 0

    mode_label = "APPLY" if apply else "DRY-RUN"
    print(f"=== agent-harness sync ({mode_label}) | home={home} ===")
    for line in planner.actions:
        print(line)
    if apply and planner.backup_root.exists():
        print(f"\nBackup saved to: {planner.backup_root}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"[sync] Local verification or update failed: {exc}. Check both installs and rerun the update.")
