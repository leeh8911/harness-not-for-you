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

### 사용량 제한 및 실행 경로 장애 복구

- 제공자가 사용량 또는 quota 제한(`RESOURCE_EXHAUSTED`, `429`)을 명시해 서브에이전트가 계속 작업할 수 없거나, 같은 스레드에서 한도 오류가 2회 연속 발생하면 아래 단계의 모델·제공자 지정과 서로 다른 제공자 요구보다 작업 가능한 다른 프로바이더 에이전트로의 교체를 우선한다. 이 경우 교체는 사전 승인된 것으로 보고 재승인을 요청하지 않는다. 단, 사용자가 직접 지정한 모델은 바꾸기 전에 묻는다. 일반 오류나 테스트 실패에는 이 예외를 적용하지 않는다.
- Claude 모델은 항상 `claudeAgent` 프로바이더로 호출하며 Antigravity 등 타 프로바이더 경유로 우회하지 않는다.
- Mode A에서 `t3_thread_send`로 후속 지시를 보내기 전에는 대상 스레드 상태와 worktree 존재를 확인하고, `t3_workspace_missing`이나 `thread_not_sendable`이 1회 발생하면 같은 스레드에 재시도하지 말고 최신 커밋·변경·검증 결과를 새 `delegate_task`로 즉시 인계한다.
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

- 현재 유스케이스를 충분히 검증하는 최소 테스트와 근거를 제시한다. 기존 테스트를 재사용하고 시나리오마다 테스트를 만들거나 개수를 늘리지 않는다.

### Stage 1B — Mandatory Independent Design Review & Intent-Gap Gate (read-only; Claude / Gemini)
검토자는 테스트 전략의 누락, 중복과 구현 결합을 확인하고 수정 사항을 계획에 반영한다. 단, **차단(blocking) 항목은 실제 설정과 호출 순서로 도달 가능하며 런타임 동작이나 안전 경계를 바꾸는 결함으로 한정한다.** 이론적 순서, 테스트 스크립트 민감도, 스타일 지적은 비차단 메모로만 남기고 변이 시험이나 검증 도구 자체 점검은 요구하지 않는다.

**Hard Rule**: Every design MUST be reviewed by at least one independent **Claude (`claudeOpus`) or Gemini (`geminiNeon`)** reviewer from a provider different from the planner (can be overridden via `designReview: "claude" | "gemini" | "both"`).
- When planner is **Codex (`codexSol` / `codexAstra`)**:
  - `standard + local + clear` -> **`Claude Opus 5.6`** reviews architecture, scenarios, and intent gaps.
  - `standard + cross-module + clear` -> **`Gemini 4 Neon`** reviews cross-module impact, parameter consumer chains, and scenarios (add **`Claude Opus 5.6`** in parallel if `introducesNewRestriction` or blocking gaps exist).
  - `high-risk` or `ambiguous`:
    - `local` -> **`Claude Opus 5.6`** (blind design + intent-gap review).
    - `cross-module` -> **`Claude Opus 5.6` + `Gemini 4 Neon`** in parallel (blind design + cross-module + intent-gap review).
- When planner is overridden to **`claudeOpus`** -> **`Gemini 4 Neon`** MUST review.
- When planner is overridden to **`geminiNeon`** -> **`Claude Opus 5.6`** MUST review.
- 권장안으로 진행할 때도 독립 검수의 테스트 전략 보완 의견을 반영한다.
- Reconcile all reviewer findings into `FinalPlan` without suppressing material issues, resolve any Tier-1 blocking questions with the user, and confirm plan approval before editing code (unless auto-approved).

### Tiered Verification Cadence (In-Thread Mode A)
대형 멀티스텝 구현에서는 매 소단계마다 전체 통합 시험이나 시뮬레이션을 반복하지 않는다.
1. **단계별(per-step)**: 변경된 패키지만 증분 빌드하고 관련 단위 테스트(예: 해당 CTest/pytest)만 실행한다.
2. **묶음 완료 시(per-batch)**: 논리적 작업 묶음이 끝난 시점에 이종 프로바이더 독립 교차 검증을 1회 실행한다.
3. **통합·병합 시(per-merge)**: 전체 통합 시험이나 가상 로봇 시뮬레이션은 브랜치 병합 전후에 1회 실행한다.

### Stage 2 — Strict TDD

Mode A와 B 모두 `~/.agent-harness/state.json`의 `python_bin`으로 `repo_dir/scripts/tdd_evidence.py`를 실행한다. Mode A에서는 오케스트레이터가 직접 호출하고 Mode B에서는 워크플로우의 `step`에서 호출한다. 사용자 지정 명령을 우선하고 없으면 계획에서 확인한 저장소의 기존 명령을 사용한다. 수정 전부터 Git 루트에서 실행할 수 있는 명령을 쓴다. 공유 CMakeLists.txt는 테스트 전용 파일 목록에서 뺀다. 수집기는 Windows에서 `cmd.exe`, POSIX에서 `/bin/sh`로 명령을 실행한다.

1. 수정 전에 Git 루트에서 아래와 같은 JSON을 표준 입력으로 전달한다. `worktreePath`에는 `git rev-parse --show-toplevel`의 실제 절대 경로를 넣는다.
   ```json
   {"stage":"baseline","worktreePath":"/project","testCommand":"python -m unittest","staticMode":"report"}
   ```
2. 기준선에서 같은 테스트를 실행한다. 기존 실패(`preexisting`)나 환경·빌드 오류가 있으면 먼저 원인을 보고하고 중단한다. 테스트가 아직 없는 경우(`empty`)는 기준선에만 허용한다. 이후 단계마다 같은 설정으로 실행하되 직전 출력의 `directory`와 `tree`를 입력에 추가한다. `stage`는 `tdd-red`, `tdd-green`, `tdd-green-fallback`, `tdd-refactor`, `tdd-recovery`, `verify-0`, `fix-red-1`, `fix-green-1`처럼 구분한다. `testFiles`에는 테스트 전용 파일 경로를 누적한다. 최초 RED와 회귀 테스트 RED에서 공유 CMakeLists.txt에서 `BUILD_TESTING` 블록, `ament_add_gtest`나 `add_executable`과 `gtest_discover_tests`를 통한 테스트 등록, 새 테스트 타깃에 연결한 라이브러리와 의존성은 `registrationFiles`로 따로 확인한다. 다른 빌드 변경이 섞이면 중단한다. RED에는 예상한 단언 실패의 고유한 출력 한 줄을 `expectedFailure`에 넣는다. 리팩터링과 복구, 결함 수정 완료 시 `runStatic: true`를 추가한다.
3. 각 단계의 실제 종료 코드, 변경 파일, 테스트 변경, 경과 시간, 실패 원인과 판단 근거를 기록한다. 임시 디렉터리에 단계별 로그와 diff가 남는다. 원문과 경로는 평가용 지표에 복사하지 않는다. 수집 실패나 검사 중 파일 변경이 있으면 중단한다. 테스트 건너뛰기·검사 범위 축소·검증 약화를 허용하지 않는다. 중복 테스트 파일을 통합할 때만 삭제를 허용하고, 실제로 변경된 대상 테스트의 경로와 전후 검출력이 같은 근거를 대조한다. 단언 삭제 신호가 있으면 변경 전후의 검출력을 대조한다.
4. 기본 `staticMode=report`에서는 빠른 정적 검사 결과를 보고한다. 프로젝트에 설정된 Ruff 또는 npm의 ESLint·Biome lint 명령을 탐지한다. 필요한 경우 `staticCommand`로 읽기 전용 명령을 지정한다. 같은 명령의 기준선과 파일·규칙·메시지별 경고 수를 비교한다. `new-only`에서 새 경고나 비교 불가 상태는 수정하거나 사용자가 사유를 명시해 예외를 승인할 때까지 차단한다. `off`는 비활성화, `heavyCheck: true`는 CI에서 실행할 항목으로 기록한다. CI 실행이나 통과를 추정하지 않는다. 미탐지, 실행 오류, 기준선 부재도 구분한다. 명령이 성공해도 출력을 해석할 수 없으면 `unparsed`로 기록하고 `new-only`에서는 차단한다.

위험도와 난도가 모두 `standard`이면 단일 모듈은 Sonnet, 여러 모듈은 Neon이 같은 스레드에서 담당한다. 나머지는 Sonnet이 RED와 리팩터링을, Astra가 GREEN을 담당한다.

- RED에서는 공개 계약에 필요한 최소 테스트를 작성한다. 의도한 단언 실패가 실제 로그에 있는지 확인한다. 빌드나 import에 신규 API 선언이 필요하면 설계의 `targetFiles` 안에서 빈 선언이나 미구현 스텁만 추가하고 실제 경로를 `declarationFiles`에, 필요성을 `evidence`에 기록한다. 환경·컴파일 오류는 RED로 인정하지 않는다. 특성화(`characterization`)나 이미 충족된 동작(`already_satisfied`)은 실행에 성공하고 구체적인 근거가 있을 때만 인정한다.
- GREEN에서는 프로덕션 코드만 수정한다. 실패하면 일반 경로에서는 상대 모델, 나머지는 Opus가 한 번 인계받는다. 빌드·import 실패는 실제 코드 변경과 오류를 대조해 구현 회귀임이 확인되면 테스트 실행 전에도 인계한다. GREEN 에이전트가 작성 도중 중단되고 남은 코드가 빌드되지 않으면 실제 변경분과 오류 로그를 한 번 인계한다. 환경 오류, 불명확한 원인이나 테스트 약화는 인계로 넘기지 않는다. 폴백도 실패하면 중단한다.
- REFACTOR에서는 공개 동작을 보존하고 `refactorGoals`를 참고해 중복, 이름, 불필요한 분기와 추상화를 검토한다. `changed`, `no_change`, `deferred` 중 하나와 근거를 남긴다. 실패하면 한 번만 복구한다. 빌드·import 오류를 포함해 변경 근거가 확인된 구현 회귀는 코드만 수정한다. 내부 구현에 결합된 테스트는 공개 계약과 검증 강도를 유지하면서 테스트만 수정하고 변경 근거와 diff를 보존한다. 원인이 불명확하거나 복구가 실패하면 중단한다.
- GREEN, 폴백, 리팩터링, 복구, 결함 수정의 성공 조건은 동일하다. 같은 명령에서 실제 종료 코드가 0이고 실행한 테스트가 있으며 실패가 없어야 한다. 보고와 실행 결과가 다르면 통과로 처리하지 않는다.

### Stage 3 — Independent Cross-Verification

- 테스트, 구현, 리팩터링, 복구 및 수정 작성자의 제공자를 매회 제외한다. 실패한 시도의 변경도 포함한다. 일반 위험은 한 명, 고위험은 가능하면 두 명을 새 스레드에 배정한다. 한 계열만 남으면 그 사실을 보고하고 한 명이 전체를 검토한다. 독립 검증자가 없으면 중단한다.
- 사용자 요구사항, 확정 답변과 선택지, 사용자가 지정한 `offlineCheck`·`completionCriteria`, 테스트 명령, 실제 변경 경로와 diff, 테스트 변경 근거만 전달한다. 설계자의 시나리오·가정·결론과 작성자의 통과 보고, 판정 임계값은 가린다.
- 모든 검증자는 실제 변경분을 읽고 테스트와 관련 빌드·빠른 정적 검사를 실행한다. 요구사항에서 시나리오를 직접 도출해 누락, 회귀, 경계조건, 단위·좌표·시간을 확인한다. RED 선언에 동작 구현이 섞이지 않았는지, 중복 테스트를 통합한 뒤에도 같은 결함을 잡는지 감사한다. 테스트 약화·모킹·내부 구현 결합과 코드 중복·이름·분기·추상화도 검토한다.
- 검증자는 `testCommand`에 지정 명령을 그대로 기록하고 추가 검사는 `summary`에 적는다. `scenariosMissingOrFailed`에서 실제로 재현한 동작 실패만 `scenariosFailed`에 같은 문구로 적는다. 오케스트레이터는 명령 양끝의 공백을 제외하고 비교한다. 재현된 결함은 수정하고 재검증한다. 명령 불일치나 근거 없는 보고만 남으면 미검증으로 처리하고 사용자에게 수락 여부를 묻는다. 지적은 `behavior`, `structure`, `static`, `test_quality`로 분류한다. `verificationGate`는 `blocker`, `major`(기본), `minor` 중 선택하며 해당 심각도 이상은 차단한다. 통과해도 모든 회차의 지적을 보존한다.

### Stage 4 — TDD Fix Loop

기본 수정 한도는 2회다. 동작 결함이면 Sonnet이 먼저 회귀 테스트로 실패를 재현한다. 검증이 누락되면 같은 회차의 RED에서 테스트를 보강한다. 의도한 단언 실패가 드러나면 그 회차의 GREEN에서 코드만 수정한다. 보강한 테스트가 바로 통과하면 근거를 기록하고 재검증한다. 보고된 동작 결함을 재현하지 못했더라도 함께 확인한 구조·정적 결함은 같은 회차에서 수정하고 재검증한다. 미재현 항목을 수락할지는 사용자에게 묻는다. 구조·정적 결함은 기존 테스트를 재실행하고 테스트 품질 결함은 테스트 자체를 교정한다. 테스트 품질 지적을 고칠 때 검출력이 유지된다는 근거가 있으면 중복 테스트를 통합할 수 있다. 누락 시나리오를 보강하는 RED에도 이 기준을 적용한다. 첫 수정은 GREEN 담당자, 두 번째부터 Opus가 맡는다. 수정 후 다시 검증한다. 별도의 리팩터링 호출이나 추가 반복을 하지 않는다. 미해결 지적을 사용자가 수락한 경우와 검증 통과를 구분한다. 검증 결과는 `scripts/workflow_metrics.py`의 표준 입력으로 전달한다.

동작 지적과 실패 시나리오에 회차별 ID를 붙인다. 기존 미재현 목록은 회귀 RED 담당자에게만 준다. 담당자는 같은 회차에 같은 원인으로 같은 동작이 실패한 보고만 한 결함으로 묶는다. 검증자가 달라도 묶을 수 있다. 오케스트레이터가 배정한 검증자별로 한 묶음에 실패 시나리오와 동작 지적을 각각 한 건까지 포함한다. 대표 항목의 `duplicateIds`에 중복 항목의 ID를 모두 적고 다른 묶음과 겹치지 않게 한다. `regressions`에는 결함마다 대표 `id`, 같은 동작과 원인으로 확인한 기존 `previousId`(없거나 불확실하면 `null`), 결함별 단언 실패 한 줄인 `failureLine`(미재현이면 빈 문자열)을 적는다. 표현·줄 번호·보고 형식이 바뀌어도 기존 ID를 유지한다. 오케스트레이터는 비어 있지 않은 줄을 수집기에 `failureLines`로 전달한다. 실제 RED의 `matchedFailures`와 대조하고 한 줄을 여러 결함의 증거로 쓰지 않는다. 미재현 지적이 섞여 있어도 누락 시나리오를 보강한 테스트가 실패하면 해당 시나리오와 실패 근거를 GREEN에 전달한다. 재현한 결함만 수정하고 GREEN이 통과한 뒤 해당 ID만 미재현 목록에서 제외한다.

- Mode A에서는 수집기 출력 한 건 또는 단계 순서대로 모은 JSON 배열을 입력한다. 최초 검증 통과, 수정 횟수와 지적까지 집계하려면 `evidence`에 배열을 넣고 확인된 `firstVerificationPassed`, `fixes`, `findings`(각 항목의 `category`와 `severity`), `recovery`를 함께 담은 JSON 객체를 입력한다. 수집기의 시간은 검사에 걸린 시간이다.
- Mode B에서는 `t3 workflow show RUN --json` 보고서를 입력한다. 단계별 시간은 작업과 검사를 모두 포함한다.
