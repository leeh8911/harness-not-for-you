# harness-not-for-you

Claude Code, OpenAI Codex, Gemini CLI / Antigravity, 그리고 T3 Code 워크플로우를 **하나의 단일 원본(SSOT)**으로 관리하는 개인용 에이전트 하네스 저장소입니다.

```bash
git clone https://github.com/leeh8911/harness-not-for-you.git
cd harness-not-for-you
```

> **설계 철학**: *지침은 극도로 얇게(thin), 반복 절차는 소수 정예 스킬로(on-demand), 절대 어기면 안 되는 경계는 훅으로(deterministic), 멀티 모델 교차 검증과 장기 루프만 T3 워크플로우로(durable).*

T3에서 GPT-6.3 Astra를 직접 위임할 때 일반 작업은 `medium`, 복잡한 구현·분석과 설계는 `high`로 시작합니다. 분류·정리와 일반 진단, 대량 로그 분석은 Neon이, 일반 구현은 Sonnet이 맡습니다. [Astra 운영 및 평가 가이드](docs/astra-6.3.md)에서 로봇 작업과 높은 강도의 선택 기준, 승인 절차, 실행 기록 분석 방법을 확인할 수 있습니다.

---

## 디렉터리 구조

```text
harness-not-for-you/
├── AGENTS.md                  # 에이전트용 저장소 계약 (CLAUDE.md / GEMINI.md가 참조)
├── SETUP.md                   # T3 / CLI 에이전트가 읽고 바로 세팅하는 단계별 런북
├── instructions/
│   ├── base.md                # 3사 공통 전역 지침 (~60줄, 토큰 예산 관리)
│   └── overlays/              # 에이전트별 얇은 오버레이 (claude / codex / gemini)
├── skills/                    # 에이전트 간에 공유하는 스킬과 워크플로우 런처 (13종)
│   ├── interview-me/          # Addy Osmani의 설계 전 의도 인터뷰 (MIT)
│   ├── fluent-korean/         # 의미가 명확한 완결된 한국어 문장 작성 기준 (MIT upstream 포함)
│   ├── design-gap-check/      # 설계 빈틈 탐색 + 근거 없는 제약 차단
│   ├── root-cause-debug/      # 가설 → 증거 → 근본 원인 → 실사용 경로 검증
│   ├── human-deliverable/     # 자연스러운 한국어 보고서 · 문서 · PPT 안전 편집
│   ├── decision-memory/       # 장기 세션 결정 · 금지사항 원장 (.agent/decisions.md)
│   ├── gitlab-mr-flow/        # GitLab MR 리뷰 코멘트 선확인 + CI trace 요약 + 정량 보고
│   ├── robot-field-ops/       # ROS2 / WSL / SSH / 배포망 / 실동작 검증 규약
│   ├── storage-policy/        # 대용량 데이터 외부 저장 · 계층형 이력 보존 · VHDX/worktree 관리
│   ├── cross-review/          # 멀티 모델 블라인드 · 적대적 교차 검토 (Mode A / B)
│   ├── autonomous-dev/        # 개발 프로세스 (대화형·계층 검증·T3 워크플로우)
│   ├── evidence-audit/        # 보고 전용 코드베이스 슬롭 · 성능 · 비용 · CI · 테스트 감사
│   └── harness-eval/          # 로컬 이력 익명화 Eval · 격리 튜닝 · 규칙 자가 퇴출(Self-Pruning)
├── hooks/
│   ├── core/                  # 결정론적 가드 · 자동 동기화 · 스토리지 조언 · Context Mode 브리지
│   ├── manifests/             # 에이전트별 훅 매니페스트 원본
│   └── rtk-wrapper.sh         # 선택: RTK v1.2+ Never-Worse raw fallback 래퍼
├── mcp/
│   └── registry.json          # 최소 전역 MCP 정의 (Context7 / GitLab / Notion / opt-in context-mode)
├── plugins/
│   └── manifest.json          # 에이전트별 네이티브 플러그인 선언 목록
├── workflows/
│   ├── models.json            # T3 워크플로우 공통 모델 라우팅 정의 (프런티어 + 경량 티어 SSOT)
│   ├── autonomous-dev.ts      # 개발 프로세스 (트리아지·의도 확인 → 설계 → TDD → 독립 검증 → 수정 루프)
│   ├── cross-review.ts        # T3 Durable: 멀티 모델 블라인드 교차 검토
│   ├── perf-verify-loop.ts    # T3 Durable: 동결 정책 기반 성능 문제 검증 루프
│   └── root-cause-fix.ts      # T3 Durable: 대용량 로그 분석 → 수정 → 독립 검증
├── scripts/
│   ├── bootstrap.py           # Git 주소 기반 원샷 부트스트랩
│   ├── sync.py                # Windows / WSL 비파괴 동기화 CLI (--dry-run / --apply / --backup)
│   ├── paired_sync.py         # Windows ↔ 다중 WSL 배포판 쌍 동기화 (peer_distro / 자동 탐색)
│   ├── optional_mcp.py        # opt-in MCP 관리 · 통계 · Codex 훅 신뢰 검증
│   ├── propose.py             # 브랜치 · VERSION 증가 · verify + Python + Node 테스트 · PR/MR 생성
│   ├── tdd_evidence.py        # TDD RED/GREEN/정적 검사 증거 수집기
│   ├── workflow_metrics.py    # T3 실행 기록에서 평가용 수치와 분류만 추출
│   ├── history_mine.py        # 로컬 에이전트 이력 읽기 전용 익명화 집계기
│   └── verify.py              # 스키마 · 시크릿 · 워크플로우 · 동기화 · 신뢰·보존 무결성 검증
└── tests/                     # 훅, 동기화, 워크플로우 회귀 테스트 및 익명화 Eval 시드(tests/evals/)
```

`autonomous-dev`는 목적이나 완료 조건이 불분명하면 설계 전에 한 번에 한 가지를 묻습니다. 의도를 확인한 뒤에는 확정본을 Markdown으로 저장하거나 새 설계 스레드로 전달할 수 있습니다. 인터뷰와 세 워크플로우의 모델 선택은 `node --test tests/*.test.mjs`로 검증할 수 있습니다. [동봉한 interview-me 원본](https://github.com/addyosmani/agent-skills/blob/57d90c8b288b6d87787e6451f24af6e095ef4488/skills/interview-me/SKILL.md)

---

## 핵심 라이프사이클 3가지

### 1) Git 주소만으로 즉시 로컬 하네스 세팅
새 PC, WSL, 또는 T3 Code에서 에이전트에게 저장소 주소만 알려주면 됩니다.

> `https://github.com/leeh8911/harness-not-for-you.git 읽고 내 로컬 에이전트 하네스로 세팅해줘.`

또는 터미널 원샷 명령:

```bash
git clone https://github.com/leeh8911/harness-not-for-you.git ~/.harness-not-for-you
python3 ~/.harness-not-for-you/scripts/sync.py --dry-run
python3 ~/.harness-not-for-you/scripts/sync.py --apply --backup
```

### 2) 로컬 수정 → 즉시 브랜치 + `VERSION` 증가 + PR/MR 공유
`main`에 직접 커밋하지 않고, 수정 후 한 줄로 검증·버전 증가·브랜치 푸시·PR/MR 생성을 끝냅니다.

```bash
python3 scripts/propose.py --topic "add-guard" --title "Add new safety rule"
```
- `harness/<topic>-YYYYMMDD-HHMM` 브랜치 생성 → `VERSION` 자동 증가(`--bump patch|minor|major|none`)
- `scripts/verify.py` + 전체 단위 테스트 통과 시에만 커밋·푸시
- `gh` / `glab` CLI가 있으면 PR/MR 자동 생성, 없으면 원클릭 비교/PR 링크 출력

### 3) `VERSION` 상승 시 사용 과정에서 자동 동기화
- 설치 시 `SessionStart`(Claude·Antigravity·Gemini) / `UserPromptSubmit`(Codex) 훅에 `hooks/core/auto_sync.py`가 자동 등록됩니다.
- 기본 5분 간격으로 `origin/main`의 `VERSION`을 확인합니다. 버전이 오르면 Windows와 로컬 WSL 배포판(기본 `Ubuntu-22.04` 우선, `peer_distro` · `HARNESS_WSL_DISTRO` · 설치된 WSL 배포판 자동 탐색 지원) 중 어느 쪽에서 시작해도 두 설치본에 같은 커밋을 적용하고 실제 파일을 검증합니다. 두 저장소가 모두 변경 사항 없는 `main`이어야 합니다.
- [한 번에 업데이트하는 방법](SETUP.md#한-번에-업데이트하기)에 따라 한쪽에서만 `auto_sync.py --force`를 실행하면 현재 버전도 다시 검사하고 복구합니다. 훅은 실패를 알려도 세션을 막지 않으며 직접 실행한 명령은 실패하면 0이 아닌 종료 코드를 반환합니다.

### 특정 컴포넌트 / 에이전트만 적용하기

```bash
python3 scripts/verify.py
python3 scripts/sync.py --apply --backup --only instructions,skills,workflows --agents claude,codex,antigravity,t3
```

Windows PowerShell에서 기본 `python` 명령이 Store 스텁으로 잡혀 있다면 `py -3` 또는 로컬 Python 3.11+ 실행 경로로 실행하세요.

---

## 비파괴 동기화 원칙

- **전역 지침**: `<!-- BEGIN AGENT-HARNESS MANAGED -->` ~ `<!-- END AGENT-HARNESS MANAGED -->` 블록만 갱신합니다. 블록 밖의 로컬 커스텀 메모는 보존됩니다.
- **JSON / TOML 설정 (MCP · Hooks)**: 기존 OAuth, 프로젝트 설정, 런타임 상태 키를 건드리지 않고 관리 대상 서버·훅 항목만 병합합니다.
- **스킬**: `agent-harness`가 관리하는 스킬 디렉터리만 동기화하며, 에이전트 클라우드 동기화 폴더(`synced/`, `.system/`)는 절대 건드리지 않습니다.
- **시크릿 제로**: 토큰·비밀번호·사내 IP는 절대 저장소에 커밋하지 않고 환경변수 참조(`${VAR}`)만 사용합니다. 커밋 전 `python3 scripts/verify.py`로 확인하세요.
