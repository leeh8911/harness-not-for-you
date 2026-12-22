# 성능 검증 반복 워크플로우 v1

## 1. 목적과 역할

`perf-verify-loop`는 재현한 성능 문제를 해결하고, 같은 조건에서 회귀와 전후 증거를 확인한 커밋만 `verified`로 반환한다. 판정의 근거는 동결한 정책과 측정값이다. 구현자가 작성한 설명은 다음 실험을 이해하는 데 쓴다.

이 버전은 `mode: "issue"`만 지원한다. 문제가 재현되지 않으면 `not-reproduced`로 종료한다. 통과한 후보를 계속 개선하는 모드는 후속 버전의 과제다. 이번 버전에서도 후보별 변화량과 원시 결과를 보관하므로 같은 실험 안에서 개선 추이를 복원할 수 있다.

| 담당 | 책임 |
|---|---|
| 메인 세션 | 실행 전 대화에서 프로젝트 카탈로그를 선택하고(`catalog-select`) 항목과 허용 편차를 조정한다(`profile-tailor`). 사용자가 승인한 정책을 `policyPath`로 전달한다. |
| 프로젝트 | 평가기, 데이터, 외부 참조, 빌드 식별 방식, 수식과 임계값, 증거 생성 명령을 관리한다. |
| 워크플로우 | 정책 검사와 동결, 명령 실행, 결과 검증, 순위 계산, 후보 복구, 최종 판정과 기록을 담당한다. |
| 진단자와 구현자 | 허용된 범위에서 가설을 세우고 로컬 커밋을 만든다. |
| 블라인드 검증자 | 별도 에이전트에서 원래 요구사항과 실제 변경분, 측정값, 증거를 검토한다. |

프로젝트 카탈로그, 이번 실험의 확정 정책, 실험 후 카탈로그 변경 제안을 분리한다. 워크플로우는 원본 카탈로그를 수정하지 않는다. 프로젝트 전용 시나리오나 단위도 코드에 내장하지 않는다.

## 2. 입력과 결과 계약

실행 가능한 스키마는 [단일 파일 워크플로우](../workflows/perf-verify-loop.ts)에 있다. 아래 예시는 필드 연결을 설명하기 위한 가상의 검색 실험이다. 수치와 명령은 프로젝트가 확정해야 한다.

### 2.1 실행 입력

`Payload`는 다음 필드를 받는다.

| 필드 | 의미 |
|---|---|
| `mode`, `project`, `experimentId` | 모드는 `issue`다. T3 프로젝트와 실험의 고유 디렉터리 이름을 지정한다. |
| `worktreePath`, `baseRef` | 에이전트와 명령이 함께 사용할 전용 worktree의 절대 경로와 시작 Git 참조다. `git worktree add`로 연결한 작업 트리에서만 실행한다. `--git-dir`과 `--git-common-dir`을 절대 경로로 비교해 기본 체크아웃을 제외한다. 시작할 때 HEAD가 해당 커밋이고 작업 트리가 깨끗해야 한다. |
| `requirement`, `targetCaseIds` | 사용자가 확정한 원본 요구사항과 실패를 재현할 케이스 ID 목록이다. |
| `policyPath`, `protectedPaths`, `editablePaths` | 정책 파일은 자동으로 보호한다. 보호 목록에는 평가기와 입력, 의존 파일을 Git이 추적하는 개별 파일로 열거한다. 수정 범위에는 제품 파일이나 디렉터리를 지정한다. 세 경로는 worktree 기준 상대 경로이며 `/`를 사용한다. |
| `runRoot`, `executionTarget` | 실험 기록은 작업 트리 밖의 절대 경로에 저장한다. 실행 환경은 아래 두 형식 중 하나다. |
| `buildCommand`, `evalCommand?`, `evidenceCommand?` | 각 명령은 `{ executable, args }`다. 평가 명령이 없으면 자산 작성과 검토를 거친다. 증거 명령이 없으면 채택하지 않는다. |
| `maxRounds`, `maxStale`, `maxInfraRetries` | 앞의 두 값은 양의 정수다. 마지막 값은 측정·증거 생성·검토 단계마다 첫 실행 이후 허용하는 재시도 횟수이며 0도 가능하다. |
| `difficulty?`, `riskLevel?`, `pins?` | 모델 선택과 역할 고정에 쓴다. `pins`의 각 항목은 `{ role, model }`이며 역할을 중복 지정할 수 없다. |
| `astraEffort?`, `astraReason?`, `astraApproved?`, `offlineCheck?`, `completionCriteria?` | 기존 Astra 노력도 정책을 따른다. `xhigh` 이상은 이유가 필요하고 `max` 이상은 사용자 승인이 필요하다. `persistent`에는 장기 과제 지정과 오프라인 검증 방법, 완료 조건이 추가로 필요하다. |

`ExecutionTarget`은 `{ type: "local" }` 또는 `{ type: "wsl", distro, wslWorktreePath, wslRunRoot }`다. WSL 경로는 호스트의 `worktreePath`와 `runRoot`에 각각 대응해야 한다. 호스트와 배포판이 같은 파일을 보고 있는지 실행 전에 확인한다. 원격 장비나 배포 명령은 이 계약에 포함하지 않는다.

### 2.2 정책과 정량 규칙

`Policy`의 `conditionId`는 입력, 환경, 외부 도구 버전을 식별한다. `planId`는 케이스와 반복 계획을 식별한다. `cases`와 `holdout`에는 `{ caseId, capability, protected? }`를 넣는다. 두 목록에서 ID는 유일해야 한다. `holdoutRequired`가 참이면 비어 있는 홀드아웃을 거부한다. `seeds`의 각 시드를 `repetitions`번 실행하고, 기준선 재현율이 `minReproductionRate` 이상이어야 한다. 정책이 정한 반복을 모두 유효하게 측정해야 한다.

`predicates`에는 활성 규칙만 둔다. `disabledPredicates`에는 비활성 항목과 사유를 `{ metricKey, reason }`으로, `catalogPromoteCandidates`에는 추가·조정·제거 제안과 근거를 `{ action: "add" | "adjust" | "remove", metricKey, reason }`으로 기록한다. 같은 키를 활성·비활성 목록에 중복 등록할 수 없다. `evidence`에는 타깃마다 적어도 한 개의 증거 규칙이 있어야 한다.

| `MetricPredicate` 필드 | 실행 의미 |
|---|---|
| `metricKey`, `formula`, `unit` | 평가기가 반환하는 고유 키와 단위를 대조한다. 수식은 사람이 검토하는 설명이다. 수식 문자열을 코드로 실행하지 않는다. |
| `tier`, `capability` | 직접 대상은 `primary`, 영향을 주고받는 기능은 `coupled`, 시스템 수준 감시는 `system-canary`로 구분한다. |
| `scope` | `target`은 해당 기능의 타깃 케이스, `capability`는 해당 기능의 모든 케이스, `suite`는 스위트 전체에 적용한다. |
| `aggregationAxis`, `aggregation` | `within-run`과 `across-cases`는 평가기가 실행 내부와 케이스 전체를 각각 집계한다. `across-cases`는 `suiteMetrics`에 바인딩한다. `across-reps`는 워크플로우가 같은 지표의 모든 시드와 반복을 모아 집계한다. |
| `direction`, `compareTarget` | `higher-is-better` 또는 `lower-is-better`로 순위를 정한다. 비교값은 절댓값 기준인 `absolute`, 기준선 대비 차이인 `delta-baseline`, 채택본 대비 차이인 `delta-accepted` 중 하나다. |
| `op`, `threshold`, `tolerance` | `<`, `<=`, `>`, `>=`, `==` 중 하나와 유한한 임계값, 음수가 아닌 허용 편차를 지정한다. |
| `severity`, `counterMetricKey?` | 심각도에 따라 4장의 조치를 적용한다. 자기 일관성으로 판단하는 각 타깃에는 편법을 감시할 반대 방향 지표를 연결한다. |

집계 방식은 `min`, `max`, `mean`, `p50`, `p95`, `p99`, `sum`, `count`, `rate`다. 반복 집계에서 분위수는 오름차순의 `ceil(n × p)`번째 값이다. `count`는 표본 수, `rate`는 0 또는 1인 표본의 평균이다. 값의 단위는 정책과 일치해야 한다. 서로 다른 단위를 더해 총점을 만들지 않는다.

`groundTruthMode`는 정책과 모든 `EvalRun`에 명시한다. `exact-gt`는 외부 정답, `pseudo-gt`는 독립적으로 만든 사후 참조, `self-consistency`는 외부 정답 없이 관측한 일관성을 뜻한다. 사후 참조 생성기와 데이터도 보호 목록에 넣는다. 근거 등급이 다르면 측정을 `invalid`로 기록하고 비교하지 않는다.

`self-consistency`만으로도 검증을 통과할 수 있다. 예를 들어 잔차를 줄이면서 까다로운 표본을 버리는 편법은 반대로 높아야 좋은 유지율로 감시한다. 보완 지표는 적용 범위가 타깃을 포괄하고 채택을 막을 수 있어야 한다. 최종 보고서는 타깃 키별로 **절대 정확도 미검증(self-consistency)** 경고를 남긴다.

### 2.3 정책 예시

```json
{
  "conditionId": "dataset-v1", "planId": "search-v1", "groundTruthMode": "self-consistency",
  "cases": [{ "caseId": "A", "capability": "search" }],
  "holdout": [], "holdoutRequired": false, "seeds": ["s1"], "repetitions": 3,
  "minReproductionRate": 0.66,
  "predicates": [
    {
      "metricKey": "error", "formula": "mean(abs(residual))", "unit": "px",
      "tier": "primary", "capability": "search", "scope": "target",
      "aggregationAxis": "within-run", "aggregation": "mean", "direction": "lower-is-better",
      "compareTarget": "absolute", "op": "<=", "threshold": 2, "tolerance": 0,
      "severity": "target", "counterMetricKey": "coverage"
    },
    {
      "metricKey": "coverage", "formula": "100 * matched / total", "unit": "%",
      "tier": "coupled", "capability": "search", "scope": "suite",
      "aggregationAxis": "across-cases", "aggregation": "rate", "direction": "higher-is-better",
      "compareTarget": "absolute", "op": ">=", "threshold": 90, "tolerance": 0,
      "severity": "regression-critical"
    }
  ],
  "evidence": [{ "caseId": "A", "milestone": "query", "kind": "trace", "metricKeys": ["error"] }],
  "disabledPredicates": [], "catalogPromoteCandidates": []
}
```

### 2.4 측정과 전후 증거

`EvalRun`은 `runId`, `conditionId`, `buildId`, `planId`, `suite`, `seed`, `repetition`, `groundTruthMode`, `cases[]`, `suiteMetrics[]`를 포함한다. `suite`는 `fast`, `full`, `holdout` 중 하나다. 피드백 방식이 의미 있는 도메인은 정책과 실행에 선택 필드 `loop`를 `closed` 또는 `open`으로 지정한다. 다른 도메인은 생략한다.

각 케이스에는 `caseId`, `capability`, `status`, `metrics[]`, `hardViolations[]`, `events[]`, `artifacts[]`가 필요하다. 지표는 `{ key, unit, value }`이며 완주율이나 미탐률 같은 스위트 지표도 같은 형식을 쓴다. 이벤트는 `{ key, offsetMs }`다. 산출물은 호스트가 읽을 수 있는 파일 경로와 SHA-256 해시를 `{ path, digest }`로 제공한다.

`status`는 실행 내 절대 기준으로 판정하는 케이스 규칙과 하드 위반을 반영해 `pass` 또는 `fail`로 기록한다. 경고 전용 규칙은 제외한다. 상대 비교, 반복 집계, 스위트 판정은 워크플로우가 따로 수행한다. `invalid`, 요청과 다른 케이스·빌드·단위·시드, 중복 ID, 불일치하는 상태, 누락된 지표나 산출물은 유효 측정으로 세지 않는다.

`EvidenceItem`은 `caseId`, `milestone`, `kind`, `metricKeys`, 선택적인 `loop`에 `beforeRunId`, `beforePath`, `afterRunId`, `afterPath`를 더한다. 같은 조건과 시드, 반복 번호, 근거 등급의 전체 평가끼리 연결한다. 두 경로가 각각 해당 케이스의 원시 산출물 목록에 있고 양쪽에 지표가 있어야 한다. 전후 두 케이스의 `events[].key`에 각각 `milestone`과 일치하는 이벤트가 있어야 한다. 한쪽이라도 단계에 도달하지 못했다면 다른 구간의 자료로 대신할 수 없다.

### 2.5 체크포인트와 반환값

`CheckpointState`는 `round`, `stale`, `infraRetries`와 네 상태를 기록한다. 각 지점에는 커밋, Git 트리, 빌드 ID, 측정 목록, 순위가 들어간다.

| 상태 | 갱신 조건 |
|---|---|
| `baseline` | 기준선 측정을 마치면 고정한다. |
| `best` | 전체 측정이 있고 치명적 위반이 없는 후보 중 사전식 순위가 가장 좋은 후보를 보관한다. 미달 타깃이 남아 있을 수 있다. |
| `accepted` | 모든 필수 검증을 통과한 후보만 기록한다. v1은 채택 직후 종료한다. |
| `current` | 현재 작업 중인 후보를 가리킨다. 빌드에 실패한 후보도 보완할 수 있다. |

`PerfResult`는 `experimentId`, `status`, `reason`, `accepted`, `best`, `round`, `infraRetries`, `groundTruthMode`, `warnings`, `evidence`, `fallbacks`, `historyPath`, `disabledPredicates`, `catalogPromoteCandidates`를 반환한다. 채택 커밋은 `accepted`에서만 읽는다. 미해결 종료에서는 `accepted`가 `null`이다. `best`가 있으면 그 후보에 연결된 전후 증거를 제공하며, 아직 생성하지 못했다면 종료 전에 생성을 시도한다.

## 3. 상태 전이와 복구

### 3.1 실행 순서

| 현재 단계 | 조건과 다음 동작 |
|---|---|
| `preflight` | 경로와 권한, 기준 커밋, 전용 worktree, 예산을 확인한다. 실패하면 `blocked`로 종료한다. |
| `verification-setup` | 기존 평가기가 있으면 `validatePolicy`로 간다. 없으면 검증 자산을 준비한다. |
| `asset-author` → `asset-review` → `asset-approval` | 보호 경로 안에서 검증 자산만 작성하고 독립 검토 후 커밋과 명령에 대해 사용자 승인을 받는다. 거절·만료·범위 위반이면 `verification-blocked`로 종료한다. 승인하면 `validatePolicy`로 간다. |
| `validatePolicy` → `freeze` | 두 경로 모두 같은 순수 함수로 정량성, 지표 적용 범위, 보완 지표, 반복 계획, 증거 규칙을 검사한다. 실패하면 동결하지 않는다. 통과하면 정책과 명령, 보호 파일의 해시와 사본을 확정한다. |
| 기준선 빌드와 `full` | 빌드 식별과 유효한 반복 측정에 실패하면 `verification-blocked`로 종료한다. 타깃이 통과하거나 재현율이 부족하면 `not-reproduced`로 종료한다. |
| `core` → 기준선 `fast`와 `holdout` | 대표 케이스를 고정한다. 빠른 평가와 홀드아웃도 각각 같은 구성의 기준선을 측정한다. |
| `diagnose` → `implement` | 원인 가설을 세운다. 허용 범위를 넘어서는 설계 변경이 필요하면 `needs-design`으로 종료한다. 구현자는 현재 후보에서 시작해 로컬 커밋을 만든다. |
| 후보 검사 | 보호 파일이나 범위 밖 경로 변경, 미커밋 변경, 중복 트리는 해당 후보를 버리고 `rollback`한다. 동결 기록이나 그 사본이 훼손됐다면 `verification-blocked`로 종료한다. |
| 후보 빌드 → `fast` | 제품 빌드가 실패하면 `refine`한다. 신규 하드 위반이면 `rollback`한다. 다른 미달은 순위를 계산할 수 있도록 전체 평가까지 진행하되 채택을 막는다. |
| `full` | 4장의 심각도 규칙으로 `rollback` 또는 `refine`을 결정한다. 두 평가를 모두 통과하면 전후 증거를 만든다. |
| 증거 생성 | 실패하면 새 시도 디렉터리에서 재시도한다. 필수 증거를 끝내 확보하지 못하면 `evidence-incomplete`로 종료한다. |
| `holdout` | 새 하드 위반이면 `rollback`한다. 그 밖의 차단 결함이면 `refine`한다. 통과하면 블라인드 검토로 간다. 미제공 시 일반화 미검증 경고를 남긴다. |
| `blind` | `blocker`는 `rollback`, `major` 또는 거절은 `refine`으로 보낸다. `inconclusive`이거나 근거가 부족하면 증거를 다시 생성하고 새 검증자를 호출한다. 재시도 예산이 없거나 근거 보완에 실패하면 `verification-blocked`로 종료한다. |
| `adopt` | 모든 게이트와 최종 파일 검사를 통과하면 채택 커밋과 실험 이력을 기록하고 `verified`로 종료한다. |
| `refine` | 현재 후보를 유지한다. 라운드 기록과 예산 검사를 마치고 다음 진단으로 간다. |
| `rollback` | `accepted ?? best ?? baseline`에서 새 로컬 브랜치를 만든다. 복구를 확인하고 라운드 기록과 예산 검사를 마친 뒤 다음 진단으로 간다. |

### 3.2 반복 계획과 대표 케이스

재현율은 타깃 실패가 한 번이라도 있는 유효 실행 수를 유효 실행 수로 나눈 값이다. 반복 전체를 집계한 타깃도 미달해야 실험을 시작한다. 입력이나 측정의 무효는 제품 실패와 구분해 재시도한다. 기준선 편차를 허용 오차에 임의로 더하지 않는다.

`selectCoreCases`는 타깃과 명시적 보호 케이스에 기능별 최악 사례와 통과 여유가 가장 작은 사례를 더한다. 기능별 규칙이 여러 개라면 각 지표별로 고른 뒤 합집합을 쓴다. 여러 반복 중 가장 작은 여유를 기준으로 정렬하며 동점은 케이스 ID로 푼다. 한 번이라도 실패한 사례를 경계 통과 사례로 고르지 않는다. 통과 사례가 없는 기능은 `missingPassing`에 남긴다.

핵심 집합은 실행 중 축소하지 않는다. 전체 평가는 매번 고정한 전체 케이스를 측정하므로 빠른 평가에서 보이지 않았던 실패도 이력에 남는다. 홀드아웃은 별도로 실행하며 구현자에게 다음 라운드의 실패 유형만 전달한다. 같은 홀드아웃을 반복 사용했다면 일반화 근거가 약해질 수 있다.

### 3.3 복구와 예산

작업 트리의 보호 파일이 바뀌어도 검증 기준이 온전하면 복구할 수 있다. 동결 기록과 사본의 해시를 먼저 확인한다. 전용 worktree에 남아 있는 미커밋 변경과 추적하지 않는 파일은 Git stash에 보존하고 복구 지점에서 새 브랜치를 만든다. Git 체크아웃 필터가 줄바꿈을 바꾼 경우 동결 사본으로 바이트를 복원한 후 Git 상태와 해시를 다시 확인한다. 원격에 푸시하거나 기존 이력을 재작성하지 않는다.

`maxRounds`에 도달하면 `budget-exhausted`, 그 전에 연속 무진전 횟수가 `maxStale`에 도달하면 `stalled`다. 중복 트리와 개선되지 않은 후보는 무진전으로 센다. 더 좋은 적격 후보가 이전 최선 또는 최초 기준선보다 개선되면 무진전 횟수를 초기화한다. 인프라 재시도는 `infraRetries`에 따로 기록한다. 롤백도 한 라운드를 소비한다.

## 4. 판정 함수

### 4.1 측정값과 위반 비교

동일 스위트, 입력 조건, 계획, 근거 등급, 시드와 반복, 케이스 집합끼리 비교한다. `absolute`는 현재값을 그대로 쓰고, 두 상대 비교는 현재값에서 기준값을 뺀다. 채택본이 없는 동안 `delta-accepted`의 기준은 기준선이다.

상한 검사에서는 임계값에 허용 편차를 더하고 하한 검사에서는 뺀다. 엄격한 부등호는 경계에서 실패한다. 같음 검사는 차이의 절댓값이 편차 이내여야 통과한다.

`hardViolations`는 `hard-gate` 규칙의 발생 상세다. `ruleId`는 해당 기능의 활성 하드 규칙 `metricKey`와 일치해야 한다. `subject`는 위반 대상이고 `count`는 양의 정수다. 같은 케이스와 반복 안에서 규칙·대상 중복을 허용하지 않는다. 발생 상세가 있으면 그 횟수를 쓰고 수치 위반만 있으면 한 건으로 센다. 같은 위반을 두 번 합산하지 않는다.

대응하는 케이스와 규칙, 대상, 시드, 반복별로 `max(0, 현재 횟수 - 기준 횟수)`를 계산한다. 기준선과 채택본에 대해 각각 계산해 더 큰 증가분을 사용한다. 다른 케이스에서 사라진 위반으로 신규 위반을 상쇄할 수 없다.

### 4.2 심각도와 조치

| 심각도 | 판정 |
|---|---|
| `hard-gate` | 신규 발생·증가는 롤백한다. 남아 있는 기존 위반도 채택과 최선 후보 선정을 막는다. |
| `target` | 목표 미달이면 보완한다. 치명적 위반이 없다면 복구 후보가 될 수 있다. |
| `regression-critical` | 채택과 최선 후보 선정을 막고 보완한다. |
| `regression-minor` | `primary`와 `coupled`에서는 채택을 막고 보완한다. `system-canary`에서는 경고만 기록한다. |

평가기가 보고한 `pass`만으로 채택할 수 없다. 블라인드 검증자의 차단 결함도 같은 라운드의 결정에 반영한다. 경미한 검토 의견은 경고로 남긴다.

### 4.3 순위와 채택

`Rank`는 신규 하드 위반 수, 미달 타깃 수, 보호 규칙 위반 수, 방향을 통일한 타깃 KPI 순으로 비교한다. 낮을수록 우수하며 앞 항목이 같을 때만 다음 항목을 비교한다. KPI는 정책에 선언한 순서를 유지하고 높은 값이 좋은 지표는 부호를 바꾼다. 동점이면 기존 최선 후보를 유지한다.

순위 비교에는 전체 평가를 사용한다. 빠른 평가가 하드 위반으로 끝난 후보는 순위를 부여하지 않는다. 빠른 평가와 전체 평가에 하드 위반이나 `regression-critical`이 없으면 전체 측정 직후 순위를 비교해 `best`를 갱신한다. 이후 홀드아웃 측정이 무효가 되거나 검토 요청에 실패해도 해당 순위는 유지한다.

홀드아웃에서 하드 위반이나 `regression-critical`이 확인되거나 블라인드 검토에서 `blocker`가 확인되면 그 후보를 제외하고 이전 `best`를 복원한다. 검토자가 `major`를 보고하거나 `blocker` 없이 거절한 후보는 보완 대상으로 남긴다. 이때 `best` 자격은 유지하지만 `accepted`가 될 수는 없다.

## 5. 블라인드 검증의 입력 경계

매번 새 에이전트를 호출하며 구현자의 `thread`를 이어받지 않는다. `makeBlindReviewInput`은 원본 `requirement`, 기준선부터 현재 커밋까지의 Git diff, 빌드·평가·증거 명령, 기준선과 후보의 원시 `EvalRun` 및 `EvidenceItem`만 전달한다. 가설, 구현 요약, 자체 판정, 순위, 과거 검토자 의견은 입력에 넣지 않는다. Git 출력 버퍼는 64 MiB로 설정한다. 이를 초과하면 변경분을 잘라서 승인받지 않고 검증을 중단한다.

검토 결과는 `verdict`, `findings`, `missingEvidence`로 받는다. 결함마다 심각도, 위치, 관찰 내용, 근거 참조를 기록한다. 다음 진단에는 결함 정보만 제공한다. 구현자의 가설과 설명은 비공개 실험 이력에 남긴다.

새 스레드와 계획 모드로 전달 문맥을 분리한다. 같은 worktree에 접근할 수 있으므로 운영체제의 파일 접근 격리까지 보장할 수 없다. 이 한계는 보고서에 표시한다. 최종 채택 전 Git 상태와 보호 자산, 측정 산출물을 다시 검사한다.

## 6. 역할과 모델 교체

모델 이름과 옵션은 [모델 레지스트리](../workflows/models.json)를 따른다. 일반 진단은 Gemini Neon, 일반 구현과 검증 자산 작성은 Claude Sonnet, 복잡하거나 위험도가 높은 진단과 구현은 Codex Astra로 시작한다. 독립 검토는 Astra, Opus, Neon 중 작성에 관여하지 않은 제공자를 먼저 검토한다. 동일 제공자를 쓰게 되면 보고서에 표시하며, 이 경우에도 별도 에이전트를 사용한다.

`agent.try`가 `failed`를 반환하고 `reason`에서 사용량 소진 또는 호출 한도 초과를 명확히 식별한 경우에만 다음 모델로 이동한다. 같은 요청에서 이미 실패한 모델은 재호출하지 않는다. Claude의 시간대별 한도 도달 문구, Codex의 `usage_limit_reached`, Gemini의 `RESOURCE_EXHAUSTED`와 용량 소진 후 할당량 초기화 안내를 인식한다. 테스트 실패나 단언 오류가 인용한 한도 문구, 시간 초과, 모호한 오류에서는 교체하지 않는다. 역할이 `pins`로 고정되어 있으면 자동 교체 없이 종료한다. 작성 도중 교체된 에이전트에는 기존 변경을 확인하고 이어서 작업하라고 알린다.

`FallbackEvent`에 역할, 단계, 이전 모델, 대체 모델, 분류된 사유를 남긴다. 원본 오류 메시지는 교체 이력에 복사하지 않는다.

## 7. 실행 인터페이스와 실험 이력

### 7.1 T3 실행 경계

`workflow("perf-verify-loop", …)`의 버전은 1이고 동시 실행 수는 1이다. `sync.py`가 주입하는 `/* @models-start */ … /* @models-end */` 블록을 유지한다. 파일 최상위에서 모듈을 가져오지 않는다.

진단자와 구현자에게 모두 `{ type: "existing_worktree", worktreePath: payload.worktreePath }`를 전달한다. `T3.step`에는 고유한 단계 이름과 반환 스키마, 실행할 Effect를 넘긴다. 실행 함수 안에서 `node:child_process`와 `node:fs/promises`를 동적으로 불러온다.

명령과 인자를 실행 직전에 표시한다. `spawn`의 `cwd`는 같은 `worktreePath`이며 `shell: false`와 `windowsHide: true`를 사용한다. 표준 입력은 무시하고 표준 출력과 오류의 파일 디스크립터를 별도로 전달한다. WSL에서는 `wsl.exe -d <distro> --cd <wslWorktreePath> --exec <executable> …`로 실행한다. 인자를 셸 문자열로 조합하지 않는다. 명령과 인자는 기록되므로 비밀값을 포함하면 안 된다.

### 7.2 프로젝트 명령 어댑터

모든 프로젝트 명령은 확정한 인자 뒤에 `request.json`과 `result.json`의 절대 경로를 순서대로 받는다. WSL 프로세스에는 `wslRunRoot`를 기준으로 한 경로를 전달한다. 표준 출력은 사람이 읽는 로그로 사용하고 구조화 결과는 별도 파일로 쓴다.

| 단계 | 요청 JSON | 결과 JSON |
|---|---|---|
| 빌드 | `{ commit }` | `{ commit, buildId }`를 기록한다. 실제 실행할 바이너리와 설정이 식별되어야 한다. |
| 평가 | `{ runId, suite, caseIds, seed, repetition, buildId, policyPath }` | 요청과 일치하는 `EvalRun` 하나를 기록한다. 평가기는 정책 파일에서 나머지 조건을 읽는다. |
| 증거 | `{ before, after, rules }` | 전체 평가의 전후 실행과 증거 규칙에 맞는 `EvidenceItem[]`을 기록한다. |

측정이 정상적으로 끝났다면 제품의 성능 미달도 종료 코드 0과 유효한 `EvalRun`으로 표현한다. 명령 실패나 무효 측정은 제품 회귀와 구분한다. 빌드·평가·증거 명령의 종료 코드는 원본 그대로 보존한다. 시그널 종료나 프로세스 시작 실패의 경우 `exitCode`는 `null`이며 `signal`이나 오류 내용을 기록한다.

### 7.3 저장 위치와 재시작

```text
<runRoot>/<experimentId>/
  preflight.json
  frozen.json
  asset-0
  asset-1
  core.json
  events.jsonl
  ledger.jsonl
  round-0.json
  round-1.json
  round-1/
    build/attempt-0/
    fast-0-1/attempt-0/
    full-0-1/attempt-0/
    evidence/attempt-0/
    evidence/attempt-1/
    holdout-0-1/attempt-0/
  report.json
```

`round-0`은 기준선이다. 평가 디렉터리 이름의 두 숫자는 시드 목록의 인덱스와 반복 번호다. 각 시도 디렉터리에는 `request.json`, `stdout.log`, `stderr.log`, `meta.json`을 남긴다. 프로젝트 명령이 결과를 만들었으면 `result.json`도 보관한다. `meta.json`은 명령과 인자, 작업 디렉터리, 시작·종료 시각, 소요 시간(밀리초), 종료 코드, 시그널, 로그와 결과의 해시를 포함한다.

같은 T3 실행이 재생되면 완료된 단계는 저널에서 복원한다. 파일 생성이나 Git 브랜치 전환이 끝나고 저널에 기록되기 전에 중단됐다면 다음 기준을 적용한다.

- 시작 단계에서는 비어 있거나 시작 기록만 있는 실험 디렉터리를 사용한다. 기존 시작 기록이 있으면 입력 해시와 시작 커밋이 일치해야 한다.
- 동결 사본은 원본과 SHA-256 해시가 같은 경우에만 재사용한다. 동결 명세와 체크포인트, 보고서 파일은 기존 내용이 새로 쓰려는 내용과 일치해야 한다.
- 복구 브랜치는 해당 라운드의 복구 커밋을 정확히 가리킬 때만 재사용한다. 다른 커밋을 가리키면 변경하지 않고 중단한다.

명령 실행 함수까지 다시 진입했다면 기존 완료 기록과 명령·요청·파일 해시를 대조해 일치하는 결과만 재사용한다. 새 명령은 `running.lock`을 `wx`로 열어 단독 실행을 확보하고 잠금 안에서 완료 여부를 다시 확인한다. 로그도 배타적으로 생성한다. 완료 기록은 임시 파일에 쓴 뒤 이름을 원자적으로 바꾼다. 재시도는 새 시도 번호를 사용한다.

잠금이 남아 있거나 기존 파일의 출처가 불분명하면 중복 실행하지 않는다. 운영자는 해당 프로세스와 기록을 확인해야 한다. 별도 T3 실행에서 기존 실험 디렉터리를 인수하는 기능은 지원하지 않는다. 새 실험에는 새 ID를 쓴다.

### 7.4 개선 추이를 읽는 방법

`events.jsonl`에는 시각, `info` 수준, 라운드, 단계, 상태와 필요한 사유·식별자만 추가한다. 명령 진입과 종료, 무효 측정, 모델 교체, 복구, 판정, 종료를 시간순으로 확인할 수 있다. 모델이 바뀌었다면 `stage: "fallback"`인 행에서 역할과 이전·새 모델을 확인한다.

`ledger.jsonl`은 제품 수정 라운드마다 한 줄씩 추가한다. 두 파일 모두 기록 ID가 같으면 기존 행을 다시 쓰지 않는다. 라운드별 JSON은 그 시점의 복구 상태를 보존한다. 잠금이 남아 라운드 이력을 쓰지 못하면 같은 T3 단계 키로 다시 기록하지 않는다. `verification-blocked`와 실패 근거를 `PerfResult`에 담고 별도 단계에서 `report.json`을 저장한다. 보고서 파일 자체를 쓰지 못하면 반환값의 경고에 실패 사유를 남긴다.

| 이력 필드 | 해석 |
|---|---|
| `round`, `hypothesis`, `summary` | 몇 번째 시도에서 무엇을 예상하고 어떤 수정을 했는지 확인한다. |
| `parentCommit`, `candidateCommit` | 수정 시작점과 실제 검증한 후보를 연결한다. 후보를 만들지 못했다면 후보 커밋은 `null`이다. |
| `baselineCommit`, `bestCommit`, `nextBestCommit` | 최초 기준선, 이번 비교에 사용한 이전 최선 후보, 이번 판정 후 최선 후보를 구별한다. |
| `deltas[]` | 스위트·지표·케이스·시드·반복별로 단위, 현재값, 기준선 대비 차이, 이전 최선 대비 차이를 기록한다. 반복 전체 집계에서는 개별 시드와 반복 번호를 생략한다. 비교할 이전 최선이 없으면 차이는 `null`이다. |
| `action`, `reason` | `adopt`, `refine`, `rollback`, `stop` 중 라운드 판정과 이유를 확인한다. 예산 소진 등 실험 전체의 종료 상태는 마지막 이벤트와 보고서에 있다. |
| `logPath`, `artifacts` | 해당 라운드의 명령 로그와 원시 산출물을 연결한다. |

추이를 분석할 때는 같은 스위트와 지표, 케이스, 시드, 반복을 묶는다. 차이는 항상 현재값에서 기준값을 뺀 값이다. 예를 들어 낮을수록 좋은 잔차가 기준선 5 px, 이전 최선 3 px, 현재 2 px라면 `baseline`은 −3 px, `best`는 −1 px다. 지표가 개선돼도 롤백했다면 같은 라운드의 사유와 하드 위반을 확인한다. 측정에 도달하지 못해 변화량 목록이 비어 있는 라운드를 0으로 채우면 안 된다.

### 7.5 검증 범위와 한계

[Node 테스트](../tests/perf-verify-loop.test.mjs)는 기존 테스트와 같이 TypeScript 타입을 제거하고 T3의 에이전트와 단계 경계를 모의 실행한다. Effect v4 또는 설치된 T3 데스크톱이 있으면 실제 스키마 디코딩도 확인한다. 임시 Git 저장소에서는 로컬 프로세스와 파일을 사용해 로그, 재시도, 결과 재사용, 해시 검증, 보호 파일 복구, 최선 후보와 채택본의 분리를 확인한다.

```text
python scripts/verify.py
node --test tests/*.test.mjs
python -m unittest discover -s tests -v
```

WSL 경로 변환과 모델 교체는 모의 시험 범위다. 실제 배포판의 경로 대응, 제공자 접근 권한, 프로젝트 평가기가 반환하는 빌드 ID의 신뢰성은 대상 환경에서 확인해야 한다. 실행 전후의 해시 검사는 실행 중 일시적인 변조까지 차단하지 않는다. 홀드아웃 입력을 실제로 숨겨야 한다면 평가기가 별도 접근 권한으로 관리해야 한다.
