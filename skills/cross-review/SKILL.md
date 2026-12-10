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
- **Mode B — Durable T3 Workflow**: When the user asks to run in the background or via T3 Workflows:
  - Windows: `& "$env:USERPROFILE\.t3\bin\t3.cmd" workflow start cross-review --key "<unique-key>" --input '<json>'`
  - WSL/Linux: `$(ls -1 ~/.t3/wsl-runtime/*/t3 | head -n 1) workflow start cross-review --key "<unique-key>" --input '<json>'`

## Blind Prompt Rules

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
