---
name: evidence-audit
description: >-
  Run evidence-backed, report-only codebase audits for LLM slop, slow tool calls, compute/runtime bottlenecks, CI speedups, and non-safety test hygiene using cross-provider Finder vs Defender verification.
  Use when asked to audit existing codebases for slop, performance/cost wins, slow CI, or redundant tests.
  Do not use for routine feature edits or greenfield design (use design-gap-check for new diffs).
---

# Evidence-Backed Codebase Audit (`evidence-audit`)

Proactively surface high-leverage codebase, test, and CI improvements without false-positive deletions, benchmark noise, or Goodhart gaming. **Scope split**: `design-gap-check` audits *new diffs*; `evidence-audit` audits *existing accumulated debt*.

## Ground Rules (Apply to Every Audit Mode)

1. **Report-only by default**: Never delete code, tests, PRs, MRs, or data until the user explicitly approves.
2. **Isolated repeated measurement ("No number, no theory")**: Measure baseline before proposing optimizations. Do not benchmark while parallel builds compete for CPU, RAM, or disk. Record environment conditions, repetition count, variance, and causal explanation (why it got faster).
3. **Cross-provider Finder vs Defender**: Every candidate raised by a Finder agent MUST be challenged by a **different-provider** Defender agent whose job is to prove the code is needed or the optimization is flawed. Defender MUST check beyond imports: config files, entry points, build scripts (`CMakeLists.txt`, `package.json`, `pyproject.toml`), dynamic loading, and ROS 2 `launch` / `pluginlib` / parameter YAML registrations.
4. **Independent risk grading & `newlyStoppedCases`**: Risk level (`high` / `medium` / `low`) is assigned by an independent reviewer, never self-rated by the PR author. Every optimization candidate MUST state `newlyStoppedCases` (including cache key tenant/auth scope, edge inputs, and safety boundaries).
5. **Bounded execution & stop rule**: Cap concurrent open optimization PRs/MRs (default max 5) and worker fan-out to host capacity. Stop automatically after **2 consecutive rounds** with no shippable wins or on budget cap. "No worthwhile improvement found" is a valid terminal outcome.
6. **Human approval packet for bulk actions**: Before deleting or closing anything in bulk, show totals, representative examples including the **least-certain** items, and sample comments; recheck for new activity right before execution.
7. **No auto-merge on harness repos**: Never auto-merge changes to `harness-not-for-you` (auto-sync propagates to all machines). On product repos, open small worktree-isolated PRs/MRs; auto-merge only if explicitly authorized by the user AND guarded by CI green + cross-provider review + zero touched protected paths (`billing`, `auth`, `migrations`, `safety-barrier`).

## Audit Modes

### Mode 1: Slop Audit (Report Only)
- Build or apply a slop catalog: tautological tests that cannot fail, no-op wrappers, comments repeating code verbatim, identical logic duplicated 3+ times, unused legacy branches, unreachable guards.
- Read every source and test file in the agreed scope in full (no sampling; record explicitly if scope is narrowed).
- Run cross-provider Defender on every finding, deduplicate line counts so each line is counted once, and report slop category, file paths, removable line count, risk group, and any real bugs discovered.

### Mode 2: Compute, Runtime & Slow Tool-Call Audit
- Inspect local redacted telemetry (`scripts/history_mine.py`) and profiling traces to locate CPU/RAM contention, slow tool calls, repeated DB trips, missing caches, huge payloads, and idle jobs.
- Validate surviving fixes under adverse conditions appropriate to the domain (web: large accounts, slow network, dropped connection; robotics/systems: high-rate sensor streams, dropped packets, constrained target hardware).
- After merging multiple parallel worktree PRs, re-measure combined post-merge performance to verify gains actually stack.

### Mode 3: Non-Safety Test Hygiene (Protected)
- Measure baseline total test time and CI wall time; re-run only targeted suspect tests to confirm flakes (avoid blindly running full heavy integration suites 10x).
- **Hard protection rule**: NEVER mark safety-barrier, robotics (`E-stop`, `MRM`, `fail-safe`, coordinate/unit contract), security guard, or compliance tests as delete candidates merely because they did not fail in the last 30 days.
- Both `trim` (narrowing assertions) and `delete` require explicit user approval with a clear statement of what regression coverage is preserved vs lost. Do not request mutation testing unless the user explicitly asks.

### Mode 4: CI Speedup (`glab` / `gh`)
- Prioritize critical-path analysis, job splitting/parallelization, dependency/Docker/`ccache`/`colcon` caching, and path-filtered triggers. Evaluate external GitHub runners only on public/GitHub-hosted repos where allowed.
- Report each `CI Win` with immediate wall-time delta (`before -> after`), 30-day cumulative pipeline time saved, and independent merge risk.
