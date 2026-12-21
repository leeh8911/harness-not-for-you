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

## 1. 증상을 재현한 조건과 근거를 기록한다

처음에는 읽기 전용으로 조사한다. 사용자가 겪은 오류, 종료 코드, 누락된 출력, 시각이나 주기의 이상을 기록한다. 정상 환경과 실패 환경의 차이, 최근 변경, 로그와 코드의 위치, 실제 관측값을 함께 남긴다. 가설마다 그 가설을 반박할 수 있는 검사를 정하고 어떤 관측으로 채택하거나 기각했는지 설명한다.

## 2. 증상에서 최초 유발 지점까지 거슬러 올라간다

각 단계에서 어떤 입력이나 상태 변화가 다음 현상을 일으켰는지 근거를 연결한다. 호출 경계에서 오류가 반환됐다는 사실만으로 조사를 끝내지 않는다. 연결된 단서에 따라 다음 여섯 계층을 살핀다.

| 원인 계층 | 확인할 내용 |
| --- | --- |
| 작업 공간 코드(`workspace_code`) | 호출자와 피호출자의 계약, 인자, 설정과 상태 전이를 대조한다. 수정한 소스가 설치본과 실행 프로세스에 반영됐는지 확인한다. |
| 공급사 코드(`vendor_code`) | 공급사 구현이나 공개된 인터페이스에서 입력을 처리하는 경로와 반환값을 확인한다. 비공개 부분은 접근 한계를 명시한다. |
| 서드파티 의존성(`thirdparty_dependency`) | 선언 버전, 설치 버전과 실제로 로드한 경로·버전을 구분한다. 업스트림 이슈, 패치와 릴리스 기록을 대조한다. 패치가 포함된 버전(`fixedIn`)과 직접 시험한 버전(`testedIn`)을 각각의 근거로 기록한다. |
| 바이너리 초기화와 빌드(`binary_init_or_build`) | 빌드 입력과 산출물의 식별자, 링크 대상, 로더가 선택한 바이너리와 초기화 순서를 추적한다. 빌드 실패라면 실제 빌드 입력과 실패한 출력 단계를 확인한다. |
| OS·커널·드라이버(`os_kernel_or_driver`) | 시스템 호출 결과, 커널 로그, 실제 로드한 드라이버 버전과 장치 상태를 같은 시점에 대조한다. |
| 외부 입출력·센서(`external_io_or_sensor`) | 원본 신호와 수신값의 시각, 단위, 주기 및 손실 지점을 대조해 어느 경계에서 처음 달라졌는지 확인한다. |

현재 증상을 설명하는 더 깊은 단서가 나오면 그 지점부터 계속 조사한다. 인과관계가 없는 문제는 `separateIssues`에 따로 기록하고 현재 수정에 섞지 않는다. 같은 근거만 반복되면 미확정으로, 권한이나 장비 제약에 닿으면 조사 불가로 보고한다. 두 경우 모두 확인한 범위와 다음에 필요한 검사를 남긴다.

## 3. 진단의 깊이를 검토한 뒤 수정한다

T3의 `root-cause-fix`에서는 독립 감사자가 근거와 누락된 검사를 확인한다. 일반 대화에서도 같은 기준으로 원인과 증거를 점검한다. 읽기 전용 조사로 가설을 구분할 수 없어 대조 실험이 꼭 필요할 때만 사용자에게 검사 방법을 제시하고 승인을 받는다. 승인된 버전 비교, 임시 빌드, 추가 진단 로그 수집은 원본과 분리된 환경에서만 진행한다. 원본을 변경하거나 원격 장비·실기기를 조작하지 않는다. 진단 로그에는 단계 진입과 상태 전이만 간결하게 남긴다.

진단 전용 요청이면 수정 전에 끝낸다. 원인이 작업 공간 밖에 있으면 저장소 안의 버전만 바꾸더라도 자동 승인 설정과 관계없이 사용자에게 수정 승인을 받는다. 가장 깊은 최초 유발 지점부터 수정하고 상위 단계에 남은 증상을 다시 확인한다. 예상과 다르면 가설과 변경의 영향을 다시 조사한다. 근거 없는 재시도, 임계값이나 예외 처리를 덧붙이지 않는다.

## 4. 서비스 복구와 원인 규명을 구분한다

독립 검증자에게는 관측된 증상, 최초 유발 지점과 미해결 원인, 변경 파일 목록, 사용자가 지정한 검사 방법과 완료 조건만 전달하고 구현자의 요약과 통과 보고는 전달하지 않는다. 검증자는 `git diff`를 직접 읽고 테스트와 실사용 경로를 다시 확인한다.

사용자가 요청한 실제 경로에서 원래 증상이 사라졌는지 확인한다. 예를 들어 실행 중인 노드의 토픽 주기와 화면 출력, 사용자가 실행한 CLI 명령, 실패했던 CI 작업의 결과를 대조한다. 재시작이나 단위 테스트 성공만으로 복구를 확정하지 않는다. 실기기 주행과 배포에는 별도 승인이 필요하다.

비공개 바이너리의 버전만 바꿔 증상이 사라졌고 실사용 경로에서도 이를 확인했다면 서비스 복구(`verificationState`)는 검증 완료로 기록한다. 내부에서 장애가 발생한 과정을 입증할 수 없다면 원인 규명(`diagnosisState`)은 미확정으로 유지한다. `unresolvedInternalCause`에 접근 한계와 공급사에 확인할 내용을 남긴다.
