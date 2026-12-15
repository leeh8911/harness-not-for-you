# context-mode 선택 도입 (기본 비활성)

[mksglu/context-mode](https://github.com/mksglu/context-mode)는 대용량 도구 출력을 로컬 SQLite 색인에 두고 에이전트에는 필요한 부분만 돌려주는 MCP 서버입니다. 이 하네스는 **MCP 서버 등록만** 선택 기능으로 제공합니다. 기본 동기화(`sync.py`)는 이 서버를 등록하지 않습니다.

## 범위와 원칙

- 대상은 Claude Code, Codex, Gemini CLI입니다. Antigravity는 업스트림이 지원하지 않아 제외했습니다.
- 훅은 설치하지 않습니다. 업스트림의 `context-mode setup`과 네이티브 플러그인은 훅과 지침 파일까지 건드리므로 쓰지 않습니다. RTK 훅과 충돌하지 않습니다.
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
python3 scripts/optional_mcp.py verify context-mode            # 3. 등록, 훅 부재, 실제 MCP 호출 확인
python3 scripts/optional_mcp.py disable context-mode --apply   # 되돌리기 (하네스가 쓴 항목만 제거)
python3 scripts/optional_mcp.py status                          # 에이전트별 켜짐과 설치 상태
```

- `--agents claude,codex`처럼 대상을 줄일 수 있습니다. `enable`은 선택한 에이전트를 기존 선택에 더하고, `disable`은 선택한 에이전트만 뺍니다. `--home <임시 경로>`로 격리 환경에서 먼저 시험할 수 있습니다.
- `verify`는 **설치된 구성부터** 확인합니다. 켜진 에이전트마다 설정 파일에 하네스가 쓴 항목이 있고, 수정되지 않았으며, 레지스트리와 같을 때만 서버를 띄웁니다. 항목이 없거나 수동 등록, 편집, 버전 불일치이면 실행하지 않고 실패로 보고합니다. 그래서 사용자가 지정한 임의 명령은 실행되지 않습니다. 서버는 임시 HOME에서 띄워 `initialize`, `tools/list`를 호출하며 실제 `~/.context-mode`에는 쓰지 않습니다. 필수 도구(`ctx_execute`, `ctx_index`, `ctx_search`)가 없으면 실패입니다. `--no-handshake`로 서버 호출만 건너뛸 수 있습니다.
- 적용 후에는 새 세션에서 도구가 보이는지 확인합니다. 세션이 시작될 때 설정을 읽기 때문입니다.
- Windows와 WSL은 각자 켜야 합니다. WSL에서는 에이전트가 쓰는 PATH의 `node`가 24.15 이상이어야 합니다. 확인한 사실: 로그인 셸의 Node 24.14에서 서버는 `EBADENGINE` 경고와 함께 기동하지만 `tools/list`에 `ctx_doctor` 하나만 나옵니다. 이 상태는 쓸 수 없으며 `verify`가 필수 도구 누락으로 실패시킵니다. 비로그인 셸의 Node 12는 문법 오류로 기동하지 못합니다.

## 쓰는 방법

훅이 없으므로 에이전트가 자동으로 `Read`나 `Bash` 출력을 가로채지 않습니다. 대용량 로그나 JSON을 다룰 때 `ctx_execute`(코드를 돌려 결과만 받기), `ctx_index`+`ctx_search`(색인 후 검색)를 쓰도록 요청에 적습니다.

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

- 훅 기반 자동 우회(업스트림이 내세우는 99% 절감의 근거)는 정책상 켜지 않아 측정하지 않았습니다. 업스트림 수치(README 벤치)는 검증하지 않은 인용입니다.
- 로그 1세트, Windows 1대, 모델 없음입니다. 모델이 도구를 얼마나 잘 고르는지, 실제 세션 토큰은 측정하지 않았습니다.
- 정확도는 이 4문항과 2개 검색에 한정됩니다. RTK는 설치된 0.21.1로만 확인했고 SETUP.md가 권장하는 1.2.0 이상에서는 다를 수 있습니다.
- Claude, Codex, Gemini 모두 임시 HOME에서 `mcp list`로 항목을 읽는 것을 확인했습니다. Gemini는 `Connected`였고 Claude는 작업 폴더 신뢰 전이라 `Not checked`였으며 Codex는 `enabled`였습니다. 실제 대화 세션에서의 도구 호출은 하지 않았습니다.
