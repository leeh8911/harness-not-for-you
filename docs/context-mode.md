# context-mode 선택 도입 (기본 비활성)

[mksglu/context-mode](https://github.com/mksglu/context-mode)는 대용량 도구 출력을 로컬 SQLite 색인에 두고 에이전트에는 필요한 부분만 돌려주는 MCP 서버입니다. 이 하네스는 **MCP 서버 등록과, 같은 선택 상태를 따르는 훅 브리지**를 선택 기능으로 제공합니다. 기본 동기화(`sync.py`)는 이 서버를 등록하지 않으며, 브리지 훅은 서버를 켠 에이전트에서만 동작합니다.

## 범위와 원칙

- 대상은 Claude Code, Codex, Gemini CLI입니다. Antigravity는 업스트림이 지원하지 않아 제외했습니다.
- 업스트림의 `context-mode setup`과 네이티브 플러그인은 쓰지 않습니다. `setup`은 Codex에 `default_tools_approval_mode = "approve"`와 훅 `trusted_hash`를 쓰고, Claude Code와 Gemini CLI에는 플러그인과 확장으로 MCP를 한 번 더 등록하기 때문입니다. 대신 공식 훅(`hook.mjs`)을 하네스 훅이 호출합니다(아래 훅 브리지).
- 버전은 `mcp/registry.json`에서 `context-mode@2.2.20`으로 고정했습니다. 올릴 때는 PR로 바꿉니다.
- 켜짐 여부는 머신별, **에이전트별**로 `~/.agent-harness/state.json`의 `optional_mcp`에 기록합니다. Codex만 켜면 이후 전체 동기화에서도 Claude와 Gemini는 켜지지 않고, 일부만 끄면 나머지 상태가 남습니다. 저장소에는 `enabled: false`로 남습니다.
- 소유 판정은 패키지 이름이 아니라 **하네스가 쓴 구성의 해시**로 합니다. 하네스는 에이전트마다 기록한 내용의 SHA-256을 `state.json`에 남기고, 현재 구성이 그 해시와 같을 때만 자기 것으로 봅니다. 다른 버전(예: 2.2.19)이나 `env`를 넣어 수동 등록한 항목, 등록 후 사용자가 고친 항목은 동기화에서 덮어쓰지 않고 `disable`에서 지우지 않습니다(`[skip]`, `[keep]`으로 알립니다). 레지스트리의 고정 버전이 바뀌면 고치지 않은 항목만 갱신합니다.
- Codex `config.toml`에서는 서버마다 별도 마커 블록(`# BEGIN AGENT-HARNESS OPT-IN MCP context-mode`)을 씁니다. 소유 해시는 **파일 전체를 TOML로 파싱한 실효 구성**과 블록 텍스트를 함께 담습니다. 그래서 블록 밖의 `[mcp_servers.context-mode.env]`, 블록 끝 뒤에 붙인 `enabled = false`, 따옴표나 이스케이프(`"context\u002dmode"`)로 바꾼 표기, 인라인 표처럼 텍스트 검색으로는 놓치는 편집도 모두 "수동 또는 편집됨"으로 판정해 건드리지 않습니다. 중복 정의처럼 파싱이 안 되는 파일은 쓰지 않고 중단합니다.
- `enable`과 `disable`은 **opt-in 항목과 그 소유 상태만** 씁니다. Context7 같은 기본 MCP는 다시 동기화하지 않고, 바꿀 것이 없으면 파일을 쓰지 않습니다(바이트와 수정 시각이 그대로입니다). 켠 적이 없는 상태에서 `disable`을 해도 아무것도 쓰지 않습니다. Codex 설정 파일이 없거나 `mcp_servers`가 없어도 켤 수 있고, CRLF 파일은 줄바꿈을 유지합니다.
- 쓰기 전에 모든 대상(Claude, Codex, Gemini와 상태 파일)을 먼저 계획하고 검증합니다. 하나라도 실패하면 아무것도 쓰지 않습니다. 쓰는 도중 실패하면 이미 쓴 파일을 이전 내용으로 되돌립니다. 소유 정보를 만드는 `enable`은 상태 파일을 먼저, 소유 정보를 지우는 `disable`은 마지막에 씁니다. 그래서 읽기 전용 파일처럼 쓰기에 실패해도 소유 정보가 남아, 권한을 되돌린 뒤 같은 명령을 다시 실행하면 정리됩니다.
- Codex는 결과를 다시 파싱해 의도한 서버 외의 설정이 바뀌면 중단합니다. JSON 설정의 `mcpServers`는 없으면 만들고, `null`이나 배열처럼 객체가 아니면 교체하지 않고 중단합니다(전체 동기화 포함).
- Codex opt-in 작업에는 TOML 파서가 필요합니다. Python 3.11 이상은 `tomllib`을, 3.10은 `tomli`가 있으면 그것을 씁니다. 파서가 없으면 Codex opt-in 작업만 명확한 오류로 중단하고(`--agents claude,gemini`로 제한 가능) 기본 동기화(opt-in 없음)는 이전과 같이 동작합니다.
- 에이전트별 명령은 `context-mode server --agent <claude-code|codex|gemini>`입니다. Windows에서는 `cmd /c npx ...`로 감쌉니다. `.cmd` 파일을 직접 실행하지 못하기 때문입니다. Codex에는 첫 실행의 npx 다운로드를 고려해 `startup_timeout_sec = 60`을 넣습니다.

## 사용 순서

사전 조건은 Node 24.15 이상, 설치된 하네스(`state.json`)입니다. 아래 명령은 모두 저장소 루트에서 실행합니다. Windows에서는 `state.json`의 `python_bin`을 사용합니다.

```bash
python3 scripts/optional_mcp.py enable context-mode            # 1. 미리보기 (쓰지 않음)
python3 scripts/optional_mcp.py enable context-mode --apply    # 2. 적용 (변경 파일 백업)
python3 scripts/optional_mcp.py verify context-mode            # 3. 등록, 훅 연결, 중복 훅 부재, 실제 MCP 호출, 공식 훅 발동 확인
python3 scripts/optional_mcp.py disable context-mode --apply   # 되돌리기 (하네스가 쓴 항목만 제거)
python3 scripts/optional_mcp.py status                          # 에이전트별 켜짐, 설치 상태, 훅 연결, Codex 신뢰 여부
python3 scripts/optional_mcp.py stats                           # 세션별 호출 수와 절감 기록 (--session ID, --json)
```

- `--agents claude,codex`처럼 대상을 줄일 수 있습니다. `enable`은 선택한 에이전트를 기존 선택에 더하고, `disable`은 선택한 에이전트만 뺍니다. `--home <임시 경로>`로 격리 환경에서 먼저 시험할 수 있습니다.
- `verify`는 **설치된 구성부터** 확인합니다. 켜진 에이전트마다 설정 파일에 하네스가 쓴 항목이 있고, 수정되지 않았으며, 레지스트리와 같을 때만 서버를 띄웁니다. 항목이 없거나 수동 등록, 편집, 버전 불일치이면 실행하지 않고 실패로 보고합니다. 그래서 사용자가 지정한 임의 명령은 실행되지 않습니다. 서버는 임시 HOME에서 띄워 `initialize`, `tools/list`를 호출하며 실제 `~/.context-mode`에는 쓰지 않습니다. 필수 도구(`ctx_execute`, `ctx_index`, `ctx_search`)가 없으면 실패입니다. `--no-handshake`로 서버 호출만 건너뛸 수 있습니다.
- 적용 후에는 새 세션에서 도구가 보이는지 확인합니다. 세션이 시작될 때 설정을 읽기 때문입니다.
- Windows와 WSL은 각자 켜야 합니다. WSL에서는 에이전트가 쓰는 PATH의 `node`가 24.15 이상이어야 합니다. 확인한 사실: 로그인 셸의 Node 24.14에서 서버는 `EBADENGINE` 경고와 함께 기동하지만 `tools/list`에 `ctx_doctor` 하나만 나옵니다. 이 상태는 쓸 수 없으며 `verify`가 필수 도구 누락으로 실패시킵니다. 비로그인 셸의 Node 12는 문법 오류로 기동하지 못합니다.

## 훅 브리지

`hooks/core/context_mode_hook.py` 하나가 `sync.py`의 기존 관리 그룹으로 Claude Code, Codex, Gemini CLI에 렌더링됩니다. Antigravity는 업스트림이 지원하지 않아 제외합니다. 사용자가 둔 훅, 기존 보안 가드(`secret_guard`, `risky_ops_guard`), RTK와 나란히 동작하고 다시 동기화해도 중복되지 않습니다.

**언제 동작하는가.** `state.json`의 `optional_mcp.context-mode.agents`에 그 에이전트가 있을 때만 동작합니다. 켜지 않았거나 `disable` 했으면 즉시 종료하며 아무것도 기록하지 않습니다. 서버를 켠 뒤에는 `enable`이 훅을 따로 쓰지 않고, 릴리스를 동기화할 때 훅이 설치됩니다.

**무엇을 호출하는가.** 이미 npm 캐시에 있는 고정 버전(`context-mode@2.2.20`)의 공식 `hook.mjs`를 `node`로 직접 실행합니다. `npx`로 부르면 호출마다 약 1.1초, 직접 실행하면 약 0.1초입니다. 캐시에 없거나 Node가 없거나, 공식 훅이 오류, 시간 초과(5초), JSON이 아닌 답을 내면 아무 출력 없이 통과시킵니다. 다운로드나 설치는 하지 않습니다. 공식 이벤트 중 사전 차단과 사후 대체만 쓰고 SessionStart, UserPromptSubmit, 편집 도구 계열은 쓰지 않습니다.

**에이전트별 실제 동작** (`context-mode@2.2.20`, 임시 HOME에서 실제 CLI와 로컬 모의 모델로 확인)

| 구분 | Claude Code | Codex | Gemini CLI |
|---|---|---|---|
| 큰 파일 읽기(16 KB 초과) | 차단, `ctx_execute(file=...)` 안내 | `cat`으로 읽을 때 차단, 같은 안내 | `read_file`과 `cat` 차단, 같은 안내 |
| 큰 셸 출력(4 KB 초과) | 출력을 색인하고 일부로 **대체** | 대체 없음 | 출력을 색인하고 일부를 차단 사유에 담아 **대체** |
| `cat 큰파일` 사전 차단 | 안 함 (사후 대체로 처리) | 함 | 함 |
| 짧은 명령 | 그대로 실행 | 그대로 실행 | 그대로 실행 |
| 일반 빌드·테스트·검색 명령(`colcon`, `make`, `pytest`, `grep -r`, `git diff`) | 사전 차단 없음 | 사전 차단 없음 | 사전 차단 없음 |

- Codex의 `exec_command`는 훅에 `Bash`로 전달됩니다. 실제 Codex 0.178에서 `cat` 차단과 안내가 모델의 도구 결과에 들어가는 것을 확인했습니다.
- Codex에서는 공식 훅이 `curl`, `wget`, `gradle`, `mvn`도 `ctx_execute`로 보내도록 차단합니다. 업스트림 정책이며 이 하네스가 바꾸지 않습니다.
- Claude 안내문은 업스트림이 플러그인 이름(`mcp__plugin_context-mode_context-mode__...`)으로 고정해 둡니다. 하네스가 등록한 이름은 `mcp__context-mode__...`라서 브리지가 출력의 이름만 바꿉니다.
- 브리지는 4,096 B 이하의 도구 출력은 공식 훅에 보내지 않습니다. 대체할 것이 없고, 공식 PostToolUse가 출력 **전체를 로컬 DB에 저장**하기 때문입니다. Codex는 대체가 불가능해서 ctx 도구 호출에만 PostToolUse를 겁니다.
- 공식 PostToolUse가 받는 큰 출력은 `~/.context-mode`의 SQLite에 원문 그대로 남습니다(로컬에만 있음). 출력에 비밀이 섞였다면 같은 곳에 남으므로 `ctx_purge`로 지웁니다.

**Codex 신뢰 승인.** Codex는 훅마다 사용자가 승인한(`trusted_hash`) 것만 실행합니다. 새 훅은 동기화한 뒤 Codex에서 한 번 승인해야 동작합니다. 하네스는 대신 승인하지 않으며 `status`와 `verify`가 승인이 필요한 항목을 알려 줍니다. 승인 전에는 명령이 평소처럼 실행됩니다. 이 변경으로 Codex 훅 그룹이 늘어도 기존 훅의 승인 기록은 유지됩니다(새 그룹이 뒤에 붙기 때문입니다).

**Gemini 훅 제한 시간.** Gemini CLI는 훅 `timeout`을 **밀리초**로 읽습니다. 이전 렌더링은 초 단위 값(예: 10)을 그대로 넣어서 Gemini의 모든 하네스 훅(`secret_guard`, `risky_ops_guard` 포함)이 `Hook timed out after 10ms`로 즉시 실패하고 통과했습니다. 이제 Gemini에는 `timeout_sec`을 밀리초로 바꿔 씁니다. 이 수정으로 Gemini의 기존 가드가 처음으로 실제 차단을 합니다.

**종료 통계.** 훅이 본 호출만 세어 `~/.agent-harness/context-mode/<agent>-<session>.jsonl`에 쌓고, Claude와 Codex는 `Stop`, Gemini는 `SessionEnd`에서 `*.summary.json`으로 합칩니다(Claude와 Codex의 `Stop`은 응답이 끝날 때마다 실행되므로 그 세션의 누적값으로 덮어씁니다). 기록에는 도구 이름과 바이트 수만 있고 명령, 경로, 프롬프트, 출력은 없습니다. 조회는 `optional_mcp.py stats`입니다.

| 항목 | 의미와 한계 |
|---|---|
| ctx 호출 수 | 그 에이전트 세션에서 훅이 실행을 확인한 `ctx_*` 호출. 훅이 실행되지 않은 호출(Codex 미승인 등)은 세지 못합니다. 이때 `공식 훅 미실행` 횟수와 0회 호출을 구별해서 봅니다. |
| ctx 절감 | 호출 직후(5초 이내) 공식 DB에 생긴 같은 도구, 같은 반환 바이트의 행이 **하나일 때만** `샌드박스 B → 반환 B`를 기록합니다. 행이 없거나 여러 개면 `측정 불가`입니다. 출력이 작으면 순 절감이 음수일 수 있습니다(응답 머리글 때문). |
| 훅 안내 | 공식 훅이 큰 읽기나 덤프를 차단하고 `ctx_*` 호출을 안내한 횟수. 모델이 그 안내를 따랐는지는 호출 수로 따로 봅니다. |
| 출력 대체 | Claude와 Gemini에서 훅이 큰 출력을 줄인 경우 `원문 B → 대체문 B`. 원문은 에이전트가 훅에 넘긴 크기입니다(Claude는 자체 30,000 B 상한이 먼저 적용됩니다). |

프로젝트 누적값(`ctx_stats`의 all-time)과 세션 값을 섞지 않습니다. 토큰은 추정하지 않으며 바이트만 기록합니다.

## 쓰는 방법

- 훅이 닿는 경로(큰 `Read`, `cat` 덤프, Claude와 Gemini의 큰 출력)는 자동으로 `ctx_*` 안내나 대체로 처리됩니다.
- 훅이 닿지 않는 경로는 공통 지침(`instructions/base.md` 3절)과 위임 지침(6절)이 보완합니다. 일반 빌드·테스트·검색 출력이 길 때, 특히 Codex에서는 처음부터 `ctx_execute`를 쓰도록 안내합니다. 짧은 명령은 그대로 실행합니다.
- 정확한 개수, 필터, 집계는 `ctx_execute`로 합니다. 검색은 순위 기반이라 전수 조회에 맞지 않습니다.
- 어디를 봐야 할지 모르는 탐색에는 `ctx_index`+`ctx_search`가 맞습니다.
- `ctx_execute`는 사용자 권한으로 코드를 실행합니다. 에이전트의 권한 확인을 끄지 않습니다. Codex에는 자동 승인(`default_tools_approval_mode`)을 넣지 않았습니다.
- 장기 결정과 금지사항은 계속 `decision-memory`(`.agent/decisions.md`)에 둡니다. context-mode의 세션 색인은 프로젝트별 `context.db`이며 결정 장부를 대체하지 않습니다.
- 지우려면 에이전트에서 `ctx_purge`를 쓰거나 `~/.context-mode`를 확인 후 정리합니다.

## 비교 실험 (2026-12-15, 격리 환경, 실제 로봇 로그)

대상은 WSL에 있는 실제 ROS 2 로그 3개의 읽기 전용 사본입니다. 요청에 적힌 `poc-personal-mobility` 경로는 이 머신에 없어서 `~/.ros/log`의 로그를 썼습니다. 로그 원문과 줄 내용은 저장소와 외부에 기록하지 않았고, 아래는 집계 수치뿐입니다.

| 파일 | 크기 | 줄 수 |
|---|---:|---:|
| planner_control | 2,576,614 B | 9,957 |
| bridge | 4,674,641 B | 6,874 |
| native_exec | 80,156 B | 335 |

질문 4개(T1~T4)는 레벨별 줄 수와 최다 WARN 로거, 상태값 상위 3개, ERROR 문구 종류 수, 로그 시간 길이입니다. 정답은 별도 Python 코드로 계산했습니다. 이 실험에는 LLM이 없습니다. 코드와 명령은 제가 작성했으므로 **도구 경로의 정확도와 출력량**을 측정한 것이고, 모델의 질문 해결 능력은 측정하지 않았습니다.

**측정값** (호출당 5회, 시간은 중앙값, 토큰은 바이트÷4 추정)

| 방식 | 출력 합계 (T1~T4) | 토큰 추정 | 시간 합계 | 정답 |
|---|---:|---:|---:|---|
| 원문 `cat` (두 파일) | 7,251,255 B | 약 1,812,814 | 해당 없음 | 200K 창 초과로 불가 |
| 셸 `grep/awk` | 171 B | 약 43 | 932 ms | 4/4 |
| `rtk log` (파일당 1회) | 3,232 B | 약 808 | 약 170 ms | 계수 오류, 2문항 답 불가 |
| context-mode `ctx_execute` | 305 B | 약 77 | 526 ms | 4/4 |

- RTK 0.21.1의 `log` 요약은 planner_control을 ERROR 9,932건, WARN 25건, INFO 0건으로 보고했습니다. 실제는 ERROR 0, WARN 4,405, INFO 5,552입니다. bridge의 ERROR도 6,378건으로 보고했고 실제는 6,350입니다. 상태값 분포와 시간 길이는 출력에서 구할 수 없습니다.
- 알고 있는 `grep/awk`는 이미 작아서 context-mode가 출력량을 더 줄이지 않았습니다. context-mode의 이점은 표준 CLI로 풀기 어려운 분석을 코드로 처리하고, 실수로 대용량을 통째로 읽는 일을 피하는 쪽입니다.
- 서버 시작은 1,582 ms(1회)이고 `tools/list` 응답은 7,496 B입니다. 이 값은 도구 정의의 **바이트 크기**이며, 모델이 실제로 청구받는 토큰 수와 같다는 근거는 없습니다. 토큰화 방식, 클라이언트의 도구 지연 로드와 프롬프트 캐시에 따라 달라지므로 실제 토큰 비용은 측정하지 않았고 손익분기도 계산하지 않았습니다.

**검색형 질문** (T5: native_exec의 WARN 7줄, T6: planner_control의 `execution_rollout` WARN 11줄)

| 방식 | T5 출력 / 재현율 | T6 출력 / 재현율 |
|---|---|---|
| 셸 `grep` | 2,087 B / 100% | 6,531 B / 100% |
| `rtk log` | 1,737 B / 71% | 1,858 B / 27% |
| `ctx_index`+`ctx_search` (질의 3개, 2개) | 4,925 B / 71% | 6,647 B / 45% |

색인 시간은 80 KB에 29 ms, 2.5 MB에 416 ms, 검색은 호출당 18 ms와 79 ms(중앙값)였습니다. 질의로 찾으면 일부 줄이 빠집니다. 전수 조회에는 `ctx_execute`나 `grep`을 쓰고, 검색은 후보를 좁히는 용도로 씁니다.

## 한계

- 훅 브리지의 실제 효과(모델이 안내를 따르는 비율, 세션 토큰)는 측정하지 않았습니다. 훅이 발동하고 안내와 대체가 모델에 전달되는 것까지만 확인했고, 위 비교 실험 수치는 훅 없는 상태의 값입니다. 업스트림 수치(README 벤치)는 검증하지 않은 인용입니다.
- 훅 검증은 임시 HOME의 실제 Claude Code 2.1.347, Codex 0.178, Gemini CLI 0.71.1과 로컬 모의 모델로 했습니다. 실제 모델이 안내를 따르는지는 확인하지 못했습니다. Codex는 이 실험에서만 `--dangerously-bypass-hook-trust`를 썼고 사용자 설정에는 신뢰를 기록하지 않았습니다.
- 로그 1세트, Windows 1대, 모델 없음입니다. 모델이 도구를 얼마나 잘 고르는지, 실제 세션 토큰은 측정하지 않았습니다.
- 정확도는 이 4문항과 2개 검색에 한정됩니다. RTK는 설치된 0.21.1로만 확인했고 SETUP.md가 권장하는 1.2.0 이상에서는 다를 수 있습니다.
- Claude, Codex, Gemini 모두 임시 HOME에서 `mcp list`로 항목을 읽는 것을 확인했습니다. Gemini는 `Connected`였고 Claude는 작업 폴더 신뢰 전이라 `Not checked`였으며 Codex는 `enabled`였습니다. 실제 대화 세션에서의 도구 호출은 하지 않았습니다.
