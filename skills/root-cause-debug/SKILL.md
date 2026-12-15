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

- 기본 난도는 `standard`다. 일반 진단과 대량 로그 분석은 Neon이, 일반 수정은 Sonnet이 맡는다. Astra가 `medium`으로 독립 검증한다. 작은 후속·재시도에는 이전 고강도 설정을 물려주지 않는다.
- 복잡하거나 고위험인 장애는 Astra가 `high`로 분석·수정하고 Opus가 검증한다. `logPaths`가 있으면 Neon이 먼저 로그를 읽는다. TF·시각·좌표 계약이 얽히면 `xhigh`를 검토한다. 진단에서 높은 강도를 썼다면 수정은 보통 `high`로 돌아간다. 진단에서 승인이 필요하다고 판단하면 자동 승인 옵션과 관계없이 수정 전에 멈춰 확인한다.

`xhigh` 이상은 해당 단계에 필요한 이유를 한 줄로 알린다. `max`·`ultra`·`persistent`는 사용자가 명시적으로 요청하거나 승인한 경우에만 쓴다. `persistent`는 완료 조건이 분명하고 오프라인에서 스스로 반복 검증할 수 있는 장기 과제에 한한다. 워크플로우에는 각각 `astraReason`, `astraApproved`, 장기 과제라면 `difficulty: "long-horizon"`과 `offlineCheck`·`completionCriteria`를 함께 지정한다.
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
