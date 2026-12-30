---
name: cross-review
description: >-
  Run a blind multi-model cross-review across 2-3 independent providers (Claude, Codex, Gemini) for architecture designs, high-stakes code/MR reviews, or technical comparisons, then synthesize agreements vs disagreements.
  Use when the user asks multiple models to review/compare something independently or wants cross-provider verification without confirmation bias.
  Do not use for routine single-file edits or trivial lookups.
---

# Multi-Model Blind Cross-Review

Prevent single-model confirmation bias by collecting independent assessments from distinct providers before synthesizing.

## Execution Modes

- **Mode A — In-Thread (Default)**: Call `orchestrator_capabilities` once, then launch 2–3 read-only delegates in parallel via `delegate_task` using different providers (e.g., Claude Opus + Codex Astra + Gemini Neon). Do not share one reviewer's conclusions with another during the blind pass.
- **Mode A-Adversarial (De-Owned Comparison / Finder vs Defender)**: When comparing two architectures/harnesses or auditing existing code where status-quo bias can distort peer review, remove ownership labels ("A vs B" instead of "ours vs theirs") and assign inverted roles across distinct providers: (1) Attacker of A / Advocate of B, (2) Attacker of B / Advocate of A (forbidding circular "conflicts with A's rule" arguments), and (3) Neutral blank-slate judge. For codebase audits, run Finder (candidate discovery) followed by a different-provider Defender (proving why the code is needed via config, entry points, build scripts, and dynamic loading).
- **Mode B — Durable T3 Workflow**: When the user asks to run in the background or via T3 Workflows:
  - Windows: `& "$env:USERPROFILE\.t3\bin\t3.cmd" workflow start cross-review --key "<unique-key>" --input '<json>'`
  - WSL/Linux: `$(ls -1 ~/.t3/wsl-runtime/*/t3 | head -n 1) workflow start cross-review --key "<unique-key>" --input '<json>'`

## Blocker Scope Discipline

Only classify an issue as **blocking** when it is reachable under actual configuration/call order AND changes observable runtime behavior, data integrity, or safety boundaries. Theoretical ordering nitpicks, test-script sensitivity, and style preferences are **record-only (non-blocking)**. Do not request mutation testing or meta-audits of verification tooling unless explicitly asked.

## Blind Prompt Rules

블라인드 검토에는 GPT-6.3 Astra(`gpt-6.3-astra`)와 Claude Opus를 함께 배정한다. 기본적으로 Gemini Neon도 참여하며 Mode B에서는 `includeGemini: false`로 두 계열만 선택할 수 있다. Opus는 독립 의견이 모두 도착한 뒤에 종합한다. 원래 구현자와 같은 계열의 의견만으로 독립 검증을 마치지 않는다.

직접 위임할 때 `target.options.reasoningEffort`를 지정하고 워크플로우에서는 `astraEffort`로 지정한다. 일반 리뷰와 작은 재검토는 `standard`(`medium`), 복잡하거나 고위험인 리뷰는 `high`다. 리뷰 횟수나 프로젝트명으로 올리지 않는다. 설계 제약이 충돌하거나 TF·시각·좌표 계약을 함께 검증해야 하면 `xhigh`를 검토한다. 주행 영향은 반드시 구현자와 다른 계열이 검증한다. 검토 의견 수, 재현한 결함 수와 미해결 이견 수를 구분한다.

`xhigh` 이상은 해당 단계에 필요한 이유를 한 줄로 알린다. `max`·`ultra`·`persistent`는 사용자가 명시적으로 요청하거나 승인한 경우에만 쓴다. `persistent`는 완료 조건이 분명하고 오프라인에서 스스로 반복 검증할 수 있는 장기 과제에 한한다. 워크플로우에는 각각 `astraReason`, `astraApproved`, 장기 과제라면 `difficulty: "long-horizon"`과 `offlineCheck`·`completionCriteria`를 함께 지정한다.

사용량·quota 제한으로 검토자가 계속 작업할 수 없으면 공통 지침의 에이전트 교체 예외를 적용한다. 가용 모델을 확인하고 기존 실행을 취소한 뒤 새 검토자에게 동일한 원본 자료와 `read-only` 계약을 전달한다. 블라인드 검토에는 다른 검토자의 결론을 전달하지 않는다. 모델·제공자 지정과 제공자 다양성 요구는 이 경우에 한해 완화할 수 있으나 작성자와 검토자는 별도 에이전트로 분리하고, 최종 결과에 실제 참여 제공자와 줄어든 검증 범위를 명시한다. 사용자가 직접 지정한 모델은 바꾸기 전에 묻는다. Mode B의 현재 `.ts` 구현은 quota 기반 자동 교체를 구현하지 않는다.

Give every reviewer the **exact same packet**:
1. Original goal and constraints (plus relevant file paths, diff, or attached image/doc).
2. Explicit `read-only` instruction—no file edits.
3. Request structured output: `verdict`, `critical_risks`, `missing_gaps`, `alternatives`, and `evidence`.

## Synthesis Format (User-Facing)

Do not dump raw essays from each model. Present:
1. **Consensus**: Points all reviewers agree on (with evidence).
2. **Key Disagreements**: Where models diverge, why, and what evidence resolves each point.
3. **Actionable Recommendation**: Concrete next step and open decisions for the user.
