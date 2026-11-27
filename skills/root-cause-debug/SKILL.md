---
name: root-cause-debug
description: >-
  Investigate runtime failures, crashes, missing topics/signals, build/CI errors, and hardware/environment bugs from symptom to verified root cause and real execution-path fix.
  Use when diagnosing why something fails, hangs, crashes, or fails to appear in actual runtime output.
  Do not use for greenfield feature design or pure documentation edits.
---

# Root-Cause Debugging Protocol

Do not treat a restart, symptom suppression, or passing synthetic unit test as completion. Prove **why** the failure occurs and verify that the **requested live usage path** actually works.

## 1. Anchor the Real Symptom & Boundary

Record four facts before changing code:
1. **Exact symptom**: Observed error, exit code, missing output, or timing/rate anomaly.
2. **Environment distinction**: Separate `modified source` vs `installed/built artifact` vs `live running process/target`.
3. **Scope boundary**: What changed recently or what differs between working and failing setups.
4. **Evidence source**: Exact log lines, tracebacks, topic/process states, or config files (quote paths/lines; do not guess).

## 2. Hypothesis -> Verification Loop

For each plausible root cause, state explicitly:
- **Hypothesis**: Concrete code path, state transition, or environment mismatch causing the symptom.
- **Falsifiable Check**: One targeted command, log inspection, or minimal diagnostic (`info` stage entry/state transition without metadata spam).
- **Verdict**: `Confirmed` / `Rejected` with observed output.

If a fix attempt fails, **revert or inspect why the hypothesis was wrong**—never stack extra guards or magic thresholds on top of an unproven cause.

## 3. Root-Cause Fix & Live-Path Verification

1. Fix the causal mechanism directly (avoid band-aids like blind retries or restarts unless explicitly required by the spec).
2. Verify on the **actual requested path** (e.g., running node + topic Hz + visualization, actual CLI invocation, or failing CI job reproduction).
3. If blocked by hardware/access/environment limits, do not stop silently—report the confirmed cause, current blocker, and exact next verification step.
