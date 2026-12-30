---
name: design-gap-check
description: >-
  Audit ambiguous requirements, design gaps, and newly introduced restrictions/thresholds/guards before implementation or commit.
  Use when designing a feature, reviewing a spec or refactor plan, or adding new validation, clamps, thresholds, or exceptions.
  Do not use for trivial formatting, typo fixes, or fully specified one-line edits.
---

# Design Gap & Constraint Check

Expose consequential unstated intent before implementation, and block unsupported restrictions that can silently break normal behavior (especially in physical/robotics control or production runtime paths).

## 1. Classify Consequential Decisions (4-Way Record)

For every decision that materially affects architecture, runtime behavior, output format, or target path, classify it explicitly:
- `explicit`: Directly stated by the user.
- `evidence-supported`: Established by existing code, config, logs, or external contract.
- `inferred`: Plausible convention, not confirmed.
- `unknown`: Missing information with competing interpretations.

Never silently promote `inferred` or `unknown` items into hard requirements or test expectations.

## 2. Check What Newly Stops Working (Constraint Diff Audit)

Whenever a plan or diff adds or tightens an input check, threshold, `clamp`, `throw`/exception, timeout, state guard, or stricter default:
1. Trace `Producer -> Transform -> Override -> Consumer` with real config/units (`rad` vs `deg`, `m` vs `cm`, `padding` vs `margin`).
2. Identify a representative **previously supported input** and the **first condition** that now rejects or alters it.
3. Produce a **Constraint Basis Table**:

| Added Restriction / Value | Affected Path & Previously Supported Input | Basis (`user` / `external contract` / `reproduced failure`) | Action |
| :--- | :--- | :--- | :--- |

- If a restriction has **no verified basis** (only generic "safety" or future-proofing), **remove it** rather than asking or keeping it.

## 3. 3-Tier Resolution Before Editing Code

- **Tier 1 (Blocking)**: Material choices or defects reachable under actual config/call order that change runtime behavior, safety boundaries, output unit, target location (e.g., local vs worktree, MR comment vs code comment), or scope -> ask **at most 3–5 focused questions** with alternatives, tradeoff, and recommended default. Never treat silence as consent. Do **not** block implementation on theoretical ordering nitpicks, test-script sensitivity, or style preferences (record those as non-blocking notes, and do not request mutation testing unless asked).
- **Tier 2 (Assumed)**: Routine convention-backed inferences -> list transparently under `Assumptions`.
- **Tier 3 (Out-of-Scope)**: Adjacent tech debt -> record under `Follow-ups` without expanding scope.
