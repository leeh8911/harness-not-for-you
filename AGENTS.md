# AGENTS.md — Agent Harness Repository Contract

This repository is the **Single Source of Truth (SSOT)** for the user's personal multi-agent harness across **Claude Code**, **OpenAI Codex**, **Gemini CLI / Antigravity**, and **T3 Code Workflows**.

## Commands First

- Verify repo integrity & secret hygiene: `python scripts/verify.py`
- Run unit tests: `python -m unittest discover -s tests -v`
- Preview sync plan (no writes): `python scripts/sync.py --dry-run`
- Apply sync with backup: `python scripts/sync.py --apply --backup`

*(On Windows, if `python` points to the Microsoft Store stub, use `py -3` or a real Python 3.11+ binary; on WSL/Linux, use `python3`.)*

## When Asked to Set Up / Sync a Machine

Read `SETUP.md` and follow its exact sequence:
1. Inspect the host environment (OS, available Python 3.11+, installed agent config directories, T3 workflows directory).
2. Always run `scripts/sync.py --dry-run` first and show the user the exact target paths and component list.
3. Ask for confirmation before running `--apply --backup` unless the user explicitly authorized immediate application.
4. Never overwrite secrets, OAuth credentials, `.claude.json` session caches, or cloud-synced skill buckets (`synced/`, `.system/`).
5. Run `scripts/verify.py` after changes and report any remaining manual steps (environment variables for MCP servers, native plugin installation commands).

## Boundaries

- **Always**: Keep global instructions concise (`instructions/base.md` <= 60 lines; each overlay <= 20 lines). Keep skills modular and non-overlapping. Run `scripts/verify.py` and unit tests after editing scripts, hooks, or workflows.
- **Ask First**: Applying live changes to `~/.claude`, `~/.codex`, `~/.gemini`, `~/.agents`, or `~/.t3/workflows`; enabling/disabling hooks on a live machine; pushing to remote.
- **Never**: Commit API keys, passwords, tokens, private IPs, or company-confidential names into this repository. Never allow an agent to silently self-modify global rules or add new hooks without explicit user approval.

## Repository Layout & SSOT Rules

- `instructions/base.md` + `instructions/overlays/*.md` -> rendered into managed blocks in each agent's global instruction file.
- `skills/<name>/SKILL.md` -> shared across agents; do not duplicate skill prose inside `workflows/*.ts`.
- `hooks/core/*.py` + `hooks/manifests/hooks.registry.json` -> deterministic static guards; adapters normalize per-agent JSON schemas.
- `mcp/registry.json` -> single MCP definitions; secrets MUST remain `${ENV_VAR}` placeholders.
- `plugins/manifest.json` -> declarative native plugin inventory (do not force cross-runtime plugin conversion).
- `workflows/models.json` + `workflows/*.ts` -> T3 Code single-file workflows (no relative TS imports; `sync.py` injects the `@models` block from `models.json`).
