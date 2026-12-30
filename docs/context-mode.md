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
python3 scripts/optional_mcp.py status                          # 에이전트별 켜짐, 설치 상태, 훅 연결, Codex 승인 해시 일치 여부
python3 scripts/optional_mcp.py stats                           # 이 세션의 누적, 이번 응답, 표식 이후 (--mark/--since 작업명, --session ID, --json)
```

- `--agents claude,codex`처럼 대상을 줄일 수 있습니다. `enable`은 선택한 에이전트를 기존 선택에 더하고, `disable`은 선택한 에이전트만 뺍니다. `--home <임시 경로>`로 격리 환경에서 먼저 시험할 수 있습니다.
- `verify`는 **설치된 구성부터** 확인합니다. 켜진 에이전트마다 설정 파일에 하네스가 쓴 항목이 있고, 수정되지 않았으며, 레지스트리와 같을 때만 서버를 띄웁니다. 항목이 없거나 수동 등록, 편집, 버전 불일치이면 실행하지 않고 실패로 보고합니다. 그래서 사용자가 지정한 임의 명령은 실행되지 않습니다. 서버는 임시 HOME에서 띄워 `initialize`, `tools/list`를 호출하며 실제 `~/.context-mode`에는 쓰지 않습니다. 필수 도구(`ctx_execute`, `ctx_index`, `ctx_search`)가 없으면 실패입니다. `--no-handshake`로 서버 호출만 건너뛸 수 있습니다.
- 적용 후에는 새 세션에서 도구가 보이는지 확인합니다. 세션이 시작될 때 설정을 읽기 때문입니다.
- Windows와 WSL은 각자 켜야 합니다. WSL에서는 에이전트가 쓰는 PATH의 `node`가 24.15 이상이어야 합니다. 확인한 사실: 로그인 셸의 Node 24.14에서 서버는 `EBADENGINE` 경고와 함께 기동하지만 `tools/list`에 `ctx_doctor` 하나만 나옵니다. 이 상태는 쓸 수 없으며 `verify`가 필수 도구 누락으로 실패시킵니다. 비로그인 셸의 Node 12는 문법 오류로 기동하지 못합니다.

## 훅 브리지

`hooks/core/context_mode_hook.py` 하나가 `sync.py`의 기존 관리 그룹으로 Claude Code, Codex, Gemini CLI에 렌더링됩니다. Antigravity는 업스트림이 지원하지 않아 제외합니다. 사용자가 둔 훅, 기존 보안 가드(`secret_guard`, `risky_ops_guard`), RTK와 나란히 동작하고 다시 동기화해도 중복되지 않습니다.

**언제 동작하는가.** 세 조건이 모두 맞을 때만 동작합니다. 하나라도 틀리거나 확인하지 못하면 안내, 차단, 공식 훅 실행, 기록을 모두 하지 않고 즉시 종료합니다.

1. `state.json`의 `optional_mcp.context-mode.agents`에 그 에이전트가 있다.
2. 그 CLI의 설정에 하네스가 쓴 MCP 항목이 **그대로** 있다. 항목의 소유 해시가 `state.json`의 `managed` 값과 같아야 합니다. 항목 삭제, `enabled = false`, 사용자 편집, 설정 파일을 읽을 수 없는 경우(Codex는 TOML 파서가 없는 경우 포함)는 모두 꺼진 것으로 봅니다.
3. 항목의 인자가 브리지가 고정한 `context-mode@2.2.20`을 가리키고, Claude는 프로젝트의 `disabledMcpServers`에 막혀 있지 않다.
4. Gemini는 CLI가 서버를 불러올 때 쓰는 규칙과 같은 판정을 한다. (a) `mcp.allowed` 키가 있으면(빈 목록 `[]` 포함) 그 목록에 이름이 있어야 하고, (b) `mcp.excluded`에 없어야 하며, 이름은 소문자와 앞뒤 공백 제거 후 비교합니다. (c) `~/.gemini/mcp-server-enablement.json`(`gemini mcp disable`이 쓰는 영구 비활성 파일)의 `context-mode` 항목이 `enabled: false`가 아니어야 합니다. 파일이 없으면 켜짐, 읽을 수 없거나 JSON 객체가 아니면 Gemini가 서버를 끄므로 꺼짐으로 봅니다.

확인한 사실: 위 항목별로 임시 HOME에서 설정을 바꿔 가며 브리지가 아무 출력도 내지 않는 것을 시험했습니다. Gemini의 영구 비활성은 번들에 들어 있는 실제 `McpServerEnablementManager` 클래스로 `disable`을 호출해 `{"context-mode":{"enabled":false}}`를 만들고 확인했습니다. Windows Gemini 0.71.1과 WSL Gemini 0.74.0 모두 20 KB 파일 `read_file`이 기준선에서는 차단되고 기록되었고, 비활성 뒤에는 출력도 기록도 없었으며(0건), `enable` 뒤(`{}`로 항목 삭제)에는 다시 차단과 기록이 돌아왔습니다. **두 버전 모두 `gemini mcp disable/enable` 명령 자체는 항상 `Server 'x' not found`로 끝납니다.** 번들의 `getMcpServersFromConfig`가 `{mcpServers, blockedServerNames}` 객체를 돌려주는데 이 명령은 그 객체의 키를 서버 이름으로 비교하기 때문이며(`mcp list`는 구조 분해를 해서 정상), 그래서 CLI 명령이 아니라 매니저 클래스를 직접 호출했습니다. 사용자는 이 파일을 대화형 `/mcp disable`로 만들 수 있으나 그 경로는 실제 TUI로 시험하지 않았습니다. 확인하지 못한 것: Codex의 프로젝트 `.codex/config.toml` 또는 프로필, Gemini의 작업 폴더 `.gemini/settings.json`이 같은 이름의 서버를 덮어쓰는 경우, `GEMINI_CLI_HOME`으로 홈을 옮긴 경우, 세션 안에서만 끄는 `--session` 비활성(메모리에만 있음), 에이전트 세션이 설정을 바꾸기 전에 시작되어 도구가 실제로는 보이지 않는 경우는 감지하지 못합니다. 그 경우 안내만 나가고 도구가 없을 수 있으며, 공통 지침이 "도구가 없으면 일반 명령으로 진행"을 규정합니다.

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
- **로컬 DB에 남는 것.** 공식 서버와 훅은 프로젝트별 `~/.context-mode/projects/<해시>/context.db`에 명령(`key` 열의 `ctx_execute:<코드>` 정규화 문자열), 작업 경로(`worktree`, `path`), 출력 원문(`body`와 FTS `chunks`)을 저장합니다. 비밀이 명령이나 출력에 섞이면 같은 곳에 남습니다. `ctx_purge`의 `session`은 업스트림 소스상 `events` 행만 지우고(`DELETE FROM events WHERE session_id`), `intent`나 `ctx_index`로 색인한 `chunks`와 `sources`는 남깁니다. 색인까지 지우려면 `source`(이름 지정) 또는 `project`(프로젝트 전체)를 쓰고, 이 하네스는 `session` 삭제가 색인 삭제를 보장한다고 가정하지 않습니다.

**기존 보안 가드와의 관계.** 브리지는 가드를 대신하거나 우회하지 않습니다. `ctx_execute(code)`와 `ctx_batch(commands)`는 셸 명령을 실행하므로, 기존 `Bash`용 가드가 같은 규칙으로 판정하도록 가드 훅을 따로 더했습니다.

- `agent-harness-risky-ops-guard-ctx`: 세 에이전트의 `ctx_execute`, `ctx_batch`에 `risky_ops_guard.py`를 적용합니다. `code`, `commands`(문자열 또는 `{command}`)를 셸 명령과 같은 규칙으로 보고, 여러 줄 스크립트는 줄 단위로도 봅니다(`Bash` 가드의 `^` 앵커는 첫 줄만 보기 때문입니다).
- `agent-harness-secret-guard-ctx`: Gemini의 `ctx_*`에 `secret_guard.py`를 적용합니다. Claude와 Codex는 기존 `mcp__.*` matcher가 이미 덮고 있습니다. 세 에이전트 모두 **모든 인자**(`intent`, `queries`, `file`, `summary` 등)를 기존처럼 검사하고, 거기에 `code`와 `commands`를 원문 그대로 더해 검사합니다(JSON으로 직렬화하면 따옴표 이스케이프 때문에 `api_key = '...'` 패턴을 놓칩니다). 위험 명령(`risky_ops`)만 실행 범위인 `code`와 `commands`로 한정합니다. 세 CLI 모두 코드가 아닌 인자에만 모의 비밀이 있는 경우가 차단됨을 회귀 테스트로 확인합니다.
- Codex 기존 가드 훅의 matcher는 바꾸지 않았습니다. Codex는 훅 정의가 바뀌면 신뢰를 다시 받아야 하므로, 이미 승인된 기존 가드가 승인 해제되어 멈추는 일이 없게 하려는 것입니다. 대신 새 가드는 새 훅 그룹입니다. Claude 기존 가드 훅에는 Windows `PowerShell` 도구가 포함됩니다.
- 가드는 `opt_in`이 아니며 항상 fail-closed입니다. `ctx_*` 도구가 없는 환경에서는 matcher가 맞지 않아 실행되지 않습니다.
- 검증: 위험 명령과 모의 비밀 입력(실제 비밀 아님)은 `Bash`와 같이 막히고, 평범한 `echo`, `git status`, `grep`, 환경변수 참조는 `Bash`와 같이 통과합니다. Gemini에서 위험 명령은 기존 가드와 같은 `ask`로 판정되며, 비대화형 실행에서는 승인을 기다리며 멈춥니다.
- 참고: `risky_ops_guard`는 이제 `git clean -fdx`처럼 `fd` 뒤에 다른 플래그가 붙은 변형과 여러 줄 스크립트의 각 줄을 함께 검사하며, Claude `PowerShell` 도구도 가드 범위에 포함됩니다.

**Codex 훅 승인 확인.** MCP 도구가 정상 작동해도 Codex가 기록용 훅을 실행하지 않으면 세션 기록은 생기지 않습니다. 동기화 후 각 환경의 Codex에서 브리지 3개와 `ctx` 위험 명령 가드 1개의 명령과 승인 상태를 확인합니다. 하네스는 사용자를 대신해 승인하지 않습니다.

- `status`와 `verify`는 Codex 0.180의 명령 훅 정규화 방식으로 현재 해시를 계산하고 `hooks.state`의 `trusted_hash`와 비교합니다. `status`는 Context Mode가 꺼져 있어도 설치된 Codex 하네스 훅을 검사합니다. 승인 기록이 없거나 해시가 다른 경우에는 Codex에서 해당 명령을 검토하고 승인합니다. 두 명령은 승인 기록을 변경하지 않습니다. `verify`는 같은 그룹에 브리지 핸들러가 중복 등록된 경우도 알려 줍니다.
- 실제 상태는 해당 작업 폴더에서 Codex의 훅 목록(`hooks/list`의 `trustStatus`)으로 확인합니다. 아직 승인하지 않은 훅은 `untrusted`, 승인 후 정의가 바뀐 훅은 `modified`로 표시되며 두 경우 모두 실행되지 않습니다. 위험 명령 가드도 실행되지 않으면 `ctx_execute`와 `ctx_batch`에 이 가드의 검사가 적용되지 않습니다. 기존 `secret_guard`는 별도 훅입니다.
- 승인 상태가 정상인데 기록이 없으면 실제 도구 이름과 훅의 `matcher`, 훅 입력의 `session_id`, `~/.agent-harness/context-mode/`의 해당 세션 파일을 순서대로 대조합니다. Codex 브리지는 `PreToolUse`에서 세션 기록을 만들 수 있고 `PostToolUse`에서 `mcp__context_mode__ctx_*` 호출을 기록합니다. `Stop`은 기존 기록에 응답 경계만 추가합니다. 첫 기록이 생기면 응답이 끝나기 전에도 조회할 수 있습니다. `stats --mark`는 기존 세션에만 표식을 추가합니다.

**Gemini 훅 제한 시간.** Gemini CLI는 훅 `timeout`을 **밀리초**로 읽습니다. 이전 렌더링은 초 단위 값(예: 10)을 그대로 넣어서 Gemini의 모든 하네스 훅(`secret_guard`, `risky_ops_guard` 포함)이 `Hook timed out after 10ms`로 즉시 실패하고 통과했습니다. 이제 Gemini에는 `timeout_sec`을 밀리초로 바꿔 씁니다. 이 수정으로 Gemini의 기존 가드가 처음으로 실제 차단을 합니다.

**통계.** 훅이 본 호출만 세어 `~/.agent-harness/context-mode/<agent>-<session>.jsonl`에 쌓습니다. `stats`는 응답이 끝나기를 기다리지 않고 이 기록을 **그 자리에서** 읽으므로 첫 응답 중에도 지금까지의 호출이 나옵니다. 기록에는 도구 이름, 바이트 수, 작업 폴더의 해시만 있고 명령, 경로, 프롬프트, 출력은 없습니다.

```bash
python3 scripts/optional_mcp.py stats --mark build-1 --report    # 작업 시작 표식
python3 scripts/optional_mcp.py stats --since build-1 --report   # 일반 보고용 한 줄
python3 scripts/optional_mcp.py stats --since build-1            # 진단용 상세 결과
```

| 범위 | 의미 |
|---|---|
| 누적: 세션 전체 | 그 에이전트 세션이 시작된 뒤 전부 |
| 이번 응답 | 마지막 응답 종료(Claude와 Codex는 `Stop`) 이후. 첫 응답에서는 세션 전체와 같습니다. Gemini는 `SessionEnd`만 있어 세션 종료 때만 경계가 생깁니다. |
| 표식 이후 | `--mark`로 남긴 시점 이후. 여러 응답에 걸친 작업의 증분은 이것만 맞습니다. |

호출 세션은 CLI가 명령에 넘기는 세션 ID 환경변수로 찾습니다. 실제 CLI에서 확인한 값은 Claude `CLAUDE_CODE_SESSION_ID`, Codex `CODEX_THREAD_ID`와 `CODEX_SESSION_ID`입니다. **Gemini CLI는 세션 ID를 주지 않아** `--session <id>`를 직접 지정해야 하고, 그렇지 않으면 `측정 불가`로 끝납니다(종료 코드 1). 에이전트 종류가 다른 ID는 선택에 쓰지 않으며, 한 세션으로 정해지지 않으면 추측하지 않습니다.

| 항목 | 의미와 한계 |
|---|---|
| ctx 호출 수 | 그 에이전트 세션에서 훅이 실행을 확인한 `ctx_*` 호출. 훅이 실행되지 않은 호출(Codex 미승인 등)은 세지 못합니다. 이때 `공식 훅 미실행` 횟수와 0회 호출을 구별해서 봅니다. |
| ctx 절감 | 공식 DB의 행이 **이 에이전트 세션과 프로젝트의 것임이 증명될 때만** `샌드박스 B → 반환 B`를 기록합니다. 증명은 (a) 행의 `session_id`가 에이전트 세션 ID와 같고 `worktree`가 훅의 작업 폴더를 포함하거나, (b) Claude의 행 `call_id`가 훅의 `tool_use_id`와 같을 때이며, 도구, 에이전트, 반환 바이트도 같고 같은 후보가 정확히 하나여야 합니다. 두 증명이 서로 어긋나면(행이 다른 `call_id`를 가졌거나, 같은 `call_id`인데 다른 세션) 그 행은 쓰지 않고, 신뢰할 수 있는 ID가 충돌하면 `측정 불가`입니다. 같은 `call_id`의 행이 있으면 그 행만 후보로 봅니다. 한 행을 두 번 세지 않도록 행마다 `<원장>.claims/` 아래에 `O_EXCL`로 표식 파일을 만들어 선점하며, 병렬 프로세스 8개가 같은 행을 동시에 봐도 한 번만 세어집니다(읽고 쓰는 방식은 12000 B를 24000 B로 센 적이 있었습니다). 시간 창이나 최근 DB 같은 추측은 쓰지 않습니다. 증명이 없으면 `측정 불가`입니다. `ctx_index`는 `kind=index` 행이라 함께 봅니다. |
| 훅 안내 | 공식 훅이 큰 읽기나 덤프를 차단하고 `ctx_*` 호출을 안내한 횟수. 모델이 그 안내를 따랐는지는 호출 수로 따로 봅니다. |
| 출력 대체 | Claude와 Gemini에서 훅이 큰 출력을 줄인 경우 `원문 B → 대체문 B`. 원문은 에이전트가 훅에 넘긴 크기입니다(Claude는 자체 30,000 B 상한이 먼저 적용됩니다). |

확인한 사실(실제 CLI, 모의 모델): Claude와 Codex의 `ctx_execute`는 행의 세션 ID가 에이전트 세션과 같아 `57490 B → 235 B`로 측정되었고, Claude 행에는 `call_id`도 있었습니다. Gemini의 행은 서버 프로세스(`mcp:<id>`)로만 기록되어 세션과 연결할 방법이 없으므로 `측정 불가`입니다. 이전 판은 같은 `mcp:` 행 하나를 다른 세션의 호출마다 각각 세었고, 이를 제거했습니다.

**일반 채팅과 위임 결과**에는 작업 시작 시 `stats --mark <작업명> --report`로 표식을 남기고, 종료 시 `stats --since <작업명> --report`가 출력한 한 줄만 인용합니다. 작업마다 구별되는 이름을 씁니다. 표식 이후 절감량을 측정할 대상이 없거나 대상 중 일부라도 측정할 수 없으면 보고 문구가 나오지 않습니다. 세션을 식별할 수 없거나 기록·표식이 없을 때도 출력 없이 종료합니다(종료 코드 1). 출력이 없으면 통계 언급을 생략합니다. 프로젝트·세션 누적값이나 토큰 추정치로 대신하지 않습니다. 사용자가 원인 조사를 요청하면 `--report`를 빼고 상세 결과와 훅 실행 근거를 확인해 설명합니다.

## 쓰는 방법

- 훅이 닿는 경로(큰 `Read`, `cat` 덤프, Claude와 Gemini의 큰 출력)는 자동으로 `ctx_*` 안내나 대체로 처리됩니다.
- 빌드·테스트·정적 분석처럼 오래 걸리는 작업은 기본 셸에서 실행합니다. 표준 출력과 오류를 같은 로그 파일에 저장하고 원래 명령의 종료 코드를 보존합니다. 짧은 명령은 그대로 실행합니다. 위임할 때도 같은 규칙을 전달합니다.
- MCP 클라이언트가 서버의 실행 제한보다 먼저 응답 대기를 끝낼 수 있습니다. 실제로 정적 분석 도중 `tools/call`이 300초 만에 두 번 만료됐습니다. 서버 제한을 늘려도 클라이언트의 대기 시간은 바뀌지 않습니다. 시간 초과가 발생하면 기존 프로세스의 종료 여부와 로그를 확인한 뒤 재실행을 판단합니다.
- 예를 들어 테스트를 실행하는 별도 셸에서 Bash는 `python3 -m unittest discover -s tests -v >test.log 2>&1; rc=$?; exit "$rc"`, PowerShell은 `& $py -m unittest discover -s tests -v *> test.log; $rc = $LASTEXITCODE; exit $rc`를 씁니다. `$py`는 설치된 Python 실행 파일 경로입니다. 로그 분석 명령이 테스트의 종료 코드를 덮어쓰지 않도록 실행과 분석을 분리합니다.
- 저장한 로그나 코드에서 20줄을 넘게 읽거나 검색·분석·집계할 때는 Context Mode로 필요한 결과만 가져옵니다. 도구가 없거나 호출에 실패하면 일반 명령으로 진행합니다. 기존 훅이 명령을 차단하면 우회하지 않습니다.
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
- 훅 검증은 임시 HOME의 실제 Claude Code 2.1.347, Codex 0.178, Gemini CLI 0.71.1과 로컬 모의 모델로 했습니다. **T3 Code 앱 안의 실제 에이전트 세션(Codex 643개 명령 중 `ctx` 0회였던 환경)에서는 측정하지 않았습니다.** 모의 모델은 정해진 호출만 하므로 실제 모델이 안내를 따르는지는 확인하지 못했습니다. Codex는 이 실험에서만 `--dangerously-bypass-hook-trust`를 썼고 사용자 설정에는 신뢰를 기록하지 않았습니다.
- 동시에 여러 에이전트 세션이 같은 작업공간에서 도는 경우와 다른 프로젝트의 경우는 단위 테스트(가짜 공식 DB)로만 확인했습니다.
- 로그 1세트, Windows 1대, 모델 없음입니다. 모델이 도구를 얼마나 잘 고르는지, 실제 세션 토큰은 측정하지 않았습니다.
- 정확도는 이 4문항과 2개 검색에 한정됩니다. RTK는 설치된 0.21.1로만 확인했고 SETUP.md가 권장하는 1.2.0 이상에서는 다를 수 있습니다.
- Claude, Codex, Gemini 모두 임시 HOME에서 `mcp list`로 항목을 읽는 것을 확인했습니다. Gemini는 `Connected`였고 Claude는 작업 폴더 신뢰 전이라 `Not checked`였으며 Codex는 `enabled`였습니다. 실제 대화 세션에서의 도구 호출은 하지 않았습니다.
