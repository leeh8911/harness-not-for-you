const { workflow, agent, ask, title, tags, stop } = T3;

/* @models-start */
const MODELS = {
  codexSol: {
    instanceId: "codex",
    model: "gpt-6.2-sol",
    options: [{ id: "reasoningEffort", value: "medium" }],
  },
  codexAstra: {
    instanceId: "codex",
    model: "gpt-6.3-astra",
    options: [{ id: "reasoningEffort", value: "medium" }],
  },
  claudeOpus: {
    instanceId: "claudeAgent",
    model: "claude-opus-5-5",
    options: [{ id: "effort", value: "high" }],
  },
  claudeSonnet: {
    instanceId: "claudeAgent",
    model: "claude-sonnet-5-5",
    options: [{ id: "effort", value: "high" }],
  },
  geminiNeon: {
    instanceId: "antigravity",
    model: "gemini-4-neon",
    options: [{ id: "thought_level", value: "high" }],
  },
};
/* @models-end */

// T3 journals step names, times and structured results, even for interrupted runs.
function route(stage: string, model: typeof MODELS.codexAstra) {
  const effort = model.options.find(o => ["reasoningEffort", "effort", "thought_level"].includes(o.id));
  return `${stage}/${model.model}/${effort?.value ?? "default"}`;
}

const Difficulty = Schema.Literals(["standard", "complex", "hard", "exceptional", "long-horizon"]);
const AstraEffort = Schema.Literals(["low", "medium", "high", "xhigh", "max", "ultra", "persistent"]);

// A higher effort is a decision for this task, never a consequence of a retry.
const EffortInputs = {
  astraEffort: Schema.optional(AstraEffort),
  astraReason: Schema.optional(Schema.NonEmptyString),
  astraApproved: Schema.optional(Schema.Boolean),
  offlineCheck: Schema.optional(Schema.NonEmptyString),
  completionCriteria: Schema.optional(Schema.NonEmptyString),
};

function effortProblem(payload: typeof Payload.Type) {
  const effort = payload.astraEffort;
  if (!effort || ["low", "medium", "high"].includes(effort)) return;
  if (!payload.astraReason?.trim()) return "xhigh 이상을 선택한 구체적인 이유를 astraReason에 적어 주세요.";
  if (effort !== "xhigh" && !payload.astraApproved) return "사용자가 요청하거나 승인한 경우에만 astraApproved를 지정하세요.";
  if (effort === "persistent" && (payload.difficulty !== "long-horizon" ||
      !payload.offlineCheck?.trim() || !payload.completionCriteria?.trim())) {
    return "persistent에는 장기 과제 지정과 스스로 반복할 수 있는 오프라인 검사, 완료 조건이 필요합니다.";
  }
}

function selectAstra(difficulty: typeof Difficulty.Type, highRisk: boolean, override?: typeof AstraEffort.Type) {
  const base = MODELS.codexAstra;
  const effort = override ?? (highRisk || difficulty !== "standard" ? "high"
    : base.options.find(o => o.id === "reasoningEffort")!.value);
  const model = { ...base, options: base.options.map(o => o.id === "reasoningEffort" ? { ...o, value: effort } : o) };
  return { model, effort, label: `GPT-6.3 Astra (${effort})` };
}

function effortBrief(payload: typeof Payload.Type) {
  const reason = payload.astraReason ? `\n추론 강도를 선택한 이유를 한 줄로 알리세요. 근거는 ${payload.astraReason}입니다.\n` : "";
  return reason + (payload.astraEffort === "persistent"
    ? `오프라인에서만 반복하세요. 검사 방법은 ${payload.offlineCheck}입니다. 완료 조건은 ${payload.completionCriteria}입니다.\n` : "");
}

const RiskLevel = Schema.Literals(["standard", "high-risk"]);
const ScopeLevel = Schema.Literals(["local", "cross-module"]);
const SpecClarity = Schema.Literals(["clear", "ambiguous"]);
const PlannerChoice = Schema.Literals(["auto", "codexSol", "codexAstra", "claudeOpus", "geminiNeon"]);
const DesignReviewChoice = Schema.Literals(["auto", "claude", "gemini", "both"]);

const Payload = Schema.Struct({
  difficulty: Schema.optional(Difficulty),
  ...EffortInputs,
  project: Schema.String,
  task: Schema.String,
  testCommand: Schema.optional(Schema.String),
  context: Schema.optional(Schema.String),
  riskLevel: Schema.optional(RiskLevel),
  scope: Schema.optional(ScopeLevel),
  specClarity: Schema.optional(SpecClarity),
  planner: Schema.optional(PlannerChoice),
  designReview: Schema.optional(DesignReviewChoice),
  autoApprovePlan: Schema.optional(Schema.Boolean),
  maxFixRounds: Schema.optional(Schema.Number),
});

const TriageResult = Schema.Struct({
  difficulty: Schema.optional(Difficulty),
  intentQuestion: Schema.optional(Schema.NullOr(Schema.NonEmptyString)),
  riskLevel: RiskLevel,
  riskReasons: Schema.Array(Schema.String),
  scope: ScopeLevel,
  scopeReasons: Schema.Array(Schema.String),
  specClarity: SpecClarity,
  introducesNewRestriction: Schema.Boolean,
  simpleTuningOrCleanup: Schema.Boolean,
  detectedTestCommand: Schema.String,
  relevantFiles: Schema.Array(Schema.String),
  missingConstraints: Schema.Array(Schema.String),
  summary: Schema.String,
});

const InterviewTurn = Schema.Struct({
  kind: Schema.Literals(["question", "statement"]),
  text: Schema.NonEmptyString,
});

const DecisionRecord = Schema.Struct({
  topic: Schema.String,
  disposition: Schema.Literals([
    "explicit",
    "evidence-supported",
    "inferred",
    "unknown",
    "answered",
    "user-deferred",
  ]),
  evidence: Schema.String,
  competingInterpretations: Schema.Array(Schema.String),
  effectOnOutcome: Schema.String,
  dependentWork: Schema.String,
});

const NewlyStoppedCase = Schema.Struct({
  previouslySupportedInput: Schema.String,
  firstChangingCondition: Schema.String,
  owner: Schema.String,
  userVisibleEffect: Schema.String,
  basis: Schema.String,
});

const BlockingQuestion = Schema.Struct({
  revisesIntent: Schema.optional(Schema.Boolean),
  id: Schema.String,
  question: Schema.String,
  affectedPath: Schema.String,
  alternatives: Schema.Array(Schema.String),
  recommended: Schema.NullOr(Schema.String),
  tradeoff: Schema.String,
});

const VerificationScenario = Schema.Struct({
  id: Schema.String,
  title: Schema.String,
  category: Schema.Literals(["unit", "integration", "edge-case", "safety"]),
  preconditions: Schema.String,
  action: Schema.String,
  expectedOutcome: Schema.String,
});

const TddUnit = Schema.Struct({
  id: Schema.String,
  title: Schema.String,
  scenarioIds: Schema.Array(Schema.String),
  testFiles: Schema.Array(Schema.String),
  redTestCases: Schema.Array(Schema.String),
  targetFiles: Schema.Array(Schema.String),
  implementationNotes: Schema.String,
  refactorGoals: Schema.Array(Schema.String),
});

const FinalPlan = Schema.Struct({
  summary: Schema.String,
  architectureDecisions: Schema.String,
  testCommand: Schema.String,
  unitTestStrategy: Schema.String,
  decisionRecords: Schema.Array(DecisionRecord),
  newlyStoppedCases: Schema.Array(NewlyStoppedCase),
  assumptions: Schema.Array(Schema.String),
  blockingQuestions: Schema.Array(BlockingQuestion),
  outOfScopeFollowUps: Schema.Array(Schema.String),
  verificationScenarios: Schema.Array(VerificationScenario),
  tddUnits: Schema.Array(TddUnit),
  definitionOfDone: Schema.Array(Schema.String),
});

const IntentGapAudit = Schema.Struct({
  evaluator: Schema.String,
  newlyStoppedCases: Schema.Array(NewlyStoppedCase),
  unverifiedValues: Schema.Array(Schema.String),
  preserveOrOmitWithoutAsking: Schema.Array(Schema.String),
  verifyFromEvidence: Schema.Array(Schema.String),
  blockingQuestions: Schema.Array(BlockingQuestion),
  summary: Schema.String,
});

const TddPhaseResult = Schema.Struct({
  phase: Schema.Literals(["red", "green", "refactor"]),
  testCommand: Schema.String,
  testFiles: Schema.Array(Schema.String),
  changedFiles: Schema.Array(Schema.String),
  passedTests: Schema.Number,
  failedTests: Schema.Number,
  summary: Schema.String,
  testOutputSnippet: Schema.String,
});

const Finding = Schema.Struct({
  severity: Schema.Literals(["blocker", "major", "minor"]),
  location: Schema.String,
  scenarioId: Schema.NullOr(Schema.String),
  description: Schema.String,
  suggestedFix: Schema.String,
});

const VerificationReport = Schema.Struct({
  reviewer: Schema.String,
  passed: Schema.Boolean,
  unitTestsPassed: Schema.Boolean,
  testCommand: Schema.String,
  scenariosVerified: Schema.Array(Schema.String),
  scenariosMissingOrFailed: Schema.Array(Schema.String),
  findings: Schema.Array(Finding),
  summary: Schema.String,
});

const WorkflowResult = Schema.Struct({
  status: Schema.Literals(["verified", "accepted-with-findings"]),
  riskLevel: RiskLevel,
  scope: ScopeLevel,
  specClarity: SpecClarity,
  routingSummary: Schema.String,
  roundsUsed: Schema.Number,
  planSummary: Schema.String,
  assumptions: Schema.Array(Schema.String),
  deferredUncertainties: Schema.Array(Schema.String),
  outOfScopeFollowUps: Schema.Array(Schema.String),
  testCommand: Schema.String,
  testFiles: Schema.Array(Schema.String),
  changedFiles: Schema.Array(Schema.String),
  verificationSummaries: Schema.Array(Schema.String),
});

type BlockingQuestionValue = {
  revisesIntent?: boolean;
  id: string;
  question: string;
  affectedPath: string;
  alternatives: ReadonlyArray<string>;
  recommended: string | null;
  tradeoff: string;
};

type NewlyStoppedCaseValue = {
  previouslySupportedInput: string;
  firstChangingCondition: string;
  owner: string;
  userVisibleEffect: string;
  basis: string;
};

type FinalPlanValue = {
  summary: string;
  architectureDecisions: string;
  testCommand: string;
  unitTestStrategy: string;
  decisionRecords: ReadonlyArray<{
    topic: string;
    disposition: "explicit" | "evidence-supported" | "inferred" | "unknown" | "answered" | "user-deferred";
    evidence: string;
    competingInterpretations: ReadonlyArray<string>;
    effectOnOutcome: string;
    dependentWork: string;
  }>;
  newlyStoppedCases: ReadonlyArray<NewlyStoppedCaseValue>;
  assumptions: ReadonlyArray<string>;
  blockingQuestions: ReadonlyArray<BlockingQuestionValue>;
  outOfScopeFollowUps: ReadonlyArray<string>;
  verificationScenarios: ReadonlyArray<{
    id: string;
    title: string;
    category: "unit" | "integration" | "edge-case" | "safety";
    preconditions: string;
    action: string;
    expectedOutcome: string;
  }>;
  tddUnits: ReadonlyArray<{
    id: string;
    title: string;
    scenarioIds: ReadonlyArray<string>;
    testFiles: ReadonlyArray<string>;
    redTestCases: ReadonlyArray<string>;
    targetFiles: ReadonlyArray<string>;
    implementationNotes: string;
    refactorGoals: ReadonlyArray<string>;
  }>;
  definitionOfDone: ReadonlyArray<string>;
};

type IntentGapAuditValue = {
  evaluator: string;
  newlyStoppedCases: ReadonlyArray<NewlyStoppedCaseValue>;
  unverifiedValues: ReadonlyArray<string>;
  preserveOrOmitWithoutAsking: ReadonlyArray<string>;
  verifyFromEvidence: ReadonlyArray<string>;
  blockingQuestions: ReadonlyArray<BlockingQuestionValue>;
  summary: string;
};

type VerificationReportValue = {
  reviewer: string;
  passed: boolean;
  unitTestsPassed: boolean;
  testCommand: string;
  scenariosVerified: ReadonlyArray<string>;
  scenariosMissingOrFailed: ReadonlyArray<string>;
  findings: ReadonlyArray<{
    severity: "blocker" | "major" | "minor";
    location: string;
    scenarioId: string | null;
    description: string;
    suggestedFix: string;
  }>;
  summary: string;
};

function formatScenarios(scenarios: FinalPlanValue["verificationScenarios"]): string {
  return scenarios
    .map(
      (s) =>
        `- [${s.id}] (${s.category}) ${s.title}\n  - 사전 조건: ${s.preconditions}\n  - 동작/입력: ${s.action}\n  - 기대 결과: ${s.expectedOutcome}`,
    )
    .join("\n");
}

function formatTddUnits(units: FinalPlanValue["tddUnits"]): string {
  return units
    .map(
      (u) =>
        `### ${u.id}: ${u.title}\n` +
        `- 연결 시나리오: ${u.scenarioIds.join(", ")}\n` +
        `- 테스트 파일: ${u.testFiles.join(", ")}\n` +
        `- RED 단위 테스트 케이스:\n${u.redTestCases.map((c) => `  - ${c}`).join("\n")}\n` +
        `- 구현 대상 파일: ${u.targetFiles.join(", ")}\n` +
        `- 구현 포인트: ${u.implementationNotes}\n` +
        `- 리팩토링 목표: ${u.refactorGoals.join("; ")}`,
    )
    .join("\n\n");
}

function formatBlockingQuestions(questions: ReadonlyArray<BlockingQuestionValue>): string {
  return questions
    .map(
      (q, i) =>
        `${i + 1}. [${q.id}] ${q.question}\n` +
        `   - 영향 경로: ${q.affectedPath}\n` +
        `   - 대안: ${q.alternatives.join(" / ")}\n` +
        `   - 권장안: ${q.recommended ?? "없음 (사용자 결정 필요)"}\n` +
        `   - 트레이드오프: ${q.tradeoff}`,
    )
    .join("\n");
}

function formatNewlyStopped(cases: ReadonlyArray<NewlyStoppedCaseValue>): string {
  if (cases.length === 0) return "- 없음";
  return cases
    .map(
      (c) =>
        `- 기존 동작 입력: ${c.previouslySupportedInput}\n` +
        `  - 첫 변경 조건: ${c.firstChangingCondition} (소유자: ${c.owner})\n` +
        `  - 사용자 가시 영향: ${c.userVisibleEffect}\n` +
        `  - 근거: ${c.basis}`,
    )
    .join("\n");
}

function mergeBlockingQuestions(
  primary: ReadonlyArray<BlockingQuestionValue>,
  secondary: ReadonlyArray<BlockingQuestionValue>,
): Array<BlockingQuestionValue> {
  const merged = new Map<string, BlockingQuestionValue>();
  for (const q of [...primary, ...secondary]) {
    const key = q.question.trim().toLowerCase();
    if (!merged.has(key) || q.revisesIntent) merged.set(key, q);
  }
  return [...merged.values()];
}

function formatFindings(report: VerificationReportValue): string {
  const lines = [
    `### ${report.reviewer} 검증 결과 (passed=${report.passed}, unitTestsPassed=${report.unitTestsPassed})`,
    `요약: ${report.summary}`,
  ];
  if (report.scenariosMissingOrFailed.length > 0) {
    lines.push(`누락/실패 시나리오: ${report.scenariosMissingOrFailed.join(", ")}`);
  }
  if (report.findings.length === 0) {
    lines.push("- 지적 사항 없음");
  } else {
    for (const f of report.findings) {
      const sc = f.scenarioId ? ` [${f.scenarioId}]` : "";
      lines.push(`- [${f.severity}]${sc} ${f.location}: ${f.description} -> 제안: ${f.suggestedFix}`);
    }
  }
  return lines.join("\n");
}

function hasBlockingIssues(report: VerificationReportValue): boolean {
  if (!report.passed || !report.unitTestsPassed) return true;
  return report.findings.some((f) => f.severity === "blocker");
}

const runDevelopmentPass = Effect.fn(
  function* (payload: typeof Payload.Type, requirements: string, reopening: string, pass: number) {
    if (pass > 0 && payload.astraEffort && ["xhigh", "max", "ultra", "persistent"].includes(payload.astraEffort)) {
      // A new goal needs a fresh decision on expensive work.
      payload = { ...payload, astraEffort: undefined, astraReason: undefined, astraApproved: false };
    }
    const stepKey = (name: string) => pass === 0 ? name : `intent-revision-${pass}-${name}`;
    const maxFixRounds = Math.max(0, Math.min(payload.maxFixRounds ?? 2, 5));
    const testCmdHint = payload.testCommand
      ? `\n지정된 단위 테스트 명령어: \`${payload.testCommand}\``
      : "\n단위 테스트 명령어가 지정되지 않았으므로 저장소의 기존 테스트 프레임워크와 실행 명령어를 파악해 제시하세요.";

    // =========================================================================
    // STAGE 0: 트리아지 & 작업 프로파일 분류 (GPT-6.2-Sol, 읽기 전용)
    // =========================================================================
    const classify = (step: string, brief: string) => agent(route(step, MODELS.codexSol), {
      project: payload.project,
      model: MODELS.codexSol,
      workspace: { type: "root" },
      runtimeMode: "full-access",
      title: "0. 트리아지 및 작업 분류 (GPT-6.2-Sol)",
      timeout: "15 minutes",
      returns: TriageResult,
      brief:
        `저장소와 아래 요구사항을 빠르게 파악해 작업 프로파일을 분류하세요.\n` +
        `**중요: 읽기 전용입니다. 어떤 파일도 수정하지 마세요.**\n\n` +
        `요구사항:\n${brief}${testCmdHint}\n\n` +
        `interview-me 스킬의 적용 기준을 확인하세요. 사용자가 지정한 의도 문서가 있으면 읽으세요. 자료에서 확인할 수 있는 사실은 직접 조사하세요. ` +
        `WHY나 관찰 가능한 완료 조건이 빠졌거나, 서로 다른 해석에 따라 첫 설계가 달라지면 intentQuestion에 첫 질문 하나와 근거 있는 추측을 적으세요. ` +
        `사용자가 인터뷰를 요청했다면 먼저 질문하세요. 명백한 단순 변경이나 이미 충분한 요청이면 null을 반환하세요. 아직 설계하지 말고 직접 사용자에게 묻지도 마세요. 워크플로우가 질문을 전달합니다.\n\n` +
        `분류 기준:\n` +
        `1. riskLevel ("standard" | "high-risk"):\n` +
        `   - 기본값은 "standard"입니다. 인지·판단·제어·측위 모듈이라도 일상 기능 개발·알고리즘 개선·리팩토링·단순 상수/파라미터/threshold 수치 튜닝은 모두 "standard"로 분류하세요.\n` +
        `   - 아래 4가지 안전 경계(Safety Barrier) 로직 자체를 변경할 때만 "high-risk"로 분류하세요:\n` +
        `     (a) E-stop / MRM / 워치독의 발동·해제 로직 구조 변경, 또는 충돌 검사·안전 리미터의 우회/비활성화/제거 (단순 threshold·파라미터 숫자 튜닝 제외)\n` +
        `     (b) Manual ↔ Auto ↔ Pause/Resume ↔ Fault 등 최상위 주행 모드 상태 머신 전이 조건·경로 변경\n` +
        `     (c) 센서 결측/지연/오류 시 정지 vs 주행 유지 같은 Fail-safe 대응 정책 자체의 변경\n` +
        `     (d) 액추에이터/CAN 최종 제어 명령의 부호·단위·좌표계 변환 로직 변경\n` +
        `2. scope ("local" | "cross-module"):\n` +
        `   - 아래 중 하나라도 해당하면 "cross-module", 아니면 "local":\n` +
        `     (a) 2개 이상의 독립 패키지/노드/서비스를 수정해야 함\n` +
        `     (b) 공용 계약(.msg/.srv/.action, Protobuf/IDL, 토픽 스키마, 공용 헤더/API, 공통 이벤트)을 변경함\n` +
        `     (c) 출력 포맷/좌표계/주기 변경으로 하위 구독 모듈 여러 곳을 함께 맞춰야 함\n` +
        `     (d) 설계를 위해 3개 이상 모듈의 내부 구현을 교차 참조하거나 수정 파일이 대략 5개 이상임\n` +
        `3. specClarity ("clear" | "ambiguous"):\n` +
        `   - 입출력·기대 동작·예외 기준이 구체적이면 "clear", 해석이 여러 갈래로 갈리거나 ODD·예외·고장 시나리오를 먼저 정의해야 하면 "ambiguous".\n` +
        `4. introducesNewRestriction (boolean):\n` +
        `   - 새로운 거부(rejection), 정지, 취소, 또는 더 엄격한 기본값/제한을 추가·활성화할 가능성이 있으면 true.\n` +
        `5. simpleTuningOrCleanup (boolean):\n` +
        `   - 새로운 제어·상태 머신 로직 없이 파라미터/상수 정리, 단순 수치 튜닝, 단순 코드 정리 수준이면 true.\n` +
        `6. difficulty: 명확한 단일 변경은 standard, 모듈 간 계약 변경이나 여러 가설을 대조할 때는 complex입니다. ` +
        `한 문제를 깊이 파고들어야 하면 hard, 여러 독립 가설이나 계약을 병렬로 검증해야 하는 최고난도 작업은 exceptional, 명확한 성공 기준을 두고 장시간 실험과 재검증을 반복해야만 하면 long-horizon을 선택하세요. 프로젝트명은 판단 근거가 아닙니다. 로봇 조회는 standard, 동작 구현은 complex로 분류하고 실기기 주행이나 배포는 별도 승인을 받으세요.`,
    });

    const triageInput = reopening
      ? `${requirements}\n\n사용자가 상위 결정을 다시 논의하기로 했습니다. 아래 내용은 아직 합의하지 않은 제안입니다. 첫 질문을 작성하세요.\n${reopening}`
      : requirements;
    let triage = yield* classify(stepKey("triage-sol"), triageInput);
    const firstQuestion = triage.value.intentQuestion ?? (reopening
      ? `기존 목적과 완료 조건 중 어느 부분을 수정해야 할까요?\n재논의 사유: ${reopening}`
      : null);
    if (firstQuestion) {
      let turn: { kind: "question" | "statement"; text: string } = {
        kind: "question", text: firstQuestion,
      };
      for (let round = 0; ; round++) {
        const question = turn.kind === "question";
        const reply = yield* ask(stepKey(`intent-interview-${round}`), {
          kind: "intent_interview",
          title: question ? turn.text : "이 의도대로 설계를 시작할까요?",
          choices: question
            ? [{ value: "answer", description: "답하거나 추측을 바로잡습니다.", requireReason: true }, "stop"]
            : [
                { value: "confirm-and-design", description: "이 내용을 확정하고 새 설계 스레드로 넘깁니다." },
                { value: "save-and-finish", description: "내용을 확정하고 지정한 프로젝트 상대 경로에 저장한 뒤 마칩니다.", requireReason: true },
                { value: "revise", description: "고칠 내용이나 아직 논의하지 않은 선택을 적습니다.", requireReason: true },
                "stop",
              ],
          data: question ? {} : { intentMarkdown: turn.text },
          timeout: "3 days",
        });
        if (Option.isNone(reply) || reply.value.choice === "stop") {
          return yield* stop("사용자 의도를 확정하기 전에 인터뷰가 종료되었습니다.");
        }
        if (reply.value.choice === "confirm-and-design") {
          requirements = turn.text;
          break;
        }
        if (reply.value.choice === "save-and-finish") {
          const saved = yield* agent(route(stepKey("save-confirmed-intent"), MODELS.codexSol), {
            project: payload.project, model: MODELS.codexSol, workspace: { type: "root" },
            title: "확정한 의도 문서 저장", timeout: "15 minutes",
            returns: Schema.Struct({ path: Schema.NonEmptyString }),
            brief: `사용자가 지정한 프로젝트 내 경로에 아래 Markdown을 그대로 저장하고 다시 읽어 내용이 같은지 확인하세요. ` +
              `내용이 같으면 기존 파일을 재사용하세요. 내용이 다르면 원본을 보존하고 같은 폴더에 새 이름을 사용하세요. 실제 저장한 경로를 반환하세요.\n` +
              `요청 경로: ${reply.value.reason}\n\n${turn.text}`,
          });
          return { status: "intent-confirmed" as const, intentPath: saved.value.path, intentMarkdown: turn.text };
        }
        const next = yield* agent(route(stepKey(`interview-turn-${round}`), MODELS.codexSol), {
          thread: triage.thread, timeout: "15 minutes", returns: InterviewTurn,
          brief: `interview-me 스킬을 읽고 적용하세요. 사용자는 T3 질문 창에서 응답합니다. 파일을 수정하거나 설계하지 마세요.\n` +
            `직전 ${question ? "질문" : "의도 요약"}:\n${turn.text}\n사용자 답변:\n${reply.value.reason}\n\n` +
            `의도가 불분명하면 kind=question으로 다음 질문 하나와 추측의 근거를 반환하세요. ` +
            `설계 선택이 문제라면 현재 동작, 관찰한 사실, 예상한 문제와 대안별 결과를 바탕으로 질문하세요. ` +
            `의도가 분명하면 kind=statement로 새 설계자가 단독으로 읽을 Markdown을 반환하세요. ` +
            `WHY, 확인 가능한 GOAL, 명시한 요구·경로·제약, 합의한 제외 범위와 피해야 할 결과를 보존하세요. 미결 사항은 구분하고 철회한 가설은 제외하세요.`,
        });
        turn = next.value;
      }
      // The interview may change the scope or risk. Reclassify in a clean thread.
      triage = yield* classify(stepKey("triage-confirmed-intent"), requirements);
    }

    const riskLevel = payload.riskLevel ?? triage.value.riskLevel;
    const scope = payload.scope ?? triage.value.scope;
    const specClarity = payload.specClarity ?? triage.value.specClarity;
    const simpleTuningOrCleanup = triage.value.simpleTuningOrCleanup;
    const simple = riskLevel === "standard" && specClarity === "clear" &&
      simpleTuningOrCleanup && !triage.value.introducesNewRestriction;
    const complex = (!simple && scope === "cross-module") ||
      specClarity === "ambiguous" || triage.value.introducesNewRestriction;
    const classified = triage.value.difficulty ?? "standard";
    const difficulty = payload.difficulty ?? (classified === "standard" && complex ? "complex" : classified);
    const highRisk = riskLevel === "high-risk";
    const astra = selectAstra(difficulty, highRisk, payload.astraEffort);
    const planAstra = selectAstra(difficulty, true, astra.effort === "persistent" ? undefined : payload.astraEffort);
    const routine = selectAstra(difficulty, highRisk, ["low", "medium", "high"].includes(astra.effort) ? astra.effort : undefined);
    const triageSummaryBlock =
      `트리아지 프로파일: riskLevel=${riskLevel}, scope=${scope}, specClarity=${specClarity}, introducesNewRestriction=${triage.value.introducesNewRestriction}, simpleTuningOrCleanup=${simpleTuningOrCleanup}\n` +
      `- 위험도 근거: ${triage.value.riskReasons.join("; ") || "기본 standard"}\n` +
      `- 범위 근거: ${triage.value.scopeReasons.join("; ") || "단일 모듈"}\n` +
      `- 관련 파일: ${triage.value.relevantFiles.join(", ") || "(설계 단계에서 탐색)"}\n` +
      `- 권장 테스트 명령어: ${triage.value.detectedTestCommand}\n` +
      (triage.value.missingConstraints.length > 0
        ? `- 미명시 제약: ${triage.value.missingConstraints.join("; ")}\n`
        : "");

    yield* tags(["autonomous-dev", "tdd", riskLevel, scope, `difficulty-${difficulty}`, specClarity]);

    // =========================================================================
    // STAGE 1: 설계 · Intent-Gap 추출 · 검증 시나리오 · TDD 계획 (1:N 라우팅)
    // =========================================================================
    const intentGapInstructions =
      `## Intent-Gap(미인지·암묵적 의도) 추출 필수 규칙\n` +
      `WHY·GOAL·합의한 제외 범위를 바꿔야 한다면 충돌 지점과 근거를 blockingQuestions에 revisesIntent=true로 기록하세요. 세부 설계로 상위 결정을 바꾸지 마세요.\n` +
      `그럴듯한 해석을 사용자 요구사항처럼 몰래 기정사실화하지 마세요. 다음 3가지를 반드시 수행해 구조화된 필드로 분리하세요:\n` +
      `1. **출처 4분류(decisionRecords)**: 각 핵심 결정을 explicit / evidence-supported / inferred / unknown 으로 구분하고, 같은 요청에서 가능한 경쟁 해석(competingInterpretations)을 함께 기록하세요.\n` +
      `2. **생산자→변환→오버라이드→소비자 경로 추적**: 공유 값·파라미터·기존 로직을 변경/통합할 때 실제 설정 기준으로 변경 전/후 유효값과 외부 동작 변화를 추적하고, 파라미터 역할과 단위(예: padding vs safety_margin, rad vs deg)를 구분하세요.\n` +
      `3. **"새로 안 되게 되는 것" 역추적(newlyStoppedCases)**: 거부·정지·취소·더 엄격한 기본값을 추가할 때 기존에 통과하던 대표 입력 시퀀스가 어디서 처음 바뀌는지(firstChangingCondition, owner, userVisibleEffect, basis)를 추적하세요. 근거 없는 불필요한 제약은 아예 넣지 마세요.\n` +
      `4. **3등급 분리**:\n` +
      `   - blockingQuestions: 결정 없이 진행하면 아키텍처·동작·범위가 실질적으로 달라지는 핵심 질문만 최대 3~5개 (각 항목에 affectedPath, alternatives, recommended, tradeoff 포함)\n` +
      `   - assumptions: 기존 코드 관례로 합리적 가정이 가능한 항목 (단, 미검증 수치를 테스트 기대값으로 몰래 고정하지 말 것)\n` +
      `   - outOfScopeFollowUps: 이번 범위를 넘어서는 인접 모듈 부채/후속 과제`;

    const planBriefBase =
      `요구사항:\n${requirements}${testCmdHint}\n\n` +
      `${triageSummaryBlock}\n` +
      `**중요: 읽기 전용입니다. 저장소의 어떤 파일도 수정하지 마세요.**\n\n` +
      `${intentGapInstructions}\n\n` +
      `설계·계획 필수 산출물:\n` +
      `1. 아키텍처·인터페이스 결정사항\n` +
      `2. 구체적이고 재현 가능한 검증 시나리오 (unit, integration, edge-case, safety)\n` +
      `3. 시나리오 ID와 1:1 매핑된 TDD 작업 단위(tddUnits: RED 테스트 파일/케이스, 구현 파일, 리팩토링 목표)\n` +
      `4. 실행 가능한 최종 testCommand 및 완료 기준(definitionOfDone)`;

    let plan: FinalPlanValue;
    let planThread: unknown;
    let plannerProvider: "codex" | "claude" | "gemini" = "codex";
    let designRouteLabel = "";

    const requestedPlanner = payload.planner ?? "auto";
    const resolvedPlanner: "codexSol" | "codexAstra" | "claudeOpus" | "geminiNeon" =
      requestedPlanner !== "auto"
        ? requestedPlanner
        : simple && difficulty === "standard"
          ? "codexSol"
          : "codexAstra";

    const planModel = resolvedPlanner === "codexAstra" ? planAstra.model : MODELS[resolvedPlanner];
    const elevatedPlan = resolvedPlanner === "codexAstra" && ["xhigh", "max", "ultra"].includes(planAstra.effort);
    const implementation = elevatedPlan ? routine : astra;

    if (resolvedPlanner === "codexSol") {
      plannerProvider = "codex";
      designRouteLabel = "설계: GPT-6.2-Sol";
      const res = yield* agent(route(stepKey("plan-sol"), planModel), {
        project: payload.project,
        model: MODELS.codexSol,
        workspace: { type: "root" },
        runtimeMode: "full-access",
        title: "1A. 설계·Intent-Gap·TDD 계획 (GPT-6.2-Sol)",
        timeout: "35 minutes",
        returns: FinalPlan,
        brief: `당신은 소프트웨어 아키텍트입니다. 파라미터·구조 정리와 Intent-Gap 분석, 검증 시나리오, TDD 계획을 간결하고 정확하게 작성하세요.\n\n${planBriefBase}`,
      });
      plan = res.value;
      planThread = res.thread;
    } else if (resolvedPlanner === "codexAstra") {
      plannerProvider = "codex";
      designRouteLabel = `설계: ${planAstra.label}`;
      const res = yield* agent(route(stepKey("plan-astra"), planModel), {
        project: payload.project,
        model: planModel,
        workspace: { type: "root" },
        runtimeMode: "full-access",
        title: `1A. 설계·Intent-Gap·TDD 계획 · ${planAstra.label}`,
        timeout: "45 minutes",
        returns: FinalPlan,
        brief: `당신은 소프트웨어 아키텍트입니다. ${planAstra.effort === astra.effort ? effortBrief(payload) : ""}설계, 파라미터·계약 경로 추적, Intent-Gap 분석, 검증 시나리오, TDD 계획을 작성하세요.\n\n${planBriefBase}`,
      });
      plan = res.value;
      planThread = res.thread;
    } else if (resolvedPlanner === "geminiNeon") {
      plannerProvider = "gemini";
      designRouteLabel = "설계: Gemini 4 Neon";
      const res = yield* agent(route(stepKey("plan-neon"), planModel), {
        project: payload.project,
        model: MODELS.geminiNeon,
        workspace: { type: "root" },
        runtimeMode: "full-access",
        title: "1A. 다중 모듈 설계·Intent-Gap·TDD 계획 (Gemini 4 Neon)",
        timeout: "45 minutes",
        returns: FinalPlan,
        brief: `당신은 다중 모듈 통합 아키텍트입니다. 넓은 코드베이스 맥락을 통합해 설계, Intent-Gap 분석, 검증 시나리오, TDD 계획을 작성하세요.\n\n${planBriefBase}`,
      });
      plan = res.value;
      planThread = res.thread;
    } else {
      plannerProvider = "claude";
      designRouteLabel = "설계: Claude Opus 5.5";
      const res = yield* agent(route(stepKey("plan-opus"), planModel), {
        project: payload.project,
        model: MODELS.claudeOpus,
        workspace: { type: "root" },
        runtimeMode: "full-access",
        title: "1A. 설계·Intent-Gap·TDD 계획 (Claude Opus 5.5)",
        timeout: "45 minutes",
        returns: FinalPlan,
        brief: `당신은 시니어 소프트웨어 아키텍트입니다. 고장 모드, 안전 경계, Intent-Gap, 검증 시나리오와 Red-Green-Refactor TDD 계획을 정교하게 작성하세요.\n\n${planBriefBase}`,
      });
      plan = res.value;
      planThread = res.thread;
    }

    // =========================================================================
    // STAGE 1B: 필수 독립 설계 검수(Claude / Gemini) + Intent-Gap 명확화 루프
    // 모든 설계는 반드시 설계자와 다른 프로바이더(Claude Opus 5.5 또는 Gemini 4 Neon)의 검수를 거침
    // =========================================================================
    const deferredUncertainties: Array<string> = [];
    let gapAuditSummary = "";

    const selectDesignReviewers = (): Array<{
      key: string;
      model: typeof MODELS.claudeOpus | typeof MODELS.geminiNeon;
      label: string;
    }> => {
      const requested = payload.designReview ?? "auto";
      const claudeRev = { key: "claude", model: MODELS.claudeOpus, label: "Claude Opus 5.5" };
      const geminiRev = { key: "gemini", model: MODELS.geminiNeon, label: "Gemini 4 Neon" };

      if (requested === "claude" && plannerProvider !== "claude") return [claudeRev];
      if (requested === "gemini" && plannerProvider !== "gemini") return [geminiRev];
      if (requested === "both") {
        return [claudeRev, geminiRev].filter((r) => r.key !== plannerProvider);
      }

      // Auto routing: always assign non-overlapping Claude / Gemini reviewer(s)
      if (plannerProvider === "claude") return [geminiRev];
      if (plannerProvider === "gemini") return [claudeRev];

      // Planner is Codex (Astra / Sol)
      const needsBoth =
        scope === "cross-module" &&
        (riskLevel === "high-risk" ||
          specClarity === "ambiguous" ||
          triage.value.introducesNewRestriction ||
          plan.newlyStoppedCases.length > 0);
      if (needsBoth) return [claudeRev, geminiRev];
      if (scope === "cross-module") return [geminiRev];
      return [claudeRev];
    };

    const runDesignReviewers = (roundIdx: number, currentPlan: FinalPlanValue, priorAnswers: string) => {
      const reviewers = selectDesignReviewers();
      return Effect.all(
        reviewers.map((rev) =>
          agent(route(stepKey(`design-review-${rev.key}-${roundIdx}`), rev.model), {
            project: payload.project,
            model: rev.model,
            workspace: { type: "root" },
            runtimeMode: "full-access",
            title: `1B. 독립 설계 검수·Intent-Gap 감사 #${roundIdx + 1} (${rev.label})`,
            timeout: "30 minutes",
            returns: IntentGapAudit,
            brief:
              `당신은 설계자와 독립된 블라인드 설계 검수자(${rev.label})입니다.\n` +
              `**읽기 전용입니다. 파일을 수정하지 마세요.**\n` +
              `설계자의 확신이나 결론을 그대로 수용하지 말고, 아래 원본 요청과 제안 설계안을 실제 코드베이스/설정과 대조해 독립적으로 검수하세요.\n\n` +
              `설계 기준이 된 사용자 요구사항:\n${requirements}\n\n` +
              `WHY·GOAL·합의한 제외 범위와 충돌하면 해당 blockingQuestions에 revisesIntent=true를 표시하세요.\n` +
              `${triageSummaryBlock}\n` +
              (priorAnswers ? `이전 사용자 답변:\n${priorAnswers}\n\n` : "") +
              `제안된 설계안 요약 (결론이 아닌 검수 대상):\n` +
              `- 요약: ${currentPlan.summary}\n` +
              `- 아키텍처/변경: ${currentPlan.architectureDecisions}\n` +
              `- 검증 시나리오:\n${formatScenarios(currentPlan.verificationScenarios)}\n` +
              `- TDD 단위:\n${formatTddUnits(currentPlan.tddUnits)}\n\n` +
              `반드시 독립적으로 검수해 반환할 항목:\n` +
              `1. newlyStoppedCases: 기존에 정상 지원되던 입력/시퀀스 중 제안된 변경·제약·기본값 때문에 새로 거절·정지·변경되는 구체적 경로 (첫 조건, 소유자, 사용자 영향, 근거)\n` +
              `2. unverifiedValues: 코드나 사용자 요구에 근거 없이 제안된 수치/임계값/기본값\n` +
              `3. preserveOrOmitWithoutAsking: 사용자에게 묻지 않고 기존 동작을 유지하거나 불필요한 제약을 아예 제거해야 할 항목\n` +
              `4. verifyFromEvidence: 질문 전에 코드/설정/로그에서 직접 확인해야 할 항목\n` +
              `5. blockingQuestions: 코드/문맥으로 확정할 수 없고 선택에 따라 결과·동작·범위가 실질적으로 달라져 **반드시 사용자 결정이 필요한 핵심 질문** (최대 5개)\n` +
              `6. evaluator는 "${rev.label}"로 반환하세요.`,
          }),
        ),
        { concurrency: "unbounded" },
      );
    };

    const mergeAudits = (audits: ReadonlyArray<{ value: IntentGapAuditValue }>) => {
      let mergedQuestions: Array<BlockingQuestionValue> = [...plan.blockingQuestions];
      const mergedStopped: Array<NewlyStoppedCaseValue> = [...plan.newlyStoppedCases];
      const mergedUnverified: Array<string> = [];
      const mergedOmit: Array<string> = [];
      const summaries: Array<string> = [];
      const labels: Array<string> = [];

      for (const a of audits) {
        mergedQuestions = mergeBlockingQuestions(mergedQuestions, a.value.blockingQuestions);
        mergedStopped.push(...a.value.newlyStoppedCases);
        mergedUnverified.push(...a.value.unverifiedValues);
        mergedOmit.push(...a.value.preserveOrOmitWithoutAsking);
        summaries.push(`[${a.value.evaluator}] ${a.value.summary}`);
        labels.push(a.value.evaluator);
      }

      return {
        questions: mergedQuestions,
        stopped: mergedStopped,
        unverified: [...new Set(mergedUnverified)],
        omit: [...new Set(mergedOmit)],
        summary: summaries.join(" / "),
        reviewerLabel: labels.join(" + "),
      };
    };

    let accumulatedAnswers = "";
    // What the user decided, for the blind verifier. A bare answer such as "1: keep" needs its question.
    const userDecisions: Array<string> = [];
    // Thread continuations inherit effort. Reissue small revisions with the approved context.
    const revisionModel = elevatedPlan ? selectAstra(difficulty, true).model : planModel;
    const revisionTarget = elevatedPlan
      ? { project: payload.project, model: revisionModel, workspace: { type: "root" as const }, runtimeMode: "full-access" as const }
      : { thread: planThread };
    const revisionContext = () => elevatedPlan
      ? `${planBriefBase}\n현재 계획과 사용자 답변을 유지하세요.\n${JSON.stringify(plan)}\n${accumulatedAnswers}\n`
      : "";
    const audits0 = yield* runDesignReviewers(0, plan, "");
    const initialMerged = mergeAudits(audits0);
    gapAuditSummary = initialMerged.summary;
    designRouteLabel += ` → ${initialMerged.reviewerLabel}(설계 검수)`;

    let activeQuestions = initialMerged.questions;
    let activeStopped = initialMerged.stopped;
    let activeUnverified = initialMerged.unverified;
    let activeOmit = initialMerged.omit;
    let activeReviewerLabel = initialMerged.reviewerLabel;

    for (let gapRound = 0; gapRound < 2; gapRound++) {
      if (activeQuestions.length === 0) {
        if (activeOmit.length > 0 || activeUnverified.length > 0 || activeStopped.length > plan.newlyStoppedCases.length) {
          const reconciled = yield* agent(route(stepKey(`reconcile-gap-findings-${gapRound}`), revisionModel), {
            ...revisionTarget,
            timeout: "25 minutes",
            returns: FinalPlan,
            brief: revisionContext() +
              `독립 설계 검수자(${activeReviewerLabel})의 검수 결과를 설계에 반영해 FinalPlan을 정교화하세요 (파일 수정 금지).\n\n` +
              `- 묻지 않고 기존 유지/불필요 제약 제거 대상: ${activeOmit.join("; ") || "없음"}\n` +
              `- 미검증 수치(제안 상태로 표시, 테스트 기대값에 임의 고정 금지): ${activeUnverified.join("; ") || "없음"}\n` +
              `- 새로 막히는 케이스:\n${formatNewlyStopped(activeStopped)}\n` +
              `- 검수자 요약: ${gapAuditSummary}`,
          });
          plan = reconciled.value;
        }
        break;
      }

      // Hard Gate: ask user to resolve material blocking gaps (even if autoApprovePlan === true)
      if (activeQuestions.some((q) => q.revisesIntent)) {
        const conflicts = formatBlockingQuestions(activeQuestions.filter((q) => q.revisesIntent));
        const review = yield* ask(stepKey(`revisit-intent-${gapRound}`), {
          kind: "intent_interview",
          title: "설계안이 합의한 의도와 충돌합니다. 기존 의도를 유지할까요?",
          choices: ["keep-intent", "reopen-interview", "stop"],
          data: { requirements, conflicts },
          timeout: "3 days",
        });
        if (Option.isNone(review) || review.value.choice === "stop") return yield* stop("상위 결정 재논의에서 종료되었습니다.");
        if (review.value.choice === "reopen-interview") {
          return { status: "reopen-intent" as const, requirements, reopening: conflicts };
        }
        const kept = yield* agent(route(stepKey(`preserve-intent-${gapRound}`), revisionModel), {
          ...revisionTarget,
          timeout: "25 minutes",
          returns: FinalPlan,
          brief: revisionContext() + `사용자가 기존 의도를 유지하기로 했습니다. 충돌한 제안을 제거하고 검수 의견을 함께 반영해 전체 계획과 질문을 갱신하세요.\n\n${requirements}\n\n${conflicts}\n` +
            `검수 요약: ${gapAuditSummary}\n불필요한 제약: ${activeOmit.join("; ")}\n미검증 값: ${activeUnverified.join("; ")}\n${formatNewlyStopped(activeStopped)}`,
        });
        plan = kept.value;
        activeQuestions = mergeBlockingQuestions(activeQuestions.filter((q) => !q.revisesIntent), plan.blockingQuestions);
        if (activeQuestions.some((q) => q.revisesIntent)) return yield* stop("기존 의도에 맞는 설계안을 작성할 수 없어 재논의가 필요합니다.");
        if (activeQuestions.length === 0) break;
      }
      const clarification = yield* ask(stepKey(`resolve-gaps-${gapRound}`), {
        kind: "intent_gap_clarification",
        title: `[설계 검수 · Intent Gap ${activeQuestions.length}건] 구현 전 확인이 필요한 결정사항이 있습니다`,
        choices: ["answer", "proceed-with-defaults", "stop"],
        data: {
          profile: { riskLevel, scope, specClarity },
          blockingQuestions: activeQuestions,
          newlyStoppedCases: activeStopped,
          unverifiedValues: activeUnverified,
          evaluatorSummary: gapAuditSummary,
          howToReply:
            "answer를 선택하고 reason에 질문 번호별 결정(예: '1: Nav2 기존 연결, 2: 정지 유지')을 적어 주세요. proceed-with-defaults는 권장안/가정으로 진행합니다.",
        },
        timeout: "3 days",
      });

      if (Option.isNone(clarification) || clarification.value.choice === "stop") {
        return yield* stop("설계 전 Intent-Gap 미결정(응답 없음 또는 중단)으로 종료됨");
      }

      if (clarification.value.choice === "proceed-with-defaults") {
        userDecisions.push(
          "사용자가 권장안으로 진행하도록 위임한 질문:\n" +
            activeQuestions.map((q) => {
              // `recommended` may carry the designer's reasoning, or reject the option it mentions,
              // so it names a choice only when it is that alternative and nothing else.
              const norm = (text: string) => text.trim().replace(/\s+/g, " ").toLowerCase();
              const rec = norm(q.recommended ?? "");
              const choice = q.alternatives.find((a) => norm(a) === rec)
                ?? `기본값 위임 (선택지: ${q.alternatives.join(" / ") || "없음"})`;
              return `- ${q.question} -> ${choice}`;
            }).join("\n"),
        );
        for (const q of activeQuestions) {
          deferredUncertainties.push(
            `[${q.id}] ${q.question} -> 사용자 위임(권장안 적용: ${q.recommended ?? "기본 관례"})`,
          );
        }
        const deferredPlan = yield* agent(route(stepKey(`apply-deferred-gaps-${gapRound}`), revisionModel), {
          ...revisionTarget,
          timeout: "25 minutes",
          returns: FinalPlan,
          brief: revisionContext() +
            `사용자가 미결정 질문에 대해 권장안/합리적 기본값으로 진행하도록 위임했습니다.\n` +
            `아래 항목들을 decisionRecords에 "user-deferred"로 기록하고, 미검증 수치는 제안(proposal)으로 명시한 뒤 FinalPlan을 업데이트하세요 (파일 수정 금지).\n\n` +
            `위임된 질문:\n${formatBlockingQuestions(activeQuestions)}`,
        });
        plan = deferredPlan.value;
        break;
      }

      const userAnswerText = clarification.value.reason ?? "";
      accumulatedAnswers += (accumulatedAnswers ? "\n" : "") + userAnswerText;
      userDecisions.push(
        "설계 전 질문과 사용자 답변:\n" +
          // Numbered options keep replies such as "1: 2" readable.
          activeQuestions.map((q, i) => `${i + 1}. ${q.question}\n` +
            `   선택지: ${q.alternatives.map((a, j) => `(${j + 1}) ${a}`).join(" / ")}`).join("\n") +
          `\n답변: ${userAnswerText}`,
      );

      const updated = yield* agent(route(stepKey(`incorporate-gap-answers-${gapRound + 1}`), revisionModel), {
        ...revisionTarget,
        timeout: "30 minutes",
        returns: FinalPlan,
        brief: revisionContext() +
          `사용자가 아래 설계 검수·Intent-Gap 질문에 답변했습니다. 기존에 명시된 다른 요구사항은 유지하면서 답변만 작업 기록(decisionRecords: "answered")·설계·검증 시나리오·TDD 계획에 정확히 반영하세요 (파일 수정 금지).\n\n` +
          `질문 목록:\n${formatBlockingQuestions(activeQuestions)}\n\n` +
          `사용자 답변:\n${userAnswerText}\n\n` +
          `독립 검수자 참고 사항:\n` +
          `- 불필요 제약 제거 대상: ${activeOmit.join("; ") || "없음"}\n` +
          `- 미검증 수치: ${activeUnverified.join("; ") || "없음"}`,
      });
      plan = updated.value;

      if (gapRound === 0 && (plan.blockingQuestions.length > 0 || riskLevel === "high-risk")) {
        const reAudits = yield* runDesignReviewers(1, plan, accumulatedAnswers);
        const reMerged = mergeAudits(reAudits);
        gapAuditSummary = `[재검수] ${reMerged.summary}`;
        activeQuestions = reMerged.questions;
        activeStopped = reMerged.stopped;
        activeUnverified = reMerged.unverified;
        activeOmit = reMerged.omit;
        activeReviewerLabel = reMerged.reviewerLabel;
      } else {
        activeQuestions = [...plan.blockingQuestions];
      }
    }

    // Human Plan Approval Gate (skipped only when autoApprovePlan === true)
    if (!payload.autoApprovePlan) {
      for (let rev = 0; rev <= 2; rev++) {
        const decision = yield* ask(stepKey(`approve-plan-${rev}`), {
          kind: "plan_approval",
          title:
            rev === 0
              ? `[${riskLevel}/${scope}] 설계·TDD 계획 및 검증 시나리오(${plan.verificationScenarios.length}건)를 승인할까요?`
              : `[${riskLevel}/${scope}] 수정된 설계·TDD 계획(수정 ${rev}차)을 승인할까요?`,
          choices: [
            "approve",
            ...(rev < 2 ? ["revise"] : []),
            { value: "reopen-interview", description: "목적이나 완료 조건을 다시 논의합니다.", requireReason: true },
            "stop",
          ],
          data: {
            profile: {
              riskLevel,
              scope,
              specClarity,
              riskReasons: triage.value.riskReasons,
              scopeReasons: triage.value.scopeReasons,
            },
            designRoute: designRouteLabel,
            gapAuditSummary: gapAuditSummary || "설계 검수 완료",
            assumptions: plan.assumptions,
            deferredUncertainties,
            newlyStoppedCases: plan.newlyStoppedCases,
            outOfScopeFollowUps: plan.outOfScopeFollowUps,
            summary: plan.summary,
            testCommand: plan.testCommand,
            scenarios: plan.verificationScenarios,
            tddUnits: plan.tddUnits,
          },
          timeout: "3 days",
        });

        if (Option.isNone(decision) || decision.value.choice === "stop") {
          return yield* stop("설계·계획 단계에서 사용자 승인 없이 종료됨");
        }
        if (decision.value.choice === "approve") {
          break;
        }

        if (decision.value.choice === "reopen-interview") {
          return { status: "reopen-intent" as const, requirements, reopening: decision.value.reason! };
        }
        if (decision.value.reason) userDecisions.push(`계획 승인 단계의 사용자 수정 요청:\n${decision.value.reason}`);
        const feedback = decision.value.reason ?? "설계와 검증 시나리오를 더 구체화해 주세요.";
        const revised = yield* agent(route(stepKey(`revise-plan-${rev + 1}`), revisionModel), {
          ...revisionTarget,
          timeout: "30 minutes",
          returns: FinalPlan,
          brief: revisionContext() +
            `사용자가 계획 수정을 요청했습니다. 아래 피드백을 반영해 FinalPlan을 업데이트하세요 (파일 수정 금지).\n\n` +
            `사용자 피드백:\n${feedback}`,
        });
        plan = revised.value;
      }
    }

    const remainingIntentConflicts = plan.blockingQuestions.filter((q) => q.revisesIntent);
    if (remainingIntentConflicts.length > 0) {
      return { status: "reopen-intent" as const, requirements, reopening: formatBlockingQuestions(remainingIntentConflicts) };
    }
    const testCommand = payload.testCommand ?? plan.testCommand;
    requirements += "\n주행에 영향을 주는 변경은 다른 계열이 독립 검증합니다. 실기기 주행·배포는 별도 승인 없이 실행하지 마세요.";
    const scenarioText = formatScenarios(plan.verificationScenarios);
    const tddUnitsText = formatTddUnits(plan.tddUnits);
    const assumptionsBlock =
      plan.assumptions.length > 0
        ? `\n명시된 가정(Assumptions — 테스트/구현 시 임의로 확대 해석 금지):\n${plan.assumptions.map((a) => `- ${a}`).join("\n")}\n`
        : "";

    // =========================================================================
    // STAGE 2: TDD 개발 (Red -> Green -> Refactor)
    // =========================================================================
    let greenModel: typeof MODELS.claudeSonnet;
    const greenProviders = new Set<string>();
    let devRouteLabel = "";
    let latestTestFiles: Array<string> = [];
    let latestChangedFiles: Array<string> = [];

    const redBrief =
      `지금은 **TDD RED 단계**입니다. 프로덕션 로직을 구현하기 전에 단위 테스트(unittest)를 먼저 작성하고 실패를 확인하세요.\n\n` +
      `요구사항:\n${requirements}\n` +
      (accumulatedAnswers ? `\n사용자 명확화 답변:\n${accumulatedAnswers}\n` : "") +
      `${assumptionsBlock}\n` +
      `확정 설계 요약:\n${plan.summary}\n${plan.architectureDecisions}\n\n` +
      `단위 테스트 전략:\n${plan.unitTestStrategy}\n` +
      `테스트 실행 명령어: \`${testCommand}\`\n\n` +
      `검증 시나리오:\n${scenarioText}\n\n` +
      `TDD 작업 단위:\n${tddUnitsText}\n\n` +
      `필수 규칙:\n` +
      `1. 모든 검증 시나리오와 RED 테스트 케이스를 커버하는 단위 테스트를 먼저 작성하세요.\n` +
      `2. 미검증 수치나 추론된 제약을 요구사항처럼 임의로 테스트에 못 박지 말고, 확정된 명세·시나리오만 검증하세요.\n` +
      `3. 프로덕션 구현은 작성하지 마세요. (컴파일 언어에서 빌드를 위해 최소 인터페이스/스텁 선언이 꼭 필요할 때만 빈 스텁/미구현 예외로 둡니다.)\n` +
      `4. \`${testCommand}\`를 실제로 실행해 새 단위 테스트가 **예상된 미구현 이유로 실패(RED)**하는 것을 확인하고 결과를 반환하세요.\n` +
      `5. phase는 반드시 "red"로 반환하세요.`;

    if (riskLevel === "standard" && difficulty === "standard") {
      const useGeminiForDev = scope === "cross-module";
      const devModel = useGeminiForDev ? MODELS.geminiNeon : MODELS.claudeSonnet;
      const devName = useGeminiForDev ? "Gemini 4 Neon" : "Claude Sonnet 5.5";
      const fallbackModel = useGeminiForDev ? MODELS.claudeSonnet : MODELS.geminiNeon;
      const fallbackName = useGeminiForDev ? "Claude Sonnet 5.5" : "Gemini 4 Neon";
      greenModel = devModel;
      greenProviders.add(devModel.instanceId);
      devRouteLabel = `TDD 개발: ${devName} (단일 스레드 Red→Green→Refactor)`;

      const red = yield* agent(route("tdd-red", devModel), {
        project: payload.project,
        model: devModel,
        workspace: { type: "root" },
        runtimeMode: "full-access",
        title: `2-1. TDD RED — 단위 테스트 선작성 (${devName})`,
        timeout: "60 minutes",
        returns: TddPhaseResult,
        brief: redBrief,
      });

      const greenTry = yield* agent.try(route("tdd-green", devModel), {
        thread: red.thread,
        timeout: "60 minutes",
        returns: TddPhaseResult,
        brief:
          `지금은 **TDD GREEN 단계**입니다. 방금 작성한 실패 중인 단위 테스트를 모두 통과시키는 최소한의 깔끔한 프로덕션 코드를 구현하세요.\n\n` +
          `필수 규칙:\n` +
          `1. 기존 단위 테스트의 기대 조건을 삭제·약화·우회(skip/xfail)하지 마세요.\n` +
          `2. 테스트 통과만을 위해 임의의 제한이나 기존 동작을 깨는 제약을 추가하지 마세요.\n` +
          `3. \`${testCommand}\`를 실제로 실행해 **모든 단위 테스트가 통과(GREEN, failedTests === 0)**함을 확인하세요.\n` +
          `4. phase는 반드시 "green"으로 반환하세요.`,
      });

      let greenResult: {
        testFiles: ReadonlyArray<string>;
        changedFiles: ReadonlyArray<string>;
        passedTests: number;
        failedTests: number;
        summary: string;
      };
      let refactorThread: unknown = red.thread;

      if (greenTry.outcome === "done" && greenTry.value.failedTests === 0) {
        greenResult = greenTry.value;
      } else {
        const failDetail =
          greenTry.outcome === "failed"
            ? greenTry.reason
            : `테스트 ${greenTry.value.failedTests}건 실패: ${greenTry.value.testOutputSnippet}`;
        const fb = yield* agent(route("tdd-green-fallback", fallbackModel), {
          project: payload.project,
          model: fallbackModel,
          workspace: { type: "root" },
          runtimeMode: "full-access",
          title: `2-2b. TDD GREEN 폴백 (${fallbackName})`,
          timeout: "60 minutes",
          returns: TddPhaseResult,
          brief:
            `1차 개발 모델(${devName})이 GREEN 단계를 완료하지 못해 폴백으로 인계되었습니다.\n` +
            `작업 의도와 범위:\n${requirements}\n\n` +
            `실패 사유: ${failDetail}\n\n` +
            `테스트 파일: ${red.value.testFiles.join(", ")}\n` +
            `테스트 실행 명령어: \`${testCommand}\`\n` +
            `검증 시나리오:\n${scenarioText}\n\n` +
            `테스트를 약화·삭제하지 말고 프로덕션 코드를 완성해 \`${testCommand}\` 전체 통과(failedTests === 0)를 확인하세요. phase는 "green"으로 반환하세요.`,
        });
        greenResult = fb.value;
        refactorThread = fb.thread;
        greenModel = fallbackModel;
        devRouteLabel += ` → 폴백(${fallbackName})`;
      }

      const refactor = yield* agent(route("tdd-refactor", greenModel), {
        thread: refactorThread,
        timeout: "45 minutes",
        returns: TddPhaseResult,
        brief:
          `지금은 **TDD REFACTOR 단계**입니다.\n` +
          `GREEN 요약: ${greenResult.summary} (passed=${greenResult.passedTests}, failed=${greenResult.failedTests})\n\n` +
          `필수 규칙:\n` +
          `1. \`git diff\`로 구현 코드와 테스트를 점검해 가독성, 모듈성, 예외 처리, 중복 제거를 리팩토링하세요.\n` +
          `2. 동작을 깨지 않았음을 증명하기 위해 반드시 \`${testCommand}\`를 재실행해 **전체 GREEN**을 확인하세요.\n` +
          `3. phase는 반드시 "refactor"로 반환하세요.`,
      });

      latestTestFiles = [...refactor.value.testFiles];
      latestChangedFiles = [...refactor.value.changedFiles];
    } else {
      greenModel = implementation.model;
      greenProviders.add(implementation.model.instanceId);
      devRouteLabel = `TDD 개발: Claude Sonnet 5.5(RED) → ${implementation.label}(GREEN) → Claude Sonnet 5.5(REFACTOR)`;

      const red = yield* agent(route("tdd-red-claude", MODELS.claudeSonnet), {
        project: payload.project,
        model: MODELS.claudeSonnet,
        workspace: { type: "root" },
        runtimeMode: "full-access",
        title: "2-1. TDD RED — 안전·단위 테스트 선작성 (Claude Sonnet 5.5)",
        timeout: "60 minutes",
        returns: TddPhaseResult,
        brief: redBrief,
      });

      const greenBrief =
        `지금은 **TDD GREEN 단계**입니다. 위험도는 ${riskLevel}이고 난도는 ${difficulty}입니다. Claude가 작성한 실패 중인 단위 테스트를 모두 통과시키는 프로덕션 코드를 구현하세요.\n\n` +
        `요구사항:\n${requirements}\n` +
        (accumulatedAnswers ? `\n사용자 명확화 답변:\n${accumulatedAnswers}\n` : "") +
        `${assumptionsBlock}\n` +
        `확정 설계:\n${plan.summary}\n${plan.architectureDecisions}\n\n` +
        `검증 시나리오:\n${scenarioText}\n\n` +
        `TDD 작업 단위:\n${tddUnitsText}\n\n` +
        `RED 단계 결과:\n` +
        `- 작성된 테스트 파일: ${red.value.testFiles.join(", ")}\n` +
        `- 실행 명령어: \`${red.value.testCommand}\`\n` +
        `- 요약: ${red.value.summary}\n` +
        `- 실패 로그 발췌:\n${red.value.testOutputSnippet}\n\n` +
        `필수 규칙:\n` +
        `1. 기존 단위 테스트의 기대 조건을 삭제·약화·우회(skip/xfail)하지 마세요.\n` +
        `2. 안전 경계와 검증 시나리오를 만족하는 깔끔한 프로덕션 코드를 구현하세요.\n` +
        `3. \`${testCommand}\`를 실행해 **모든 단위 테스트 통과(failedTests === 0)**를 확인하세요.\n` +
        `4. phase는 반드시 "green"으로 반환하세요.`;

      const greenTry = yield* agent.try(route("tdd-green-astra", implementation.model), {
        project: payload.project,
        model: implementation.model,
        workspace: { type: "root" },
        runtimeMode: "full-access",
        title: `2-2. TDD GREEN · 최소 구현 및 통과 · ${implementation.label}`,
        ...(implementation.effort === "persistent" ? {} : { timeout: "60 minutes" }),
        returns: TddPhaseResult,
        brief: (elevatedPlan ? "" : effortBrief(payload)) + greenBrief,
      });

      let greenResult: {
        testFiles: ReadonlyArray<string>;
        changedFiles: ReadonlyArray<string>;
        passedTests: number;
        failedTests: number;
        summary: string;
      };

      if (greenTry.outcome === "done" && greenTry.value.failedTests === 0) {
        greenResult = greenTry.value;
      } else {
        const failDetail =
          greenTry.outcome === "failed"
            ? greenTry.reason
            : `테스트 ${greenTry.value.failedTests}건 실패: ${greenTry.value.testOutputSnippet}`;
        const fb = yield* agent(route("tdd-green-fallback-opus", MODELS.claudeOpus), {
          project: payload.project,
          model: MODELS.claudeOpus,
          workspace: { type: "root" },
          runtimeMode: "full-access",
          title: "2-2b. TDD GREEN 폴백 (Claude Opus 5.5)",
          timeout: "60 minutes",
          returns: TddPhaseResult,
          brief:
            `${implementation.label}이 GREEN 단계를 완료하지 못해 폴백으로 인계되었습니다.\n` +
            `실패 사유: ${failDetail}\n\n${greenBrief}`,
        });
        greenResult = fb.value;
        greenModel = MODELS.claudeOpus;
        devRouteLabel += " → GREEN 폴백(Claude Opus 5.5)";
      }

      const refactor = yield* agent(route("tdd-refactor-claude", MODELS.claudeSonnet), {
        thread: red.thread,
        timeout: "60 minutes",
        returns: TddPhaseResult,
        brief:
          `지금은 **TDD REFACTOR 단계**입니다. 구현이 완료되어 테스트를 통과했습니다.\n\n` +
          `GREEN 결과:\n` +
          `- 변경된 파일: ${greenResult.changedFiles.join(", ")}\n` +
          `- 테스트 결과: passed=${greenResult.passedTests}, failed=${greenResult.failedTests}\n` +
          `- 요약: ${greenResult.summary}\n\n` +
          `필수 규칙:\n` +
          `1. \`git diff\`로 구현과 테스트를 점검해 안전성·예외 처리·가독성·모듈성을 리팩토링하세요.\n` +
          `2. 검증 시나리오 누락이 있으면 단위 테스트를 보강하세요.\n` +
          `3. 리팩토링 후 반드시 \`${testCommand}\`를 재실행해 **전체 GREEN**을 확인하세요.\n` +
          `4. phase는 반드시 "refactor"로 반환하세요.`,
      });

      latestTestFiles = [...refactor.value.testFiles];
      latestChangedFiles = [...refactor.value.changedFiles];
    }

    // =========================================================================
    // STAGE 3: 독립 교차 검증 (구현자 ≠ 검증자, 읽기 전용) + STAGE 4 TDD 수정 루프
    // =========================================================================
    const verifiers = [
      { key: "astra", label: routine.label, model: routine.model },
      { key: "neon", label: "Gemini 4 Neon", model: MODELS.geminiNeon },
      { key: "opus", label: "Claude Opus 5.5", model: MODELS.claudeOpus },
    ];
    let routingSummary = `${designRouteLabel} | ${devRouteLabel}`;
    let latestReports: Array<VerificationReportValue> = [];
    let roundsUsed = 0;

    for (let round = 0; round <= maxFixRounds; round++) {
      roundsUsed = round + 1;

      // Blind brief: no design narrative, planned scenarios or implementer reports,
      // so the verifier judges the real diff against what the user asked for.
      const verifyBriefBase =
        `요구사항:\n${requirements}\n` +
        (userDecisions.length > 0 ? `\n사용자 확정 답변:\n${userDecisions.join("\n\n")}\n` : "") +
        (payload.offlineCheck ? `\n사용자가 지정한 오프라인 검사: ${payload.offlineCheck}\n` : "") +
        (payload.completionCriteria ? `\n사용자가 지정한 완료 조건: ${payload.completionCriteria}\n` : "") +
        `\n테스트 실행 명령어: \`${testCommand}\`\n` +
        `관련 테스트 파일: ${latestTestFiles.join(", ")}\n` +
        `관련 변경 파일: ${latestChangedFiles.join(", ")}\n\n` +
        `**중요: 읽기 전용 검증입니다. 저장소의 어떤 파일도 수정하지 마세요.**`;

      // Exclude the current implementer. Prefer providers that never attempted
      // GREEN, since a failed or superseded attempt may have left edits behind.
      greenProviders.add(greenModel.instanceId);
      const reviewers = verifiers.filter(v => v.model.instanceId !== greenModel.instanceId)
        .sort((a, b) => Number(greenProviders.has(a.model.instanceId)) - Number(greenProviders.has(b.model.instanceId)))
        .slice(0, riskLevel === "high-risk" ? 2 : 1);
      routingSummary += ` | 검증 ${round + 1}회차: ${reviewers.map(v => v.label).join(" ∥ ")}`;
      const reports = yield* Effect.all(reviewers.map((rev, index) =>
        agent(route(`verify-${rev.key}-${round}`, rev.model), {
          project: payload.project,
          model: rev.model,
          workspace: { type: "root" },
          runtimeMode: "full-access",
          title: `3-${index + 1}. 독립 검증 #${round + 1} · ${rev.label}`,
          timeout: "45 minutes",
          returns: VerificationReport,
          brief:
            `당신은 독립 검증자(${rev.label})입니다. 이 구현이 틀렸다고 가정하고 반증을 찾으세요.\n\n` +
            `${verifyBriefBase}\n\n` +
            `1. \`git status\`와 \`git diff HEAD\`로 실제 변경분을 직접 읽으세요. 새 파일은 직접 열고, 차이가 없으면 최근 커밋을 확인하세요. 위 파일 목록은 참고용이며 검토 범위를 제한하지 않습니다.\n` +
            `2. \`${testCommand}\`와 저장소의 관련 빌드·정적 검사를 직접 실행하세요.\n` +
            `3. 요구사항에서 검증 시나리오를 스스로 도출해 깨질 만한 엣지 케이스, 기존 동작의 회귀, 누락된 요구, 요구에 없는 제약을 찾으세요.\n` +
            (index === 0
              ? `4. 좌표계와 단위, 타임스탬프 지연·역전, 경계조건, 예외 처리를 집중 점검하세요.\n`
              : `4. 무의미한 단언문, 과도한 모킹, 검출하지 못하는 고장, 다중 파일 정합성, 숨은 부작용을 집중 점검하세요.\n`) +
            `5. scenariosVerified와 scenariosMissingOrFailed에는 직접 도출한 시나리오를 짧은 문장으로 적고, findings의 scenarioId는 null로 두세요.\n` +
            `6. reviewer는 "${rev.label}"로 반환하세요.`,
        })
      ), { concurrency: 2 });
      latestReports = reports.map(r => r.value);

      const anyBlocked = latestReports.some((r) => hasBlockingIssues(r));
      if (!anyBlocked) {
        return {
          status: "verified" as const,
          riskLevel,
          scope,
          specClarity,
          routingSummary,
          roundsUsed,
          planSummary: plan.summary,
          assumptions: [...plan.assumptions],
          deferredUncertainties,
          outOfScopeFollowUps: [...plan.outOfScopeFollowUps],
          testCommand,
          testFiles: latestTestFiles,
          changedFiles: latestChangedFiles,
          verificationSummaries: latestReports.map((r) => `[${r.reviewer}] ${r.summary}`),
        };
      }

      if (round >= maxFixRounds) {
        break;
      }

      const combinedFindings = latestReports.map((r) => formatFindings(r)).join("\n\n");
      const fixGreenModel = round >= 1 ? MODELS.claudeOpus : greenModel.instanceId === MODELS.codexAstra.instanceId ? routine.model : greenModel;
      const fixGreenLabel = fixGreenModel === routine.model ? routine.label : fixGreenModel.model;

      const fixRed = yield* agent(route(`fix-red-sonnet-${round + 1}`, MODELS.claudeSonnet), {
        project: payload.project,
        model: MODELS.claudeSonnet,
        workspace: { type: "root" },
        runtimeMode: "full-access",
        title: `4-1. 결함 회귀 테스트 작성 #${round + 1} (Claude Sonnet 5.5 RED)`,
        timeout: "45 minutes",
        returns: TddPhaseResult,
        brief:
          `독립 검증에서 결함 또는 누락 시나리오가 발견되었습니다. **TDD 방식**으로 먼저 회귀 단위 테스트(RED)를 추가·보강하세요.\n\n` +
          `작업 의도와 범위:\n${requirements}\n\n` +
          `검증 리포트:\n${combinedFindings}\n\n` +
          `테스트 실행 명령어: \`${testCommand}\`\n\n` +
          `필수 규칙:\n` +
          `1. 발견된 blocker/major 결함과 누락 시나리오를 재현하는 단위 테스트를 먼저 추가하세요.\n` +
          `2. 프로덕션 코드는 수정하지 말고 \`${testCommand}\` 실행 결과를 기록하세요.\n` +
          `3. phase는 "red"로 반환하세요.`,
      });

      const fixGreen = yield* agent(route(`fix-green-${round + 1}`, fixGreenModel), {
        project: payload.project,
        model: fixGreenModel,
        workspace: { type: "root" },
        runtimeMode: "full-access",
        title: `4-2. 결함 수정 및 테스트 통과 #${round + 1} (${fixGreenLabel} GREEN)`,
        timeout: "60 minutes",
        returns: TddPhaseResult,
        brief:
          `검증에서 발견된 결함을 근본적으로 수정하고, 추가된 회귀 테스트를 포함한 **모든 단위 테스트를 통과(GREEN)**시키세요.\n\n` +
          `작업 의도와 범위:\n${requirements}\n\n` +
          `검증 리포트:\n${combinedFindings}\n\n` +
          `회귀 테스트 결과:\n` +
          `- 테스트 파일: ${fixRed.value.testFiles.join(", ")}\n` +
          `- 요약: ${fixRed.value.summary}\n` +
          `- 실패 출력:\n${fixRed.value.testOutputSnippet}\n\n` +
          `필수 규칙:\n` +
          `1. 테스트를 약화·삭제하지 말고 프로덕션 코드를 수정하세요.\n` +
          `2. \`${testCommand}\`를 실행해 전체 통과(failedTests === 0)를 확인하세요.\n` +
          `3. phase는 "green"으로 반환하세요.`,
      });

      greenModel = fixGreenModel;
      routingSummary += ` | 수정 ${round + 1}회차: ${fixGreenLabel}`;
      latestTestFiles = [...fixGreen.value.testFiles];
      latestChangedFiles = [...fixGreen.value.changedFiles];
    }

    const escalation = yield* ask("verification-unresolved", {
      kind: "verification_escalation",
      title: `검증 ${roundsUsed}회 후에도 미해결 항목이 남아 있습니다. 어떻게 처리할까요?`,
      choices: ["accept", "stop"],
      data: {
        routingSummary,
        reports: latestReports,
      },
      timeout: "3 days",
    });

    if (Option.isNone(escalation) || escalation.value.choice === "stop") {
      return yield* stop("교차 검증 미통과로 종료됨");
    }

    return {
      status: "accepted-with-findings" as const,
      riskLevel,
      scope,
      specClarity,
      routingSummary,
      roundsUsed,
      planSummary: plan.summary,
      assumptions: [...plan.assumptions],
      deferredUncertainties,
      outOfScopeFollowUps: [...plan.outOfScopeFollowUps],
      testCommand,
      testFiles: latestTestFiles,
      changedFiles: latestChangedFiles,
      verificationSummaries: latestReports.map((r) => `[${r.reviewer}] ${r.summary}`),
    };
  },
);

workflow(
  "autonomous-dev",
  {
    version: 3,
    payload: Payload,
    returns: Schema.Union([WorkflowResult, Schema.Struct({
      status: Schema.Literal("intent-confirmed"),
      intentPath: Schema.String,
      intentMarkdown: Schema.String,
    })]),
    concurrency: 1,
    asks: {
      intent_interview: "설계 전 의도 인터뷰",
      intent_gap_clarification: "설계 검수에서 발견한 미결 사항 확인",
      plan_approval: "설계·TDD 계획 및 검증 시나리오 승인",
      verification_escalation: "검증 미해결 항목 최종 결정",
    },
  },
  Effect.fn(function* (payload) {
    const problem = effortProblem(payload);
    if (problem) return yield* stop(problem);
    const extraContext = payload.context ? `\n\n추가 제약/맥락:\n${payload.context}` : "";
    let requirements = payload.task + extraContext;
    let reopening = "";
    yield* title(`[개발 프로세스] ${payload.task.slice(0, 120)}`);
    yield* tags(["autonomous-dev", "tdd"]);

    for (let pass = 0; ; pass++) {
      const result = yield* runDevelopmentPass(payload, requirements, reopening, pass);
      if (result.status !== "reopen-intent") return result;
      requirements = result.requirements;
      reopening = result.reopening;
    }
  }),
);
