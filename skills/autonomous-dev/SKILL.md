---
name: autonomous-dev
description: >-
  Run the multi-model Autonomous Driving TDD development pipeline (Triage -> Design with Astra/Sol & Mandatory Claude/Gemini Design Review -> Red-Green-Refactor TDD -> Independent Cross-Verification -> TDD Fix Loop).
  Use when the user invokes /autonomous-dev or asks for a full multi-model TDD pipeline with independent cross-verification.
  Do not use for small isolated edits, quick Q&A, or pure document work.
---

# Autonomous Driving TDD Pipeline (`/autonomous-dev`)

Run a structured, multi-model, TDD-first development pipeline that separates design, design review, implementation, and verification across providers.

## Execution Mode Selection

- **Mode A — In-Thread Orchestration (Default)**: Run directly in the current thread using `orchestrator_capabilities` + `delegate_task`, preserving 100% of active conversation context. Never poll running delegates.
  - When calling `delegate_task`, set `role` strictly to one of the 6 allowed enum values: `research` (Stage 0 triage), `design` (Stage 1A planning), `review` (Stage 1B design review & Stage 3 verification), `test` (TDD RED), `implementation` (TDD GREEN/REFACTOR), or `general`. Never pass custom strings such as `developer` or `implementer`.
- **Mode B — Durable T3 Workflow**: Use ONLY when the user asks to run in the background, overnight, or via T3 Workflows:
  - Windows: `& "$env:USERPROFILE\.t3\bin\t3.cmd" workflow start autonomous-dev --key "<unique-key>" --input '<json>'`
  - WSL/Linux: `$(ls -1 ~/.t3/wsl-runtime/*/t3 | head -n 1) workflow start autonomous-dev --key "<unique-key>" --input '<json>'`

## Pipeline Stages (SSOT Reference)

### Stage 0 — Triage (`codexSol`, read-only)
Classify across 5 axes (honoring any user override):
1. `riskLevel`: `standard` (default, including routine refactoring & simple numeric tuning) vs `high-risk` (safety-barrier/E-stop/MRM/watchdog logic, top-level driving mode state machine, fail-safe policy, actuator/CAN sign-unit-coordinate contracts).
2. `scope`: `local` vs `cross-module` (2+ packages/nodes, shared `.msg`/`.srv`/`.action`/IDL/header contracts, or ~5+ files across modules).
3. `specClarity`: `clear` vs `ambiguous`.
4. `introducesNewRestriction`: `true` if adding/tightening any rejection, stop, cancel, or stricter default.
5. `simpleTuningOrCleanup`: `true` if the task is a straightforward parameter/constant cleanup or routine tuning without new control/state logic.

### Stage 1A — Design & TDD Plan (read-only; Astra / Sol Enabled)
- **Default Planner Routing** (can be overridden by `planner: "codexSol" | "codexAstra" | "claudeOpus" | "geminiNeon"`):
  - `standard + clear + simpleTuningOrCleanup` (`local` or simple `cross-module` parameter cleanup) -> **`GPT-6.2-Sol`** (`codexSol`)
  - `standard + clear` (regular `local` or `cross-module` feature/refactoring) -> **`GPT-6.2-Astra`** (`codexAstra`)
  - `high-risk` or `ambiguous`:
    - `local` -> **`GPT-6.2-Astra`** (`codexAstra`)
    - `cross-module` -> **`GPT-6.2-Astra`** (`codexAstra`, optionally preceded by `Gemini 4 Neon` cross-module context scan if needed)
- **Follow the `design-gap-check` skill protocol in full** (4-way decision record, `Producer -> Transform -> Override -> Consumer` trace, Newly Stopped Cases, and 3-tier resolution).

### Stage 1B — Mandatory Independent Design Review & Intent-Gap Gate (read-only; Claude / Gemini)
**Hard Rule**: Every design MUST be reviewed by at least one independent **Claude (`claudeOpus`) or Gemini (`geminiNeon`)** reviewer from a provider different from the planner (can be overridden via `designReview: "claude" | "gemini" | "both"`).
- When planner is **Codex (`codexSol` / `codexAstra`)**:
  - `standard + local + clear` -> **`Claude Opus 5.5`** reviews architecture, scenarios, and intent gaps.
  - `standard + cross-module + clear` -> **`Gemini 4 Neon`** reviews cross-module impact, parameter consumer chains, and scenarios (add **`Claude Opus 5.5`** in parallel if `introducesNewRestriction` or blocking gaps exist).
  - `high-risk` or `ambiguous`:
    - `local` -> **`Claude Opus 5.5`** (blind design + intent-gap review).
    - `cross-module` -> **`Claude Opus 5.5` + `Gemini 4 Neon`** in parallel (blind design + cross-module + intent-gap review).
- When planner is overridden to **`claudeOpus`** -> **`Gemini 4 Neon`** MUST review.
- When planner is overridden to **`geminiNeon`** -> **`Claude Opus 5.5`** MUST review.
- Reconcile all reviewer findings into `FinalPlan` without suppressing material issues, resolve any Tier-1 blocking questions with the user, and confirm plan approval before editing code (unless auto-approved).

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
