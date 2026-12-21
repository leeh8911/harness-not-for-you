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
Classify across 6 axes (honoring any user override):
1. `riskLevel`: `standard` (default, including routine refactoring & simple numeric tuning) vs `high-risk` (safety-barrier/E-stop/MRM/watchdog logic, top-level driving mode state machine, fail-safe policy, actuator/CAN sign-unit-coordinate contracts).
2. `scope`: `local` vs `cross-module` (2+ packages/nodes, shared `.msg`/`.srv`/`.action`/IDL/header contracts, or ~5+ files across modules).
3. `specClarity`: `clear` vs `ambiguous`.
4. `introducesNewRestriction`: `true` if adding/tightening any rejection, stop, cancel, or stricter default.
5. `simpleTuningOrCleanup`: `true` if the task is a straightforward parameter/constant cleanup or routine tuning without new control/state logic.
6. `difficulty`는 명확한 단일 변경이면 `standard`, 모듈 간 계약 변경이나 여러 가설을 대조해야 하면 `complex`로 분류한다. 하나의 난제를 깊이 검토할 때는 `hard`, 여러 가설이나 계약을 독립적으로 나눠 검증할 수 있는 최고난도 작업은 `exceptional`, 명확한 성공 조건을 두고 장시간 실험과 재검증을 반복해야 하면 `long-horizon`을 선택한다. 단순 대기나 불명확한 목표는 장기 실험에 해당하지 않는다.

Mode A에서 Astra를 직접 위임할 때 `target.model`은 `gpt-6.3-astra`, `target.options.reasoningEffort`는 조회·일반 구현·테스트·작은 후속이면 `medium`, 복잡한 구현·분석·설계는 `high`로 지정한다. 로봇 프로젝트도 조회는 `medium`, 동작 구현은 `high`다. TF·시각·좌표 계약이 얽힌 진단이나 설계 조건이 충돌할 때만 `xhigh`를 검토한다. 이전 강도가 높아도 재시도나 후속에 물려주지 않는다.

Mode B에서는 `difficulty`와 `riskLevel`에 따라 자동으로 최대 `high`까지 쓴다. Astra 설계는 `high`로 시작한다. `astraEffort`로 요청한 높은 강도는 최초 Astra 설계에 한정한다. 설계자가 다른 계열이거나 `persistent`이면 Astra 구현에 적용한다. 설계 보완과 결함 수정은 자동으로 올리지 않는다. 주행에 영향을 주면 다른 계열이 검증하고 실기기 주행이나 배포 전에 별도 승인을 받는다.

`xhigh` 이상은 해당 단계에 필요한 이유를 한 줄로 알린다. `max`·`ultra`·`persistent`는 사용자가 명시적으로 요청하거나 승인한 경우에만 쓴다. `persistent`는 완료 조건이 분명하고 오프라인에서 스스로 반복 검증할 수 있는 장기 과제에 한한다. 워크플로우에는 각각 `astraReason`, `astraApproved`, 장기 과제라면 `difficulty: "long-horizon"`과 `offlineCheck`·`completionCriteria`를 함께 지정한다.

### Before design — Establish intent

Read the user's request and any intent document they supplied. If the purpose (WHY), observable completion criteria (GOAL), or a consequential scope choice is unclear, invoke [interview-me](../interview-me/SKILL.md) before drafting a plan. A clear, self-contained change can proceed directly.

Ask one question per turn. Give your tentative answer and its basis so the user can correct it. For a material design choice, describe current behavior, distinguish observed failures from possible ones, and explain the result of each plausible alternative. Clarify exclusions or outcomes to avoid when they affect the choice. Treat conventional requests such as “make it scalable” as prompts to uncover the actual use case.

Show the intent in the user's language, including WHY, observable GOAL, agreed constraints, exclusions, and material open questions. The user can challenge the summary with a previously undiscussed choice. On confirmation, offer a Markdown handoff (e.g. `intent.md`) or a fresh design thread. For a durable run these are explicit choices in the confirmation prompt; plan auto-approval does not answer interview questions. Give the planner, reviewers, and implementers the confirmed brief including original technical requirements. Discard superseded guesses and reclassify the agreed scope before selecting models.

If detailed design conflicts with an agreed goal or exclusion, identify the conflict and bring it back to the user. Change the higher-level intent only after discussing and confirming the revision.

### Stage 1A — Design & TDD Plan (read-only; Astra / Sol Enabled)
- 위험도와 난도가 모두 `standard`이고 요구가 명확하며 새 제약이 없는 단순 정리만 GPT-6.2 Sol(`codexSol`)에 맡긴다. 나머지는 GPT-6.3 Astra(`codexAstra`)가 설계한다. `planner`로 `codexSol`, `codexAstra`, `claudeOpus`, `geminiNeon`을 직접 지정할 수 있다.
- 난도를 지정하지 않았다면 단순 정리를 제외한 모듈 간 변경, 해석이 갈리는 설계, 새 제약이 있는 작업의 난도를 최소 `complex`로 분류한다.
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
- 위험도와 난도가 모두 `standard`이면 단일 스레드에서 진행한다. 단일 모듈은 Sonnet, 여러 모듈은 Neon이 담당하며 GREEN 실패 시 상대 모델이 한 번 인계받는다.
- 고위험이거나 난도가 `complex` 이상이면 Sonnet이 실패하는 테스트를 작성하고 Astra가 구현한다. GREEN 실패 시 Opus가 인계받는다. Sonnet이 리팩터링하고 테스트를 다시 실행한다.

### Stage 3 — Independent Cross-Verification (read-only, non-overlapping provider)
**Hard Rule**: Never let the GREEN implementer verify its own code.
- 매 회차마다 현재 GREEN 담당자의 제공자를 제외하고 과거 GREEN 시도에도 참여하지 않은 계열을 우선한다. 조건이 같으면 Astra, Neon, Opus 순이다. 일반 위험은 한 명, 고위험은 두 명을 새 스레드에 배정한다.
- 검증자에게는 사용자 요구사항과 확정 답변(질문의 번호별 선택지 포함), 사용자가 지정한 `offlineCheck`·`completionCriteria`, `testCommand`, 변경 파일 경로만 전달한다. 설계 요약·아키텍처 결정·가정·계획 단계의 시나리오와 완료 기준, 구현자의 요약과 통과 보고는 전달하지 않는다.
- 검증자는 `git diff`를 직접 읽고 `testCommand`와 관련 빌드·정적 검사를 실행한 뒤, 요구사항에서 시나리오를 스스로 도출해 엣지 케이스·회귀·누락을 반증하듯 찾는다. 단위·좌표·시간 기준도 확인한다.

### Stage 4 — TDD Fix Loop (2 rounds by default)
검증에서 실패나 차단 결함이 나오면 Sonnet이 회귀 테스트를 먼저 작성한다. 첫 수정은 직전 GREEN 담당자가 수행하며 두 번째 수정부터 Opus가 맡는다. 테스트를 약화하지 말고 매번 검증자를 다시 선정한다. 기본 수정 횟수는 2회다. 미해결 항목은 사용자에게 알리고, 지적을 안고 수락한 결과와 검증 통과를 구분한다. 기존 실행 기록에서 대체 구현과 검증 후 재작업을 구분해 집계한다.
