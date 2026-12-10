---
name: autonomous-dev
description: >-
  개발 프로세스를 실행한다. 작업 분류와 의도 확인을 거쳐 설계, 독립 리뷰, 테스트 주도 개발(TDD), 독립 검증을 진행한다.
  Use when the user invokes /autonomous-dev or asks for a full multi-model TDD pipeline with independent cross-verification.
  Do not use for small isolated edits, quick Q&A, or pure document work.
---

# 개발 프로세스 (`/autonomous-dev`)

Run a structured, multi-model, TDD-first development pipeline that separates design, design review, implementation, and verification across providers.

## Execution Mode Selection

- **Mode A — In-Thread Orchestration (Default)**: Coordinate in the current thread using `orchestrator_capabilities` + `delegate_task`. Keep the interview here and give the planner a fresh brief. Never poll running delegates.
- **Mode B — Durable T3 Workflow**: Use ONLY when the user asks to run in the background, overnight, or via T3 Workflows:
  - Windows: `& "$env:USERPROFILE\.t3\bin\t3.cmd" workflow start autonomous-dev --key "<unique-key>" --input '<json>'`
  - WSL/Linux: `$(ls -1 ~/.t3/wsl-runtime/*/t3 | head -n 1) workflow start autonomous-dev --key "<unique-key>" --input '<json>'`

## Pipeline Stages (SSOT Reference)

### 사용량 제한 시 에이전트 교체

- 제공자가 사용량 또는 quota 제한을 명시해 서브에이전트가 계속 작업할 수 없으면, 아래 단계의 모델·제공자 지정과 서로 다른 제공자 요구보다 작업 가능한 에이전트로의 교체를 우선한다. 이 경우 교체는 사전 승인된 것으로 보고 재승인을 요청하지 않는다. 단, 사용자가 직접 지정한 모델은 바꾸기 전에 묻는다. 일반 오류나 테스트 실패에는 이 예외를 적용하지 않는다.
- Mode A에서는 가용 모델을 확인하고 대체할 기존 실행을 `task_cancel`로 취소한 뒤 새로운 `delegate_task`를 시작한다. 목표, 제약, 기준 커밋, 기존 변경, 완료한 검증과 남은 작업을 인계하고 실제 작업 상태를 확인해 이어간다. 실패한 호출의 부분 변경을 무조건 다시 실행하거나 덮어쓰지 않는다.
- 역할·권한·출력 스키마·TDD 단계와 검증 기준은 유지한다. 검토는 작성자와 다른 에이전트가 수행하며 가능한 경우 다른 제공자를 선택한다. 같은 제공자만 사용 가능하면 별도 검토 에이전트로 진행하고 제공자 다양성이 줄었다고 보고한다. 이를 서로 다른 제공자의 교차 검증 완료로 표현하지 않는다.
- 교체 원인, 기존 모델과 대체 모델, 이어갈 단계와 검증 범위를 사용자에게 알린다. 사용 가능한 대체 에이전트가 없으면 미완료 상태와 재개 조건을 보고한다.
- Mode B의 현재 `.ts` 구현에는 quota 오류를 감지해 모델을 교체하는 자동 복구가 없다. 이 규칙만으로 자동 재실행을 보장하지 않으며, 중단된 실행의 상태를 확인한 후 지원되는 재개 경로에서 이 교체 정책을 적용한다.

### Stage 0 — Triage (`codexSol`, read-only)
Classify across 5 axes (honoring any user override):
1. `riskLevel`: `standard` (default, including routine refactoring & simple numeric tuning) vs `high-risk` (safety-barrier/E-stop/MRM/watchdog logic, top-level driving mode state machine, fail-safe policy, actuator/CAN sign-unit-coordinate contracts).
2. `scope`: `local` vs `cross-module` (2+ packages/nodes, shared `.msg`/`.srv`/`.action`/IDL/header contracts, or ~5+ files across modules).
3. `specClarity`: `clear` vs `ambiguous`.
4. `introducesNewRestriction`: `true` if adding/tightening any rejection, stop, cancel, or stricter default.
5. `simpleTuningOrCleanup`: `true` if the task is a straightforward parameter/constant cleanup or routine tuning without new control/state logic.

### Before design — Establish intent

Read the user's request and any intent document they supplied. If the purpose (WHY), observable completion criteria (GOAL), or a consequential scope choice is unclear, invoke [interview-me](../interview-me/SKILL.md) before drafting a plan. A clear, self-contained change can proceed directly.

Ask one question per turn. Give your tentative answer and its basis so the user can correct it. For a material design choice, describe current behavior, distinguish observed failures from possible ones, and explain the result of each plausible alternative. Clarify exclusions or outcomes to avoid when they affect the choice. Treat conventional requests such as “make it scalable” as prompts to uncover the actual use case.

Show the intent in the user's language, including WHY, observable GOAL, agreed constraints, exclusions, and material open questions. The user can challenge the summary with a previously undiscussed choice. On confirmation, offer a Markdown handoff (e.g. `intent.md`) or a fresh design thread. For a durable run these are explicit choices in the confirmation prompt; plan auto-approval does not answer interview questions. Give the planner, reviewers, and implementers the confirmed brief including original technical requirements. Discard superseded guesses and reclassify the agreed scope before selecting models.

If detailed design conflicts with an agreed goal or exclusion, identify the conflict and bring it back to the user. Change the higher-level intent only after discussing and confirming the revision.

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
