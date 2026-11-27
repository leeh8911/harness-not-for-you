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
2. Python 3.11+ 실행 경로 확인 (`python3 --version` 또는 Windows `py -3 --version` / Codex 런타임 Python)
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
python3 scripts/sync.py --dry-run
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
  2. **Skills**: `skills/` 하위 8개 스킬을 `~/.agents/skills/` 및 각 에이전트 스킬 디렉터리에 동기화합니다. Antigravity는 `~/.gemini/config/skills.json`의 `entries`로 연결(또는 `~/.gemini/config/skills/` 동기화)합니다.
  3. **Hooks**: `hooks/core/` 스크립트를 `~/.agent-harness/hooks/`로 복사하고, `hooks/manifests/hooks.registry.json`을 각 에이전트 규격(Claude `settings.json`, Codex `hooks.json`, Gemini `settings.json`, Antigravity `hooks.json`)으로 비파괴 병합합니다.
  4. **MCP**: `mcp/registry.json`에서 각 타깃에 해당하는 서버만 해당 파일(JSON/TOML)에 비파괴 병합합니다.
  5. **T3 Workflows**: `workflows/models.json`의 모델 정의를 주입한 단일 파일 `.ts` 워크플로우를 `~/.t3/workflows/`로 배포합니다.

---

## 4. 설치 후 검증

```bash
python3 scripts/verify.py --installed
python3 -m unittest discover -s tests -v
```

검증 완료 후 다음 **수동 후속 조치**를 사용자에게 안내합니다:
1. **환경변수 설정 (MCP 인증용)**:
   - GitLab 사용 시: `GITLAB_PERSONAL_ACCESS_TOKEN`, `GITLAB_API_URL` (또는 `glab auth login`)
   - Notion 사용 시: `NOTION_API_KEY` (또는 각 앱 내 OAuth 로그인)
   - Context7: 원격 URL 사용 시 별도 키 불필요(선택적 `CONTEXT7_API_KEY`)
2. **네이티브 플러그인 설치**: `plugins/manifest.json`에 기록된 각 에이전트별 공식 설치 명령어 안내 (예: Claude `/plugin install ...`, Codex `/plugins`, Antigravity `agy plugin install ...`).
3. **RTK(선택)**: `rtk --version`이 `1.2.0` 이상인지 확인하고, 필요 시 `hooks/rtk-wrapper.sh`를 활성화합니다.
4. **세션 재시작**: Claude Code / Codex / T3 Code는 세션 시작 시 훅·설정을 스냅샷하므로 새 세션에서 적용 여부를 확인합니다.

---

## 5. 수정 공유 (브랜치 + PR/MR) 및 자동 동기화

- **하네스 수정 공유**: 사용자가 하네스 변경을 지시하면 원본 저장소(`~/.agent-harness/state.json`의 `repo_dir`)에서 수정한 뒤 아래 명령으로 브랜치·버전 증가·검증·PR/MR을 생성합니다.
  ```bash
  python3 scripts/propose.py --topic "<slug>" --title "<변경 요약>"
  ```
- **버전 상승 시 자동 동기화**: `SessionStart` / `UserPromptSubmit`에 등록된 `auto_sync.py`가 `origin/main`의 `VERSION` 상승을 감지하면 로컬이 `main` clean 상태일 때 자동으로 `git pull --ff-only` 후 `sync.py --apply --backup`을 실행합니다.
  - 즉시 수동 확인: `python3 ~/.agent-harness/hooks/auto_sync.py --force`

---

## 6. 롤백 방법

문제가 발생하면 백업 디렉터리에서 복원하거나, 지침 파일의 `BEGIN/END AGENT-HARNESS MANAGED` 블록만 제거하면 즉시 원복됩니다.
