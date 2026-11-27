# harness-not-for-you

Claude Code, OpenAI Codex, Gemini CLI / Antigravity, 그리고 T3 Code 워크플로우를 **하나의 단일 원본(SSOT)**으로 관리하는 개인용 에이전트 하네스 저장소입니다.

```bash
git clone https://github.com/leeh8911/harness-not-for-you.git
cd harness-not-for-you
```

> **설계 철학**: *지침은 극도로 얇게(thin), 반복 절차는 소수 정예 스킬로(on-demand), 절대 어기면 안 되는 경계는 훅으로(deterministic), 멀티 모델 교차 검증과 장기 루프만 T3 워크플로우로(durable).*

---

## 디렉터리 구조

```text
harness-not-for-you/
├── AGENTS.md                  # 에이전트용 저장소 계약 (CLAUDE.md / GEMINI.md가 참조)
├── SETUP.md                   # T3 / CLI 에이전트가 읽고 바로 세팅하는 단계별 런북
├── instructions/
│   ├── base.md                # 3사 공통 전역 지침 (~45줄)
│   └── overlays/              # 에이전트별 얇은 오버레이 (claude / codex / gemini)
├── skills/                    # 3사 공통 핵심 스킬 8종 (핵심 6 + 워크플로우 런처 2)
│   ├── design-gap-check/      # 설계 빈틈 탐색 + 근거 없는 제약 차단
│   ├── root-cause-debug/      # 가설 → 증거 → 근본 원인 → 실사용 경로 검증
│   ├── human-deliverable/     # 자연스러운 한국어 보고서 · 문서 · PPT 안전 편집
│   ├── decision-memory/       # 장기 세션 결정 · 금지사항 원장 (.agent/decisions.md)
│   ├── gitlab-mr-flow/        # GitLab MR 리뷰 코멘트 선확인 + CI trace 요약
│   ├── robot-field-ops/       # ROS2 / WSL / SSH / 배포망 / 실동작 검증 규약
│   ├── cross-review/          # 멀티 모델 블라인드 교차 검토 (Mode A / B)
│   └── autonomous-dev/        # 자율주행 TDD 멀티 모델 파이프라인 (Mode A / B)
├── hooks/
│   ├── core/                  # 결정론적 가드 3종 (secret / risky-ops / constraint-diff)
│   ├── manifests/             # 에이전트별 훅 매니페스트 원본
│   └── rtk-wrapper.sh         # 선택: RTK v1.2+ Never-Worse raw fallback 래퍼
├── mcp/
│   └── registry.json          # 최소 전역 MCP 정의 (Context7 / GitLab / Notion, 시크릿 없음)
├── plugins/
│   └── manifest.json          # 에이전트별 네이티브 플러그인 선언 목록
├── workflows/
│   ├── models.json            # T3 워크플로우 공통 모델 라우팅 정의 (SSOT)
│   ├── autonomous-dev.ts      # T3 Durable: 설계 → TDD → 독립 검증 → 수정 루프
│   ├── cross-review.ts        # T3 Durable: 멀티 모델 블라인드 교차 검토
│   └── root-cause-fix.ts      # T3 Durable: 대용량 로그 분석 → 수정 → 독립 검증
├── scripts/
│   ├── sync.py                # Windows / WSL 비파괴 동기화 CLI (--dry-run / --apply / --backup)
│   └── verify.py              # 스키마 · 시크릿 · 워크플로우 · 동기화 무결성 검증
└── tests/                     # 훅 및 동기화 스크립트 단위 테스트
```

---

## 빠른 시작

### 1) T3 Code 에이전트에게 바로 세팅 맡기기 (권장)
새 머신이나 WSL에서 이 저장소를 클론한 뒤, T3 Code(또는 Claude/Codex/Gemini CLI)에서 아래처럼 요청하면 됩니다.

> `이 저장소의 AGENTS.md와 SETUP.md를 읽고, 내 로컬 환경에 --dry-run으로 먼저 계획을 보여준 뒤 승인하면 세팅해줘.`

### 2) 터미널에서 직접 실행하기

```bash
# 1. 저장소 무결성 및 시크릿 누출 검사
python3 scripts/verify.py

# 2. 변경 계획 미리보기 (파일 수정 없음)
python3 scripts/sync.py --dry-run

# 3. 백업 생성 후 실제 적용 (Windows 또는 WSL 자동 감지)
python3 scripts/sync.py --apply --backup

# 특정 컴포넌트나 에이전트만 적용하고 싶을 때
python3 scripts/sync.py --apply --backup --only instructions,skills,workflows --agents claude,codex,antigravity,t3
```

Windows PowerShell에서 기본 `python` 명령이 Store 스텁으로 잡혀 있다면 로컬 Python 경로(예: `py -3` 또는 Codex 런타임 Python)로 실행하세요.

---

## 비파괴 동기화 원칙

- **전역 지침**: `<!-- BEGIN AGENT-HARNESS MANAGED -->` ~ `<!-- END AGENT-HARNESS MANAGED -->` 블록만 갱신합니다. 블록 밖의 로컬 커스텀 메모는 보존됩니다.
- **JSON / TOML 설정 (MCP · Hooks)**: 기존 OAuth, 프로젝트 설정, 런타임 상태 키를 건드리지 않고 관리 대상 서버·훅 항목만 병합합니다.
- **스킬**: `agent-harness`가 관리하는 스킬 디렉터리만 동기화하며, 에이전트 클라우드 동기화 폴더(`synced/`, `.system/`)는 절대 건드리지 않습니다.
- **시크릿 제로**: 토큰·비밀번호·사내 IP는 절대 저장소에 커밋하지 않고 환경변수 참조(`${VAR}`)만 사용합니다. 커밋 전 `python3 scripts/verify.py`로 확인하세요.
