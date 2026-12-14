---
name: root-cause-debug
description: >-
  Investigate runtime failures, crashes, missing topics/signals, build/CI errors, and hardware/environment bugs from symptom to verified root cause and real execution-path fix.
  Use when diagnosing why something fails, hangs, crashes, or fails to appear in actual runtime output.
  Do not use for greenfield feature design or pure documentation edits.
---

# Root-Cause Debugging Protocol

Do not treat a restart, symptom suppression, or passing synthetic unit test as completion. Prove **why** the failure occurs and verify that the **requested live usage path** actually works.

## 담당 모델과 검증

이미 위임받은 에이전트는 맡은 역할을 직접 수행한다. T3에서 역할을 나눌 때 여러 가설이 얽힌 원인 분석과 복잡한 수정에는 GPT-6.3 Astra(`gpt-6.3-astra`)를 우선한다. 추론 강도는 위임 시 `target.options.reasoningEffort`, 사용자가 요청한 `root-cause-fix` 워크플로우에서는 `astraEffort`로 지정한다.

- 기본 난도는 `complex`(`xhigh`)다. 단일 난제(`difficulty: "hard"`)나 실패 비용이 큰 작업(`riskLevel: "high-risk"`)에는 `max`, 재현이 매우 어렵고 독립 가설을 나눠 조사할 수 있으면 `difficulty: "exceptional"`(`ultra`), 검증 기준이 명확하고 장시간 실험을 반복해야 하면 `difficulty: "long-horizon"`(`persistent`)을 선택한다. 명시한 강도가 최우선이다.
- 복잡하거나 고위험인 장애는 Astra가 진단과 수정을 별도 스레드에서 수행하고 Opus가 독립 검증한다. 일반 위험의 단순 장애(`difficulty: "standard"`)는 Neon이 진단하고 Sonnet이 수정하며 Astra(`high`)가 검증한다. 진단에서 승인이 필요하다고 판단하면 자동 승인 옵션과 관계없이 수정 전에 멈춰 확인한다.
- 검증 명령의 성공 여부와 원인 해소 여부는 별도로 기록한다. 평가용 요약에 원본 로그나 출력 발췌를 복사하지 않는다.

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
