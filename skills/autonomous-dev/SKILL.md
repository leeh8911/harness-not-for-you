---
name: autonomous-dev
description: >-
  Run the multi-model Autonomous Driving TDD development pipeline (Triage -> Design with design-gap-check -> Red-Green-Refactor TDD -> Independent Cross-Verification -> TDD Fix Loop).
  Use when the user invokes /autonomous-dev or asks for a full multi-model TDD pipeline with independent cross-verification.
  Do not use for small isolated edits, quick Q&A, or pure document work.
---

# Autonomous Driving TDD Pipeline (`/autonomous-dev`)

Run a structured, multi-model, TDD-first development pipeline that separates planning, implementation, and verification across providers.

## Execution Mode Selection

- **Mode A — In-Thread Orchestration (Default)**: Run directly in the current thread using `orchestrator_capabilities` + `delegate_task`, preserving 100% of active conversation context. Never poll running delegates.
- **Mode B — Durable T3 Workflow**: Use ONLY when the user asks to run in the background, overnight, or via T3 Workflows:
  - Windows: `& "$env:USERPROFILE\.t3\bin\t3.cmd" workflow start autonomous-dev --key "<unique-key>" --input '<json>'`
  - WSL/Linux: `$(ls -1 ~/.t3/wsl-runtime/*/t3 | head -n 1) workflow start autonomous-dev --key "<unique-key>" --input '<json>'`

## Pipeline Stages (SSOT Reference)

### Stage 0 — Triage (`codexSol`, read-only)
Classify across 4 axes (honoring user overrides):
1. `riskLevel`: `standard` (default, including routine refactoring & simple numeric tuning) vs `high-risk` (safety-barrier/E-stop/MRM/watchdog logic, top-level driving mode state machine, fail-safe policy, actuator/CAN sign-unit-coordinate contracts).
2. `scope`: `local` vs `cross-module` (2+ packages/nodes, shared `.msg`/`.srv`/`.action`/IDL/header contracts, or ~5+ files across modules).
3. `specClarity`: `clear` vs `ambiguous`.
4. `introducesNewRestriction`: `true` if adding/tightening any rejection, stop, cancel, or stricter default.

### Stage 1 — Design & Intent-Gap Audit (read-only)
- Route by complexity: `standard+local+clear` -> `codexAstra`; `standard+cross-module+clear` -> `geminiNeon`; `high-risk` or `ambiguous` -> `claudeOpus` (preceded by `geminiNeon` if `cross-module`).
- **Follow the `design-gap-check` skill protocol in full** (4-way decision record, `Producer -> Transform -> Override -> Consumer` trace, Newly Stopped Cases, and 3-tier resolution).
- When `high-risk`, `ambiguous`, `introducesNewRestriction`, or gaps exist, run a **blind independent evaluator** on a different provider (`claudeOpus` <-> `codexAstra`).
- Confirm plan approval (verification scenarios + 1:1 TDD units + runnable `testCommand`) before editing code unless auto-approved.

### Stage 2 — Strict TDD (`Red -> Green -> Refactor`)
Every phase executes `testCommand` and records real pass/fail counts.
- `standard`: single-thread continuous TDD (`claudeSonnet` for `local`, `geminiNeon` for `cross-module`, 1 fallback on GREEN failure).
- `high-risk`: role-split TDD to block confirmation bias — RED (`claudeSonnet`) -> GREEN (`geminiNeon`, fallback `claudeOpus`) -> REFACTOR (`claudeSonnet`).

### Stage 3 — Independent Cross-Verification (read-only, non-overlapping provider)
**Hard Rule**: Never let the GREEN implementer verify its own code.
- `standard`: `codexAstra` verifies all scenarios, units/coordinates/timing, and `testCommand`.
- `high-risk`: parallel `codexAstra` + non-implementing `claudeOpus`/`geminiNeon`.

### Stage 4 — TDD Fix Loop (up to 2 rounds)
On failure or blocker findings: write failing regression test (RED, `claudeSonnet`) -> fix production code without weakening tests (GREEN, escalating to `claudeOpus` on Round 2) -> re-verify (Stage 3). If still unresolved, escalate full findings to the user.
