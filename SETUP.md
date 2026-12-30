# SETUP.md — Agent Bootstrap & Machine Setup Runbook

이 문서는 T3 Code(또는 터미널 CLI)에서 실행된 에이전트가 이 저장소를 읽고 **새 로컬 PC 또는 WSL 환경에 하네스를 안전하게 세팅**할 때 따르는 표준 절차입니다.

---

## 0. Git 주소만으로 시작할 때 (클론 전)

사용자가 저장소 URL(`https://github.com/leeh8911/harness-not-for-you.git`)만 제공한 경우:
```bash
git clone https://github.com/leeh8911/harness-not-for-you.git ~/.harness-not-for-you
cd ~/.harness-not-for-you
```
이후 아래 1~4단계를 그대로 진행합니다. (`sync.py --apply`가 `~/.agent-harness/state.json`에 저장소 경로와 현재 `VERSION`을 기록해 이후 자동 동기화가 동작합니다.)

---

## 1. 사전 환경 확인 (읽기 전용)

다음 항목을 확인하고 사용자에게 요약합니다.
1. OS 구분: Windows 호스트 / WSL(Linux) / macOS
2. Python 3.11 이상을 권장합니다. Ubuntu-22.04에서는 기본 Python 3.10으로도 동기화와 테스트를 확인했습니다. `python3 --version` 또는 Windows `py -3 --version`으로 확인합니다.
3. 존재하는 에이전트 설정 디렉터리 확인:
   - Claude Code: `~/.claude/`
   - OpenAI Codex: `~/.codex/`
   - Gemini CLI: `~/.gemini/`
   - Antigravity (T3 Code): `~/.gemini/config/`
   - 공통 표준 스킬 경로: `~/.agents/skills/`
   - T3 Code 워크플로우: `~/.t3/workflows/`
4. 기존 파일 충돌 여부 확인 (`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, `hooks.json`, `settings.json`, `config.toml`, `mcp_config.json`)

---

## 2. Dry-Run 실행 및 사용자 확인 (필수)

실제 파일을 쓰기 전에 반드시 `--dry-run`과 `--diff`를 실행해 변경 대상을 사용자에게 제시합니다.

```bash
python3 scripts/sync.py --dry-run --diff
```

사용자에게 아래 선택지를 명확히 확인합니다(사용자가 이미 전체 적용을 명시적으로 지시했다면 생략 가능):
- **적용 컴포넌트**: `instructions`, `skills`, `hooks`, `mcp`, `workflows` (기본: 전체)
- **적용 대상 에이전트**: `claude`, `codex`, `gemini`, `antigravity`, `t3` (기본: 감지된 대상 전체)
- **기존 레거시 스킬 정리 여부**: 기본값은 **비파괴 추가/갱신**이며, 기존 스킬을 삭제하지 않습니다. 사용자가 명시적으로 클린 설치를 요청한 경우에만 기존 비관리 스킬을 `.skill-backups/`로 백업 후 정리합니다.

---

## 3. 백업 후 적용

```bash
python3 scripts/sync.py --apply --backup
```

- 백업은 `~/.agent-harness-backups/<timestamp>/`에 자동 저장됩니다.
- 적용 항목별 동작:
  1. **Instructions**: `base.md + overlays/<agent>.md`를 조합해 각 전역 지침 파일의 `<!-- BEGIN/END AGENT-HARNESS MANAGED -->` 블록에 렌더링합니다.
  2. **Skills**: Codex와 Gemini CLI는 `~/.agents/skills/`를 공유하고 Claude는 자체 경로에도 복사합니다. Antigravity는 `~/.gemini/config/skills.json`에 공유 폴더의 절대 경로를 한 번만 등록합니다. 이전 설치에서 Codex와 Gemini에 복사한 스킬은 현재 원본이나 마지막 동기화 커밋의 원본과 모든 파일 및 폴더가 일치할 때만 백업 후 제거합니다. 수정한 사본과 링크는 보존하고 `[kept]` 옆에 이유를 표시합니다.
     일부 에이전트만 선택하면 해당 에이전트의 정리 완료 여부를 따로 기록합니다. 이후 개별 스킬을 직접 복사하면 그 사본은 보존합니다. 전체 동기화 전에 이전 릴리스의 스킬 목록이 모두 다시 나타나면 0.7.2가 사본을 다시 만든 경우로 보고 각 사본을 재검사합니다. 목록 전체를 직접 복사한 경우도 같은 기준을 적용합니다.
  3. **Hooks**: `hooks/core/` 스크립트를 `~/.agent-harness/hooks/`로 복사하고, `hooks/manifests/hooks.registry.json`을 각 에이전트 규격(Claude `settings.json`, Codex `hooks.json`, Gemini `settings.json`, Antigravity `hooks.json`)으로 비파괴 병합합니다. Claude `settings.json`에는 `cleanupPeriodDays`(최소 180일, 기존 더 큰 값 보존)도 함께 비파괴 병합합니다.
  4. **MCP**: `mcp/registry.json`에서 각 타깃에 해당하는 서버만 해당 파일(JSON/TOML)에 비파괴 병합합니다.
  5. **T3 Workflows**: `workflows/models.json`의 모델 정의를 주입한 단일 파일 `.ts` 워크플로우를 `~/.t3/workflows/`로 배포합니다.

---

## 4. 설치 후 검증

```bash
python3 scripts/verify.py --installed
python3 -m unittest discover -s tests -v
node --test tests/*.test.mjs
```

검증 완료 후 다음 **수동 후속 조치**를 사용자에게 안내합니다:
1. **환경변수 설정 (MCP 인증용)**:
   - GitLab 사용 시: `GITLAB_PERSONAL_ACCESS_TOKEN`, `GITLAB_API_URL` (또는 `glab auth login`)
   - Notion 사용 시: `NOTION_API_KEY` (또는 각 앱 내 OAuth 로그인)
   - Context7: 원격 URL 사용 시 별도 키 불필요(선택적 `CONTEXT7_API_KEY`)
2. **네이티브 플러그인 설치**: `plugins/manifest.json`에 기록된 각 에이전트별 공식 설치 명령어 안내 (예: Claude `/plugin install ...`, Codex `/plugins`, Antigravity `agy plugin install ...`).
3. **RTK(선택)**: `rtk --version`이 `1.2.0` 이상인지 확인하고, 필요 시 `hooks/rtk-wrapper.sh`를 활성화합니다.
4. **선택 MCP(context-mode, 기본 꺼짐)**: 필요할 때만 `scripts/optional_mcp.py enable context-mode`(미리보기) → `--apply` → `verify` 순서로 켭니다. 하네스 훅 브리지(`context_mode_hook.py`)는 릴리스와 함께 설치되지만, 켠 에이전트에서 하네스가 쓴 MCP 항목이 수정 없이 남아 있을 때만 동작합니다. Codex에서는 브리지와 `ctx_execute`용 위험 명령 가드의 승인 상태를 직접 확인합니다. `status`는 현재 명령 훅의 해시와 승인 기록을 대조합니다. 기록이 없거나 해시가 일치하지 않으면 Codex에서 해당 훅을 검토하고 다시 승인합니다. 업스트림 `context-mode setup`은 쓰지 않습니다. 절차, 에이전트별 동작, 세션 통계와 보고용 `--report` 옵션은 `docs/context-mode.md`를 봅니다. Windows와 WSL은 각각 켭니다.
5. **세션 재시작**: Claude Code / Codex / T3 Code는 세션 시작 시 훅·설정을 스냅샷하므로 새 세션에서 적용 여부를 확인합니다.

---

## 5. 수정 공유 (브랜치 + PR/MR) 및 자동 동기화

- **하네스 수정 공유**: 사용자가 하네스 변경을 지시하면 원본 저장소(`~/.agent-harness/state.json`의 `repo_dir`)에서 수정한 뒤 아래 명령으로 브랜치·버전 증가·검증·PR/MR을 생성합니다.
  ```bash
  python3 scripts/propose.py --topic "<slug>" --title "<변경 요약>"
  ```

### 한 번에 업데이트하기

Windows와 로컬 WSL 배포판(기본 `Ubuntu-22.04` 우선, `state.json`의 `peer_distro` 또는 `HARNESS_WSL_DISTRO` 및 설치된 다른 WSL 배포판 자동 탐색 지원)에 하네스가 이미 설치돼 있다면 **둘 중 한 곳에서 한 번만** 실행합니다. 평소에는 세션 훅이 버전 상승을 감지해 실행합니다. 바로 업데이트하거나 같은 버전의 파일을 복구하려면 다음 명령을 사용합니다.

Windows PowerShell에서는 기존 설치 때 등록한 Python을 사용합니다.

```powershell
$py = (Get-Content -Raw "$HOME/.agent-harness/state.json" | ConvertFrom-Json).python_bin
& $py -B "$HOME/.agent-harness/hooks/auto_sync.py" --force
```

WSL에서는 다음과 같이 실행합니다.

```bash
python3 -B ~/.agent-harness/hooks/auto_sync.py --force
```

- 두 환경에 최초 설치가 끝나 있어야 합니다. 각자의 `~/.agent-harness/state.json`에 등록된 원본 저장소, 홈과 Python을 사용합니다. WSL 기본 사용자는 `wsl.exe -d <배포판> -- id -un`으로 확인합니다(`peer_distro`, `HARNESS_WSL_DISTRO`, `Ubuntu-22.04` 우선, 설치된 WSL 배포판 자동 탐색 순). WSL에서 Windows 실행 파일을 호출할 수 있어야 합니다. 짝지어진 로컬 WSL 배포판에만 적용하며 원격 장비에는 적용하지 않습니다.
- 두 저장소 모두 로컬 변경이 없는 `main`이어야 합니다. 시작한 쪽이 `origin/main`의 커밋을 정하고 상대편은 그 커밋까지 fast-forward합니다. 상대편에서 `--local-only`로 재귀 호출을 막습니다. 기존 사용자 설정과 관리 블록 밖의 메모를 보존하고 바뀌는 파일은 각 홈의 `~/.agent-harness-backups/`에 백업합니다.
- 양쪽의 `[verified]` 두 줄에 같은 버전과 커밋이 있어야 합니다. 각 환경에서 지침, 스킬, 훅, MCP 설정과 렌더링한 T3 워크플로우를 다시 비교합니다. Python 경로처럼 환경마다 다른 값은 각 환경의 기대값과 비교합니다. 세션에 이미 읽힌 설정은 새 세션에서 확인합니다.
- 상대편부터 적용하므로 한쪽만 성공할 수 있습니다. 명령이 실패하면 종료 코드는 0이 아닙니다. 완료된 쪽과 오류를 확인하고, 작업 중인 브랜치나 로컬 편집은 보존한 채 문제를 해결한 뒤 어느 쪽에서든 위 명령을 다시 실행합니다. 세션 훅은 문제를 알리고 작업을 계속합니다. 이전 버전의 훅으로 처음 전환할 때는 기존 훅이 오류나 검증 결과를 숨길 수 있습니다. 그때는 최신 `main`에서 `python3 -B scripts/bootstrap.py --apply --backup`을 한 번 실행하면 됩니다.
- 한쪽만 설치된 환경은 해당 환경만 갱신합니다. 한 번 연결된 상대편을 찾지 못하면 오류로 처리합니다. 한쪽에만 적용하려면 `--local-only`를 명시합니다. `sync.py --only`나 `--agents`로 일부만 선택하면 이번 작업만 해당 환경에 한정하며 기존 전체 설치 기록은 유지합니다. 다른 홈을 지정한 `--home`은 격리되고, 통합 테스트에서만 `--peer-home`으로 다른 임시 홈을 지정합니다.
- 설치 전에는 저장소에서 `python3 -B scripts/sync.py --dry-run --diff`로 양쪽 변경 대상을 봅니다. 이 명령은 저장소나 설치 파일을 갱신하지 않습니다. 개인 설정이 섞인 JSON과 TOML은 경로만 표시합니다. Windows에서는 등록한 Python으로 실행합니다. 실제 설치본을 건드리지 않고 두 방향을 재현하려면 Windows 저장소에서 `python -B tests/paired_update.py`를 실행합니다. 임시 Git 원격 저장소와 임시 홈 두 곳을 사용합니다.


---

## 6. 롤백 방법

문제가 발생하면 백업 디렉터리에서 복원하거나, 지침 파일의 `BEGIN/END AGENT-HARNESS MANAGED` 블록만 제거하면 즉시 원복됩니다.
