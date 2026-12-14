# GPT-6.3 Astra를 어디에 쓰고 어떻게 평가할까

설계, 복잡한 구현, 원인 분석, 블라인드 리뷰, 다른 계열이 작성한 코드의 독립 검증에 **GPT-6.3 Astra를 우선 사용합니다.** 분류와 단순 정리에는 GPT-6.2 Sol을, 범위가 분명한 일반 구현에는 Claude Sonnet을 유지합니다. Astra가 구현한 코드는 다른 계열이 새 스레드에서 검증합니다.

기본 원칙은 첫 시도부터 작업의 난도와 실패 비용에 맞게 선택하는 것입니다. 단일 난제에는 `max`, 독립 가설을 나눠 검증할 수 있는 최고난도 작업에는 `ultra`, 실험 결과를 보며 여러 차례 시도해야 하는 장기 과제에는 `persistent`를 씁니다. 낮은 강도부터 순서대로 실패를 겪을 필요는 없습니다.

## 무엇이 확인됐고 무엇을 시험하는가

2026년 12월 14일에 확인한 범위입니다.

| 근거 | 확인한 내용 | 하네스에 반영한 결정 |
|---|---|---|
| [OpenAI 출시 안내](https://openai.com/index/introducing-gpt-6-3-astra/)와 [전환 가이드](https://developers.openai.com/api/docs/guides/latest-model?model=gpt-6.3-astra) | OpenAI는 복잡한 코딩과 장기 작업을 주요 용도로 소개합니다. 이전 Astra에서 옮길 때 기존 프롬프트와 설정을 출발점으로 삼고 대표 과제에서 평가하도록 권합니다. | 기존 Astra 모델 ID를 `gpt-6.3-astra`로 바꿨습니다. 기존 `high`를 일반 작업의 비교 기준으로 유지합니다. Sol의 모델과 강도는 그대로 둡니다. |
| [Codex 모델 선택 안내](https://learn.chatgpt.com/docs/models)와 [장기 작업 안내](https://learn.chatgpt.com/docs/long-running-work) | Max는 단일 문제를 더 깊게 검토합니다. Ultra는 하위 에이전트가 작업을 나눌 수 있습니다. Persistent에서는 여러 단계를 거쳐 결과를 개선하며 사용량이 크게 늘 수 있습니다. | 병렬로 검토할 문제와 앞선 실험에 의존하는 문제를 나눕니다. Ultra 내부 작업을 다른 제공자의 독립 검증으로 세지 않습니다. |
| 이 환경의 T3 `orchestrator_capabilities`에서 `astra`를 검색한 결과 | Codex의 `gpt-6.3-astra`에는 아래 일곱 값이 있고 기본값은 `medium`입니다. | T3에서 명시적으로 선택합니다. 카탈로그의 기본값, 하네스의 권장값, 실제 실행 모델을 구분합니다. 다른 설치에서는 해당 환경의 목록을 먼저 확인합니다. |
| [OpenAI 모델 명세](https://developers.openai.com/api/docs/models/gpt-6.3-astra)와 [Responses API의 Persistent 안내](https://developers.openai.com/api/docs/guides/persistent-reasoning) | API의 고정 강도는 `low`부터 `max`까지 다섯 가지입니다. Persistent는 고정 강도를 비워 두는 별도의 베타 설정입니다. | T3의 `reasoningEffort` 일곱 값을 Responses API의 `reasoning.effort`로 그대로 복사하지 않습니다. `ultra`와 서비스 등급 Ultrafast도 별개입니다. |

**검증할 가설**은 Astra의 복잡한 구현이 첫 독립 검증에서 발견되는 차단 결함과 재작업을 줄이는지, 까다로운 분석에서 더 높은 강도가 시간을 들인 만큼 누락을 줄이는지입니다. 이 저장소의 실작업에서 개선 폭이나 비용 우위가 입증된 상태는 아닙니다. T3가 특정 계정에서 실제로 선택한 모델, 내부 병렬 실행 수, Persistent의 지속 시간과 사용량도 카탈로그만으로 알 수 없습니다.

## 작업별 선택 기준

| 상황과 예시 | 권장 강도 | 선택 이유와 확인할 결과 |
|---|---|---|
| 이미 확인한 출력에서 항목을 추출하거나 파일 목록을 분류합니다. | `low` | Astra를 직접 지정한 가벼운 작업에 한해 씁니다. 일반 분류는 Sol이 맡습니다. 누락 여부를 표본으로 확인합니다. |
| 범위와 정답이 분명한 짧은 수정이나 요약을 맡깁니다. | `medium` | 카탈로그 기본값과 비교하기 좋습니다. 빠른 처리보다 검증 누락이 더 큰 문제라면 상향합니다. |
| 한 모듈의 기능을 설계하거나 알려진 시나리오를 재검증합니다. | `high` | 변경 전후의 동작과 테스트를 함께 확인합니다. 기존 Astra 설정과 같은 강도로 세대 차이를 비교할 수 있습니다. |
| 공용 계약을 바꾸거나 여러 로그·가설을 대조하고, 구현·설계·테스트를 함께 리뷰합니다. | `xhigh` | 제공자부터 소비자까지의 영향 범위, 기각한 가설의 증거, 빠진 시나리오를 확인합니다. |
| 상태 전이 하나에서 드물게 발생하는 경쟁 조건을 추적하거나, 오판 시 데이터 손실 등 복구 비용이 큽니다. | `max` | 하나의 인과관계를 끝까지 추적합니다. 재현 테스트와 반례를 요구합니다. `difficulty: "hard"` 또는 `riskLevel: "high-risk"`로 선택합니다. |
| 여러 독립 경로에서 동시에 계약 위반을 찾거나 복잡한 변경의 여러 가설을 따로 반증할 수 있습니다. | `ultra` | `difficulty: "exceptional"`로 선택합니다. 각 조사 범위와 통합 기준을 분명히 합니다. 병렬 검토가 금지된 작업에는 단일 분석에 맞는 `max`를 씁니다. |
| 간헐적 결함을 재현하고 원인을 좁히거나, 대규모 전환 후 실패 항목을 고치며 반복 검증합니다. | `persistent` | `difficulty: "long-horizon"`으로 선택합니다. 완료 조건, 실행 가능한 검사, 변경 허용 범위와 중단 조건을 먼저 적습니다. 정보가 없거나 단순히 기다려야 하는 문제는 실험을 계속해도 해소되지 않습니다. |

사용자가 지정한 `astraEffort`가 가장 앞섭니다. 자동 선택 우선순위는 장기 실험, 병렬로 나눌 수 있는 최고난도 작업, 고위험 또는 단일 난제, 복잡한 작업, 일반 작업 순입니다. 예를 들어 고위험 장기 과제에서는 `persistent`를 쓰면서 고위험 검증 절차도 유지합니다. `low`와 `medium`은 명시적으로 지정할 수 있습니다. 이 강도 선택은 승인 권한, 연결 경로, 도구 권한을 바꾸지 않습니다.

## 실제 역할 배정

| 경로 | 설계·진단 및 구현 | 검증 |
|---|---|---|
| [개발](../workflows/autonomous-dev.ts)의 단순 정리와 일반 구현 | Sol이 분류합니다. 요구가 명확하고 새 제약이 없는 단순 정리는 Sol이, 나머지는 기본적으로 Astra가 설계합니다. 일반 난도와 일반 위험이 모두 성립하면 단일 모듈은 Sonnet, 여러 모듈은 Neon이 테스트부터 리팩터링까지 맡습니다. | 설계는 설계자와 다른 Claude 또는 Gemini가 검토합니다. Sonnet이나 Neon이 구현하면 Astra가 독립 검증합니다. |
| 복잡한 개발 또는 고위험 변경 | Sonnet이 실패하는 테스트를 작성하고 Astra가 구현한 뒤 Sonnet이 리팩터링합니다. Astra가 구현을 마치지 못하면 Opus가 인계받습니다. | Astra 구현은 Neon이 검증합니다. 고위험이면 Opus도 따로 검증합니다. 매 회차에 현재 구현 담당 계열을 제외합니다. |
| [원인 분석과 수정](../workflows/root-cause-fix.ts) | 기본 난도는 `complex`입니다. Astra가 진단한 뒤 별도 스레드에서 수정합니다. 일반 위험에 `standard`를 지정하면 Neon이 진단하고 Sonnet이 수정합니다. | Astra의 수정은 Opus가, Sonnet의 수정은 Astra가 검증합니다. 진단 단계에서 승인이 필요하면 `autoApproveFix`가 켜져 있어도 확인합니다. |
| [교차 리뷰](../workflows/cross-review.ts) | 기본 난도는 `complex`입니다. Opus와 Astra, 기본적으로 Neon도 같은 원본을 읽고 서로의 결론을 보지 않은 채 검토합니다. | Opus가 의견을 종합합니다. `includeGemini: false`이면 두 계열이 검토합니다. 다수 의견과 재현으로 확인한 사실을 구분합니다. |

개발에서는 인터뷰로 의도가 바뀌면 다시 분류합니다. 난도를 명시하지 않은 경우 단순 정리 이외의 모듈 간 변경, 해석이 갈리는 설계, 새 제약은 최소 `complex`로 다룹니다. `planner`를 지정해도 설계자와 같은 제공자가 단독 검토할 수 없습니다. 첫 결함 수정은 직전 구현자가, 두 번째부터는 Opus가 맡습니다. 매번 **현재 GREEN 구현자**의 계열을 제외하고, 이전 구현 시도에도 참여하지 않은 계열을 우선합니다. 예를 들어 Astra의 구현을 Opus가 인계받으면 Neon이 먼저 검증합니다. 고위험이면 별도의 Astra 검증자도 참여하므로 과거의 모든 구현 시도와 완전히 독립된 의견은 Neon 쪽입니다.

사용량 제한이 확인되면 기존 교체 절차를 따릅니다. 사용자가 지정한 모델을 임의로 바꾸지 않습니다. 일반 테스트 실패, 시간 초과, 사용량 제한을 구별합니다. 워크플로우에 있는 GREEN 실패 시 대체 경로는 사용량 제한을 자동으로 판별하지 않습니다.

## 실행 방법

일반 대화에서 위임할 때는 `delegate_task`의 `target`을 지정합니다. 예를 들어 다음 설정은 병렬 조사가 가능한 고난도 분석에 씁니다.

```json
{"target":{"providerInstanceId":"codex","model":"gpt-6.3-astra","options":{"reasoningEffort":"ultra"}}}
```

워크플로우를 요청한 경우에는 아래처럼 입력합니다. 예시의 프로젝트와 작업은 실제 대상에 맞게 바꿉니다. `astraEffort`는 Astra를 쓰는 단계에만 적용됩니다. 예를 들어 설계를 Sol로 지정하면 그 단계의 모델은 그대로 유지됩니다.

```json
{"project":"/path/to/project","task":"공용 스키마를 변경하고 모든 소비자의 이전 형식 호환성을 테스트한다.","difficulty":"exceptional","riskLevel":"high-risk"}
```

```json
{"project":"/path/to/project","symptom":"동시 요청에서 간헐적으로 갱신이 사라진다. 재현 테스트와 기존 회귀 테스트가 통과하면 종료한다.","difficulty":"long-horizon","verifyCommand":"npm test"}
```

```json
{"project":"/path/to/project","subject":"마이그레이션의 누락 경로와 복구 가능성을 검토한다.","astraEffort":"max","includeGemini":true}
```

세 예시는 순서대로 `autonomous-dev`, `root-cause-fix`, `cross-review`의 입력입니다. 아래는 Bash에서 마지막 예시를 시작하는 방법입니다. 같은 키를 재사용하면 기존 실행을 가리킬 수 있습니다. [T3 워크플로우의 버전·재실행 규칙](https://github.com/pingdotgg/t3code/blob/main/skills/t3-workflows/SKILL.md)을 참고합니다.

```bash
t3 workflow start cross-review --key "<unique-key>" --input '{"project":"/path/to/project","subject":"마이그레이션의 누락 경로와 복구 가능성을 검토한다.","astraEffort":"max","includeGemini":true}'
```

`persistent`를 쓰는 Astra 단계는 기존 단계별 25~60분 제한을 지정하지 않습니다. 제공자나 T3의 실제 실행 한도는 여전히 적용될 수 있습니다. 다른 단계의 시간 제한과 승인 질문은 유지됩니다. 세 워크플로우의 버전은 2입니다. 동기화 전에 버전 1의 실행 중·대기 중·일시 정지된 작업을 확인하세요. 미완료 작업이 있으면 해당 정의가 필요하므로 완료하거나 이전 버전을 보존한 뒤 교체합니다.

## 기존 기록으로 평가하는 방법

**일반 위임**에서는 위임 결과의 요청 모델과 옵션, 실행 모델이 표시되면 그 값, 완료된 실행의 시작·종료 시각, 실제 검사 결과를 기존 대화에 한 줄로 남깁니다. 예를 들어 다음과 같은 형식입니다. 수치는 설명을 위한 예시입니다.

> 복잡한 원인 분석에서 Astra 6.3의 xhigh를 요청했습니다. 첫 독립 검증에서 차단 결함 1건을 재현했고, 한 차례 수정한 뒤 테스트 18개가 통과했습니다. 경과 시간은 14분이었고 사용량은 확인하지 못했습니다.

**워크플로우**에서는 T3가 보존하는 단계 이름에 `단계/요청 모델/요청 강도`를 넣습니다. 같은 스레드를 이어가는 단계에는 시작할 때 선택한 설정을 표시합니다. 별도 훅이나 로그 수집 서버를 추가하지 않습니다. [T3 CLI 조회 형식](https://github.com/pingdotgg/t3code/blob/main/apps/server/src/cli/workflow.ts)과 [단계 기록 계약](https://github.com/pingdotgg/t3code/blob/main/packages/contracts/src/workflow.ts)에 맞춰 [평가 스크립트](../scripts/workflow_metrics.py)가 한 실행의 요약을 JSON 한 줄로 출력합니다.

```bash
t3 workflow list --tag autonomous-dev
t3 workflow show "<run-id>" --json | python3 -B scripts/workflow_metrics.py
```

Windows PowerShell에서는 저장소 루트에서 다음 명령을 사용합니다. `python`은 Python 3.11 이상을 가리켜야 합니다.

```powershell
& "$HOME\.t3\bin\t3.cmd" workflow show "<run-id>" --json | python -B scripts/workflow_metrics.py
```

전체 조회 결과에는 요청 내용, 경로, 도구 출력 등이 있을 수 있습니다. 원문을 파일이나 공유 메시지에 저장하지 말고 파이프로 바로 전달합니다. 요약에는 허용된 분류, 숫자, 판정만 남습니다. 스크립트는 원본 기록을 바꾸지 않고 별도 파일도 쓰지 않습니다.

| 지표 | 읽는 법과 한계 |
|---|---|
| `workflow`, `profile`, `stage`, `requestedModel`, `requestedEffort` | 작업 종류와 난도, 배정한 설정입니다. 실제 실행 모델을 확인하려면 T3에서 해당 실행의 `executedModel`이 있는지 대조합니다. 이전 기록에서 요청값을 알 수 없으면 `null`입니다. |
| `state`, `outcome`, `elapsedMs`, `attempts` | 실행 상태와 품질 판정을 분리합니다. 시작·종료 시각의 차이는 밀리초 단위이며 승인 대기도 포함될 수 있습니다. 종료 전에는 `null`입니다. 병렬 단계 시간을 더해 총시간으로 쓰지 않습니다. |
| `passedTests`, `failedTests`, `unitTestsPassed`, `verifyPassed`, `rootCauseAddressed` | 에이전트가 구조화해 반환한 결과입니다. RED의 예상 실패를 구현 결함으로 세지 않습니다. 실경로 검사와 원인 해소 여부를 따로 확인합니다. |
| `findings`, `blockers`, `criticalRisks`, `missingGaps`, `disagreements`, `verdict` | 검토자가 보고한 수와 판정입니다. 같은 결함을 여러 명이 지적할 수 있습니다. 실제 결함은 재현이나 근거 확인 뒤 중복을 제거해 셉니다. |
| `fallbacksStarted`, `fixRoundsStarted` | GREEN 대체 단계와 검증 후 수정 단계가 시작된 횟수입니다. 중단된 시도도 포함합니다. 실행 재시도, 검증 횟수, 사람이 다시 수정한 시간은 별도입니다. |
| 토큰·요금·실행 강도 | 워크플로우 조회에는 단계별 확정 사용량이 없습니다. 같은 실행 범위로 명확히 확인할 수 있는 제공자 기록이 있을 때만 입력·출력·캐시·추론 토큰과 단위를 따로 적습니다. 누적 스레드 사용량을 단계마다 중복 합산하거나 API 단가로 구독 비용을 추정하지 않습니다. |

### 어떤 결과가 나오면 배정을 바꿀까

1. **같은 조건을 비교합니다.** 기존 Astra 기록이 있다면 같은 강도의 설계·검증부터 대조합니다. 기록이 부족하면 같은 기준 커밋, 요청, 테스트, 독립 검증자를 고정하고 강도나 구현자 중 한 가지만 바꿉니다. 읽기 전용 검토는 같은 자료로, 구현은 각기 격리한 작업 공간에서 비교합니다. 별도 비교 실행을 자동으로 시작하지 않습니다.
2. **품질부터 봅니다.** 첫 검증 통과율은 첫 회차의 모든 검증자가 테스트와 검증을 통과시키고 차단 결함이 없는 작업 수를 첫 검증까지 끝난 작업 수로 나눕니다. `accepted-with-findings`는 통과에서 제외합니다. 멈추거나 취소된 작업 수도 별도로 제시합니다. 디버깅은 재현과 실경로 복구, 리뷰는 실제로 확인된 결함과 나중에 발견된 누락을 기준으로 삼습니다.
3. **재작업과 시간을 함께 봅니다.** 같은 종류·난도·위험도별로 표본 수, 첫 통과 건수, 확인된 중대 결함 수, 재수정 횟수와 경과 시간 중앙값을 나란히 둡니다. 구현자를 교체한 경우와 검증 후 코드를 다시 수정한 경우를 구별합니다. 사용량이 확인된 사례 수를 따로 밝힙니다.
4. **조건에 따라 유지하거나 조정합니다.** 더 높은 강도에서 중대한 누락이나 재작업이 줄어들면 해당 유형에 유지합니다. 비슷한 과제에서 결과가 같고 시간과 사용량만 늘면 낮은 강도를 시험합니다. 작업 난도나 검증 범위가 다르거나 자료가 적으면 결론을 보류합니다. 어려운 작업에 높은 강도를 먼저 쓰기 때문에 전체 평균만으로 모델을 서열화하면 선택 편향이 생깁니다.

이 방식은 [OpenAI의 배포 전 평가 권고](https://developers.openai.com/api/docs/guides/deployment-checklist)를 참고했습니다. 운영 정책 변경은 검토된 사례를 근거로 별도 PR에서 진행합니다.
