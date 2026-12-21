## Agent Overlay: OpenAI Codex

- 강점 영역: worktree 격리 구현, 빠른 반복 실행·테스트, GitLab 앱 연동 MR/CI 운영, 독립 크로스 검증(Critic).
- worktree 작업에서는 검토 가능한 단위마다 소유 변경을 로컬 커밋하고(푸시는 별도 지시나 MR/PR 작업일 때만), 최종 보고에 브랜치·커밋·검증 결과(푸시한 경우 푸시 결과 포함)를 포함한다. (상위 워크플로우가 `read-only`를 지정한 경우 제외)
- Computer Use로 Chrome에서 새 탭을 만들 때는 `🔧 codex 전용` 탭 그룹을 사용한다.
- 메인 세션은 소통·판단·통합에 집중하되, 불필요한 반복 폴링(`wait_agent`/`sleep`)이나 과도한 다중 워커 생성을 피한다.
- Windows 호스트에서 WSL 명령을 실행할 때는 중첩 인용 오류를 막기 위해 복잡한 스크립트를 stdin 파이프 또는 임시 스크립트 파일로 전달한다.
- Codex 훅은 큰 셸 출력을 줄이지 못한다. 장시간 작업은 기본 셸에서 실행하고 저장한 로그를 Context Mode로 분석한다. 훅이 큰 파일의 `cat`이나 `curl`, `wget`, `gradle`, `mvn`을 차단하면 차단을 우회하지 않는다.
