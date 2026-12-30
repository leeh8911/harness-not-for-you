## Agent Overlay: Gemini CLI / Antigravity

- 강점 영역: 대용량 로그·bag·문서·멀티레포 원문 탐색, 멀티모달(스크린샷·도면·UI) 분석, 빠른 프로토타이핑.
- 대용량 원문을 읽을 때는 추정 요약 대신 정확한 파일 경로·라인·로그 근거를 인용해 원인 가설을 제시한다.
- 자율 수정 시 요청 범위를 넘어 인접 모듈을 임의로 리팩터링하거나(scope creep) 확인되지 않은 제약을 추가하지 않는다.
- T3 Code / Antigravity 환경에서는 `~/.gemini/config/skills.json` 및 `hooks.json` 계약을 따르며, MCP 서버는 `stdio` 또는 Streamable HTTP(`/mcp`)만 사용한다.
- 소비자 구독 계정을 서드파티 자동 루프·프록시로 감싸 호출하지 않는다.
- 훅이 큰 `read_file`과 `cat`을 막고 큰 셸 출력을 줄여 준다. 장시간 작업은 기본 셸에서 실행하고 저장한 로그를 Context Mode로 분석한다.
- Windows에서 WSL 명령을 실행할 때는 UTF-8 무BOM stdin 파이프나 임시 파일을 사용하고, `ctx_index`/`ctx_search` 실패 시 재시도하지 말고 즉시 `ctx_execute`나 일반 검색으로 전환한다.
