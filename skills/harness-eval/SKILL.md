---
name: harness-eval
description: >-
  Turn recurring local agent failures and telemetry into anonymized train/holdout evals, iterate harness rules/skills/hooks on an isolated branch, and prune unnecessary scaffolding when stronger models arrive.
  Use when improving agent-harness itself from real history or auditing whether existing rules still earn their keep.
  Do not use during ordinary product coding tasks or to silently self-modify live global configs.
---

# Harness Empirical Eval & Self-Pruning (`harness-eval`)

Evolve `harness-not-for-you` with measured evidence rather than rule accumulation, and retire scaffolding rules that no longer improve outcomes on newer models.

## Boundaries

- **Never silently modify live global configs**: All tuning experiments MUST run on an isolated Git branch inside `repo_dir` (`~/.agent-harness/state.json`), and live adoption MUST go through `scripts/propose.py` PR review and explicit user approval.
- **Zero raw transcripts in Git**: Raw session logs remain local to each machine. Only redacted, synthetic minimal cases that pass `scripts/verify.py` hygiene scans may enter `tests/evals/`.

## 4-Step Loop

### 1. Mine Redacted Local Telemetry
Run the read-only local miner (never commits into Git; writes to `~/.agent-harness/reports/`):
```bash
python3 scripts/history_mine.py --write
```
Combine with `scripts/workflow_metrics.py` outputs to identify:
- Recurring tool/MCP failures (e.g., `t3_workspace_missing`, `ctx_search`, PowerShell parser/BOM errors)
- Quota exhaustion failover failures (`RESOURCE_EXHAUSTED`, `429`)
- Hook false positives or bypasses
- Recurring user friction (blocker inflation, missing causal/visual reports, premature stopping)

### 2. Convert to Train / Holdout Eval Cases (Reproduction Gate)
- Add minimal, anonymized deterministic cases to `tests/evals/harness_evals.json` (and executable assertions in `tests/test_harness_evals.py`), tagged with `"split": "train"` or `"split": "holdout"`.
- **Reproduction Gate**: Confirm each new failure case actually **fails** against the unpatched baseline before editing harness code or rules.
- Keep existing passing regression cases in the suite to detect Goodhart overfitting.

### 3. Isolated-Branch Iteration & Verification
- Create a feature branch in `repo_dir` and iterate on `instructions/`, `skills/`, `hooks/`, or `scripts/`.
- Evaluate every candidate against **both** `train` and `holdout` splits, plus full repo verification:
  - `python3 scripts/verify.py`
  - `python3 -m unittest discover -s tests -v`
  - `node --test tests/*.test.mjs`
- Keep `instructions/base.md` compact; prefer putting specialized procedures into on-demand skills rather than expanding global instructions.

### 4. Self-Pruning (Ablation) on Model Upgrades
When a new frontier model generation arrives or during quarterly harness hygiene:
1. Pick candidate scaffolding rules (verbose prompt constraints, extra review/hook steps, legacy model overrides).
2. Remove one candidate rule at a time on an isolated branch and re-run the full eval suite (`train` + `holdout`) and recent failure replay.
3. If pass rate and safety boundaries stay equal while latency or token overhead drops, propose deleting the obsolete rule via `scripts/propose.py`.
