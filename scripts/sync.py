#!/usr/bin/env python3
"""Non-destructive cross-platform sync CLI for agent-harness (Claude, Codex, Gemini CLI, Antigravity, T3 Workflows)."""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
from typing import Any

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

    def _backup_file(self, path: pathlib.Path) -> None:
        if not self.backup or not path.exists():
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

    def write_text(self, target: pathlib.Path, new_text: str, label: str) -> None:
        old_text = target.read_text(encoding="utf-8") if target.exists() else None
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
            shutil.copytree(src_dir, dst_dir, dirs_exist_ok=True)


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


def sync_skills(planner: SyncPlanner, agents: set[str]) -> None:
    skills_src = REPO_ROOT / "skills"
    skill_dirs = sorted(p for p in skills_src.iterdir() if p.is_dir() and (p / "SKILL.md").exists())

    # 1. Always sync to standard ~/.agents/skills/
    shared_root = planner.home / ".agents" / "skills"
    for sdir in skill_dirs:
        planner.copy_tree(sdir, shared_root / sdir.name, f"skill:shared/{sdir.name}")

    # 2. Mirror managed skills into per-agent skill dirs (never touching synced/ or .system/)
    agent_skill_dirs: list[tuple[str, pathlib.Path]] = [
        ("claude", planner.home / ".claude" / "skills"),
        ("codex", planner.home / ".codex" / "skills"),
        ("gemini", planner.home / ".gemini" / "skills"),
    ]
    for agent_name, root in agent_skill_dirs:
        if agent_name not in agents:
            continue
        for sdir in skill_dirs:
            planner.copy_tree(sdir, root / sdir.name, f"skill:{agent_name}/{sdir.name}")

    # 3. For Antigravity, register ~/.agents/skills natively in ~/.gemini/config/skills.json
    if "antigravity" in agents:
        skills_json_path = planner.home / ".gemini" / "config" / "skills.json"
        data = _read_json_safe(skills_json_path)
        entries = data.get("entries")
        if not isinstance(entries, list):
            entries = []
        target_entry = {"path": "~/.agents/skills"}
        if not any(isinstance(e, dict) and e.get("path") == "~/.agents/skills" for e in entries):
            entries.append(target_entry)
        data["entries"] = entries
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


def _is_managed_hook_group(group: Any) -> bool:
    if not isinstance(group, dict):
        return False
    if group.get("_managedBy") == "agent-harness":
        return True
    for h in group.get("hooks", []):
        if isinstance(h, dict) and "agent-harness" in str(h.get("command", "")):
            return True
    return False


def sync_hooks(planner: SyncPlanner, agents: set[str]) -> None:
    hooks_src = REPO_ROOT / "hooks" / "core"
    hooks_dst = planner.home / ".agent-harness" / "hooks"
    planner.copy_tree(hooks_src, hooks_dst, "hooks:core")

    registry = json.loads((REPO_ROOT / "hooks" / "manifests" / "hooks.registry.json").read_text(encoding="utf-8"))
    hook_defs = registry.get("hooks", [])

    # Claude (~/.claude/settings.json) & Codex (~/.codex/hooks.json) & Gemini (~/.gemini/settings.json)
    event_map = {
        "claude": {"session_start": "SessionStart", "pre_tool": "PreToolUse", "stop": "Stop"},
        "codex": {"session_start": "UserPromptSubmit", "pre_tool": "PreToolUse", "stop": "Stop"},
        "gemini": {"session_start": "SessionStart", "pre_tool": "BeforeTool", "stop": "Stop"},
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

        for phase, ev_name in event_map[agent_name].items():
            existing_list = hooks_obj.get(ev_name)
            if not isinstance(existing_list, list):
                existing_list = []
            # Keep user's non-managed hooks intact, replace managed entries cleanly
            preserved = [g for g in existing_list if not _is_managed_hook_group(g)]
            for hdef in hook_defs:
                if hdef["phase"] != phase:
                    continue
                script_path = hooks_dst / hdef["script"]
                cmd = _hook_cmd(planner.python_bin, script_path, agent_name, ev_name)
                handler: dict[str, Any] = {
                    "type": "command",
                    "command": cmd,
                    "timeout": hdef.get("timeout_sec", 10),
                }
                if agent_name == "claude" and hdef.get("fail_closed"):
                    handler["onFailure"] = "block"
                if agent_name == "codex":
                    handler["commandWindows"] = cmd

                group: dict[str, Any] = {"hooks": [handler]}
                matcher = hdef.get("matchers", {}).get(agent_name)
                if matcher:
                    group["matcher"] = matcher
                preserved.append(group)
            hooks_obj[ev_name] = preserved

        data["hooks"] = hooks_obj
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


def opted_in_mcp(home: pathlib.Path) -> set[str]:
    """Machine-local opt-in names for registry servers marked opt_in (stored in the harness state file)."""
    names = _read_json_safe(home / ".agent-harness" / "state.json").get(OPT_IN_STATE_KEY)
    return {n for n in names if isinstance(n, str)} if isinstance(names, list) else set()


def _launch(spec: dict[str, Any], agent: str | None) -> tuple[str, list[str]]:
    command = spec["command"]
    args = [*spec.get("args", []), *spec.get("target_args", {}).get(agent, [])]
    if spec.get("windows_cmd_wrapper") and sys.platform == "win32":
        # .cmd shims such as npx cannot be spawned directly by stdio MCP clients on native Windows.
        return "cmd", ["/c", command, *args]
    return command, args


def _is_managed_entry(spec: dict[str, Any], entry: Any) -> bool:
    prefix = f'{spec.get("package", "")}@'
    args = entry.get("args") if isinstance(entry, dict) else None
    return bool(spec.get("package")) and isinstance(args, list) and any(
        isinstance(a, str) and a.startswith(prefix) for a in args
    )


def _format_mcp_json_entry(spec: dict[str, Any], agent: str | None = None) -> dict[str, Any]:
    if spec.get("transport") == "http":
        return {"url": spec["url"]}
    command, args = _launch(spec, agent)
    entry: dict[str, Any] = {"command": command, "args": args}
    if spec.get("env"):
        entry["env"] = spec["env"]
    return entry


def _format_codex_toml_mcp(servers: dict[str, dict[str, Any]]) -> str:
    lines = [BEGIN_TOML]
    for name, spec in servers.items():
        lines.append(f"[mcp_servers.{name}]")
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
                for k, v in spec["env"].items():
                    lines.append(f'{k} = "{v}"')
        lines.append("")
    lines.append(END_TOML)
    return "\n".join(lines).rstrip() + "\n"


def _has_codex_table(text: str, name: str) -> bool:
    return re.search(rf"^\s*\[mcp_servers\.{re.escape(name)}(\]|\.)", text, re.MULTILINE) is not None


def remove_optional_mcp(planner: SyncPlanner, agents: set[str], names: set[str]) -> None:
    """Remove harness-managed JSON entries of opt-in servers; the user's own entries stay.

    Codex needs no removal: its managed TOML block is re-rendered by sync_mcp without the server.
    """
    reg = json.loads((REPO_ROOT / "mcp" / "registry.json").read_text(encoding="utf-8"))
    specs = {n: sp for n, sp in reg.get("servers", {}).items() if sp.get("opt_in") and n in names}
    json_targets = [
        ("claude", planner.home / ".claude.json"),
        ("gemini", planner.home / ".gemini" / "settings.json"),
    ]
    for agent_name, tpath in json_targets:
        if agent_name not in agents or not tpath.exists():
            continue
        data = _read_json_safe(tpath)
        mcp_obj = data.get("mcpServers")
        if not isinstance(mcp_obj, dict):
            continue
        gone = [n for n, sp in specs.items() if agent_name in sp.get("targets", []) and _is_managed_entry(sp, mcp_obj.get(n))]
        if not gone:
            continue
        for n in gone:
            del mcp_obj[n]
        planner.write_text(tpath, json.dumps(data, indent=2, ensure_ascii=False) + "\n", f"mcp-remove:{agent_name}")


def sync_mcp(planner: SyncPlanner, agents: set[str], opted: set[str] | None = None) -> None:
    reg = json.loads((REPO_ROOT / "mcp" / "registry.json").read_text(encoding="utf-8"))
    servers = reg.get("servers", {})

    opted = opted_in_mcp(planner.home) if opted is None else opted

    def enabled_for(agent_name: str) -> dict[str, dict[str, Any]]:
        return {
            name: spec
            for name, spec in servers.items()
            if (spec.get("enabled") or (spec.get("opt_in") and name in opted)) and agent_name in spec.get("targets", [])
        }

    # JSON targets: Claude (~/.claude.json mcpServers), Gemini (~/.gemini/settings.json), Antigravity (~/.gemini/config/mcp_config.json)
    json_targets = [
        ("claude", planner.home / ".claude.json"),
        ("gemini", planner.home / ".gemini" / "settings.json"),
        ("antigravity", planner.home / ".gemini" / "config" / "mcp_config.json"),
    ]
    for agent_name, tpath in json_targets:
        if agent_name not in agents:
            continue
        selected = enabled_for(agent_name)
        if not selected:
            continue
        data = _read_json_safe(tpath)
        mcp_obj = data.get("mcpServers")
        if not isinstance(mcp_obj, dict):
            mcp_obj = {}
        for name, spec in selected.items():
            current = mcp_obj.get(name)
            if spec.get("opt_in") and current is not None and not _is_managed_entry(spec, current):
                planner.actions.append(f"[skip] mcp:{agent_name}: existing '{name}' entry is not harness-managed; left unchanged")
                continue
            mcp_obj[name] = _format_mcp_json_entry(spec, agent_name)
        data["mcpServers"] = mcp_obj
        planner.write_text(
            tpath,
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            f"mcp:{agent_name}",
        )

    # Codex (~/.codex/config.toml): managed TOML block to preserve all existing sections & comments
    if "codex" in agents:
        selected = enabled_for("codex")
        if selected:
            tpath = planner.home / ".codex" / "config.toml"
            existing = tpath.read_text(encoding="utf-8") if tpath.exists() else ""
            pat = re.compile(re.escape(BEGIN_TOML) + r"[\s\S]*?" + re.escape(END_TOML) + r"\n?", re.MULTILINE)
            outside = pat.sub("", existing)
            for name in [n for n, sp in selected.items() if sp.get("opt_in") and _has_codex_table(outside, n)]:
                planner.actions.append(f"[skip] mcp:codex: existing '{name}' table outside the managed block; left unchanged")
                del selected[name]
            block = _format_codex_toml_mcp(selected)
            if pat.search(existing):
                updated = pat.sub(lambda _: block, existing, count=1)
            else:
                sep = "\n" if existing and existing.endswith("\n") else ("\n\n" if existing else "")
                updated = f"{existing}{sep}{block}"
            planner.write_text(tpath, updated, "mcp:codex")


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
    if paired or existing.get("paired"):
        core_fields["paired"] = True
    unchanged_core = all(existing.get(k) == v for k, v in core_fields.items())
    last_checked = existing.get("last_checked_at") if (unchanged_core and existing.get("last_checked_at")) else time.time()
    state = {**existing, **core_fields, "last_checked_at": last_checked}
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
    if apply and planner.backup and planner.backup_root.exists():
        print(f"\nBackup saved to: {planner.backup_root}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"[sync] Local verification or update failed: {exc}. Check both installs and rerun the update.")
