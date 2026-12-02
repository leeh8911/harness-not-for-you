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

- **Mode A — In-Thread (Default)**: Call `orchestrator_capabilities` once, then launch 2–3 read-only delegates in parallel via `delegate_task` (`role: "review"` — valid enum values are `implementation`, `research`, `review`, `design`, `test`, `general`) using different providers (e.g., Claude Opus + Codex Astra + Gemini Neon). Do not share one reviewer's conclusions with another during the blind pass.
- **Mode B — Durable T3 Workflow**: When the user asks to run in the background or via T3 Workflows:
  - Windows: `& "$env:USERPROFILE\.t3\bin\t3.cmd" workflow start cross-review --key "<unique-key>" --input '<json>'`
  - WSL/Linux: `$(ls -1 ~/.t3/wsl-runtime/*/t3 | head -n 1) workflow start cross-review --key "<unique-key>" --input '<json>'`

## Blind Prompt Rules

Give every reviewer the **exact same packet**:
1. Original goal and constraints (plus relevant file paths, diff, or attached image/doc).
2. Explicit `read-only` instruction—no file edits.
3. Request structured output: `verdict`, `critical_risks`, `missing_gaps`, `alternatives`, and `evidence`.

## Synthesis Format (User-Facing)

Do not dump raw essays from each model. Present:
1. **Consensus**: Points all reviewers agree on (with evidence).
2. **Key Disagreements**: Where models diverge, why, and what evidence resolves each point.
3. **Actionable Recommendation**: Concrete next step and open decisions for the user.
