#!/usr/bin/env python3
"""Verify agent-harness repository integrity, schemas, instruction budgets, and secret/PII hygiene."""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

PII_AND_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Private Key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("GitHub Token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("GitLab PAT", re.compile(r"\bglpat-[A-Za-z0-9_\-]{16,}\b")),
    ("OpenAI/Anthropic Key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}\b")),
    ("Hardcoded Windows User Path", re.compile(r"C:\\Users\\[A-Za-z0-9_.\-]+\\")),
    ("Private LAN IP", re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b")),
]

SKIP_SECRET_SCAN = {
    "hooks/core/secret_guard.py",
    "scripts/verify.py",
    "tests/test_hooks.py",
}


def verify_repo() -> list[str]:
    errors: list[str] = []

    # 1. VERSION & Instruction line budgets
    ver_path = REPO_ROOT / "VERSION"
    if not ver_path.exists():
        errors.append("Missing VERSION file at repo root")
    else:
        ver_txt = ver_path.read_text(encoding="utf-8").strip()
        if not re.match(r"^\d+\.\d+\.\d+$", ver_txt):
            errors.append(f"Invalid SemVer in VERSION: {ver_txt!r}")

    base_path = REPO_ROOT / "instructions" / "base.md"
    base_text = base_path.read_text(encoding="utf-8")
    base_lines = base_text.splitlines()
    if len(base_text) > 7500:
        errors.append(f"instructions/base.md exceeds 7500-char budget ({len(base_text)} chars)")
    elif len(base_lines) > 65:
        print(f"[advisory] instructions/base.md has {len(base_lines)} lines ({len(base_text)} chars); consider pruning via harness-eval.")
    for ov in (REPO_ROOT / "instructions" / "overlays").glob("*.md"):
        ov_text = ov.read_text(encoding="utf-8")
        ov_lines = ov_text.splitlines()
        if len(ov_text) > 2500:
            errors.append(f"instructions/overlays/{ov.name} exceeds 2500-char budget ({len(ov_text)} chars)")
        elif len(ov_lines) > 20:
            print(f"[advisory] instructions/overlays/{ov.name} has {len(ov_lines)} lines ({len(ov_text)} chars).")

    # 2. JSON files valid
    for jf in REPO_ROOT.rglob("*.json"):
        if ".git" in jf.parts:
            continue
        try:
            json.loads(jf.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid JSON in {jf.relative_to(REPO_ROOT)}: {exc}")

    # 3. Skills frontmatter check
    skills_dir = REPO_ROOT / "skills"
    skill_dirs = sorted(p for p in skills_dir.iterdir() if p.is_dir())
    if not skill_dirs:
        errors.append("No skills found in skills/")
    for sdir in skill_dirs:
        smd = sdir / "SKILL.md"
        if not smd.exists():
            errors.append(f"Missing SKILL.md in skills/{sdir.name}")
            continue
        txt = smd.read_text(encoding="utf-8")
        if not txt.startswith("---\n"):
            errors.append(f"skills/{sdir.name}/SKILL.md missing YAML frontmatter")
            continue
        fm_end = txt.find("\n---", 4)
        if fm_end == -1:
            errors.append(f"skills/{sdir.name}/SKILL.md unclosed YAML frontmatter")
            continue
        fm = txt[4:fm_end]
        if f"name: {sdir.name}" not in fm:
            errors.append(f"skills/{sdir.name}/SKILL.md frontmatter name mismatch")
        if "description:" not in fm:
            errors.append(f"skills/{sdir.name}/SKILL.md missing description")

    # 4. Workflows syntax sanity & @models markers
    wf_dir = REPO_ROOT / "workflows"
    for ts in sorted(wf_dir.glob("*.ts")):
        txt = ts.read_text(encoding="utf-8")
        if "/* @models-start */" not in txt or "/* @models-end */" not in txt:
            errors.append(f"workflows/{ts.name} missing @models-start/@models-end markers")
        if re.search(r"^\s*import\s+", txt, re.MULTILINE):
            errors.append(f"workflows/{ts.name} has top-level import (T3 workflows must be standalone single-file TS)")
        if "workflow(" not in txt:
            errors.append(f"workflows/{ts.name} missing workflow(...) registration")

    # 4b. Opt-in MCP servers stay off by default, pinned, and free of installer/hook entry points
    registry = json.loads((REPO_ROOT / "mcp" / "registry.json").read_text(encoding="utf-8"))
    hook_defs = json.loads((REPO_ROOT / "hooks" / "manifests" / "hooks.registry.json").read_text(encoding="utf-8")).get("hooks", [])
    for name, spec in registry.get("servers", {}).items():
        if not spec.get("opt_in"):
            continue
        args = [*spec.get("args", []), *(a for v in spec.get("target_args", {}).values() for a in v)]
        if spec.get("enabled"):
            errors.append(f"mcp/registry.json: opt-in server '{name}' must keep enabled=false")
        if not any(re.fullmatch(re.escape(spec.get("package", "?")) + r"@\d+\.\d+\.\d+", a) for a in args):
            errors.append(f"mcp/registry.json: opt-in server '{name}' must pin '<package>@x.y.z' in args")
        if {"setup", "hook", "upgrade"} & set(args):
            errors.append(f"mcp/registry.json: opt-in server '{name}' must run the MCP server only (no setup/hook/upgrade)")
        pin = next((m.group(1) for a in args if (m := re.fullmatch(re.escape(spec.get("package", "?")) + r"@(\d+\.\d+\.\d+)", a))), None)
        for hdef in hook_defs:
            if hdef.get("covers") == name:
                if hdef.get("opt_in") or not hdef.get("fail_closed"):
                    errors.append(f"hooks.registry.json: guard '{hdef.get('id')}' covering '{name}' must stay fail-closed and not be opt-in")
                continue
            if name in json.dumps(hdef) and hdef.get("opt_in") != name:
                errors.append(f"hooks.registry.json: '{hdef.get('id')}' references opt-in server '{name}' without opt_in")
            if hdef.get("opt_in") != name:
                continue
            if hdef.get("fail_closed"):
                errors.append(f"hooks.registry.json: opt-in hook '{hdef.get('id')}' must fail open")
            if not set(hdef.get("agents", [])) <= set(spec.get("targets", [])):
                errors.append(f"hooks.registry.json: opt-in hook '{hdef.get('id')}' targets agents the server does not support")
            script = REPO_ROOT / "hooks" / "core" / hdef.get("script", "?")
            if not script.is_file() or f'PINNED = "{pin}"' not in script.read_text(encoding="utf-8"):
                errors.append(f"hooks/core/{hdef.get('script')}: PINNED must equal the registry pin {pin}")

    # 5. Secret / PII scan across tracked files
    for f in REPO_ROOT.rglob("*"):
        if not f.is_file() or ".git" in f.parts or "__pycache__" in f.parts:
            continue
        rel = f.relative_to(REPO_ROOT).as_posix()
        if rel in SKIP_SECRET_SCAN:
            continue
        try:
            content = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for label, pat in PII_AND_SECRET_PATTERNS:
            if pat.search(content):
                errors.append(f"Hygiene violation ({label}) in {rel}")

    return errors


def verify_installed(home: pathlib.Path) -> list[str]:
    # Include rendered model options, managed blocks and copied files, not just their paths.
    state_path = home / ".agent-harness" / "state.json"
    if not state_path.is_file():
        return ["Missing installed harness state"]
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or not all(state.get(k) for k in ("agents", "components", "python_bin")):
            return ["Incomplete installed harness state"]
    except (OSError, ValueError):
        return ["Cannot read installed harness state"]
    result = subprocess.run([
        sys.executable, "-B", str(REPO_ROOT / "scripts" / "sync.py"), "--check", "--home", str(home),
        "--agents", state["agents"], "--only", state["components"], "--python-bin", state["python_bin"],
    ], capture_output=True, text=True)
    errors: list[str] = []
    if result.returncode != 0:
        errors.append(result.stderr.strip() or "Installed content check failed")

    # Advisory checks for multi-machine drift, Codex hook trust completeness, and Claude history retention.
    comps = {c.strip().lower() for c in str(state.get("components", "")).split(",") if c.strip()}
    agents = {a.strip().lower() for a in str(state.get("agents", "")).split(",") if a.strip()}
    if "all" not in comps and "hooks" not in comps:
        print("[advisory] hooks component is not installed; auto_sync and safety guards are inactive on this machine.")
    if "all" in agents or "claude" in agents:
        csettings = home / ".claude" / "settings.json"
        if csettings.is_file():
            try:
                days = json.loads(csettings.read_text(encoding="utf-8")).get("cleanupPeriodDays")
                if isinstance(days, bool) or not isinstance(days, (int, float)) or not (days >= 180):
                    print(f"[advisory] Claude cleanupPeriodDays is {days!r} (< 180); run sync.py --apply --only hooks to preserve 6+ months of history.")
            except (OSError, ValueError):
                pass
    if ("all" in agents or "codex" in agents) and ("all" in comps or "hooks" in comps):
        try:
            sys.path.insert(0, str(REPO_ROOT / "scripts"))
            import optional_mcp  # type: ignore

            records = optional_mcp.codex_trust_records(home)
            if records is not None:
                missing, modified, _ = records
                if missing:
                    print(f"[advisory] Codex untrusted harness hooks ({len(missing)}): {', '.join(missing)}")
                if modified:
                    print(f"[advisory] Codex modified harness hooks ({len(modified)}): {', '.join(modified)}")
        except Exception:
            pass
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify agent-harness repository and optional installation.")
    parser.add_argument("--installed", action="store_true", help="Also verify installed files under HOME.")
    parser.add_argument("--home", default=None, help="Override HOME directory for --installed check.")
    args = parser.parse_args()

    errors = verify_repo()
    if args.installed:
        home = pathlib.Path(args.home).expanduser().resolve() if args.home else pathlib.Path.home()
        errors.extend(verify_installed(home))

    if errors:
        print("VERIFICATION FAILED:")
        for e in errors:
            print(f"  - {e}")
        return 1

    print("VERIFICATION PASSED: repo schemas, line budgets, skills, workflows, and secret/PII hygiene are clean.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
