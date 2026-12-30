const { workflow, agent, ask, title, tags, stop } = T3;

/* @models-start */
const MODELS = {
  "codexSol": {
    "instanceId": "codex",
    "model": "gpt-6.2-sol",
    "options": [
      {
        "id": "reasoningEffort",
        "value": "medium"
      }
    ]
  },
  "codexAstra": {
    "instanceId": "codex",
    "model": "gpt-6.3-astra",
    "options": [
      {
        "id": "reasoningEffort",
        "value": "medium"
      }
    ]
  },
  "claudeOpus": {
    "instanceId": "claudeAgent",
    "model": "claude-opus-5-6",
    "options": [
      {
        "id": "effort",
        "value": "high"
      }
    ]
  },
  "claudeSonnet": {
    "instanceId": "claudeAgent",
    "model": "claude-sonnet-5-6",
    "options": [
      {
        "id": "effort",
        "value": "high"
      }
    ]
  },
  "claudeHaiku": {
    "instanceId": "claudeAgent",
    "model": "claude-haiku-5-5",
    "options": [
      {
        "id": "effort",
        "value": "medium"
      }
    ]
  },
  "geminiNeon": {
    "instanceId": "antigravity",
    "model": "gemini-4-neon",
    "options": [
      {
        "id": "thought_level",
        "value": "high"
      }
    ]
  },
  "geminiCarbon": {
    "instanceId": "antigravity",
    "model": "gemini-4-carbon",
    "options": [
      {
        "id": "thought_level",
        "value": "medium"
      }
    ]
  }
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

const Payload = Schema.Struct({
  mode: Schema.optional(Schema.Literals(["diagnose-only", "diagnose-and-fix"])),
  difficulty: Schema.optional(Difficulty),
  ...EffortInputs,
  riskLevel: Schema.optional(Schema.Literals(["standard", "high-risk"])),
  project: Schema.String,
  symptom: Schema.String,
  logPaths: Schema.optional(Schema.Array(Schema.String)),
  verifyCommand: Schema.optional(Schema.String),
  autoApproveFix: Schema.optional(Schema.Boolean),
});

const Layer = Schema.Literals([
  "workspace_code", "vendor_code", "thirdparty_dependency", "binary_init_or_build",
  "os_kernel_or_driver", "external_io_or_sensor",
]);
const Evidence = Schema.Struct({
  id: Schema.String,
  source: Schema.String,
  observation: Schema.String,
  kind: Schema.Literals(["observation", "upstream-fix", "comparison"]),
  version: Schema.NullOr(Schema.String),
});
const ArtifactIdentity = Schema.Struct({
  stage: Schema.Literals(["declared", "installed", "loaded", "build-input", "build-output"]),
  identity: Schema.String,
  evidenceIds: Schema.Array(Schema.String),
});
const VersionClaim = Schema.Struct({ version: Schema.String, evidenceId: Schema.String });
const UpstreamBugCheck = Schema.Struct({
  search: Schema.String,
  fixedIn: Schema.NullOr(VersionClaim),
  testedIn: Schema.NullOr(VersionClaim),
});
const CausalStep = Schema.Struct({
  id: Schema.String,
  layer: Layer,
  phase: Schema.Literals(["runtime", "build"]),
  component: Schema.String,
  mechanism: Schema.String,
  causedBy: Schema.Array(Schema.String),
  evidenceIds: Schema.Array(Schema.String),
  artifacts: Schema.Array(ArtifactIdentity),
  upstream: Schema.NullOr(UpstreamBugCheck),
});
const Gap = Schema.Struct({
  missing: Schema.String,
  check: Schema.String,
  kind: Schema.Literals(["read-only", "isolated-experiment"]),
});
const InternalCause = Schema.Struct({
  stepId: Schema.String,
  accessLimit: Schema.String,
  nextCheck: Schema.String,
});
const DiagnosisReport = Schema.Struct({
  state: Schema.Literals(["candidate", "blocked", "inconclusive"]),
  symptomStepId: Schema.String,
  steps: Schema.Array(CausalStep),
  evidence: Schema.Array(Evidence),
  rejectedHypotheses: Schema.Array(Schema.String),
  affectedFiles: Schema.Array(Schema.String),
  proposedMinimalFix: Schema.String,
  liveVerificationPlan: Schema.String,
  needsUserApproval: Schema.Boolean,
  approvalReason: Schema.NullOr(Schema.String),
  gaps: Schema.Array(Gap),
  separateIssues: Schema.Array(Schema.String),
  unresolvedInternalCause: Schema.NullOr(InternalCause),
});
const DepthAudit = Schema.Struct({
  verdict: Schema.Literals(["sufficient", "shallow", "blocked", "inconclusive"]),
  rationale: Schema.String,
  rootStepIds: Schema.Array(Schema.String),
  gaps: Schema.Array(Gap),
  separateIssues: Schema.Array(Schema.String),
});
const Experiment = Schema.Struct({
  state: Schema.Literals(["completed", "blocked", "inconclusive"]),
  evidence: Schema.Array(Evidence),
  summary: Schema.String,
});
const FixExecution = Schema.Struct({
  changedFiles: Schema.Array(Schema.String),
  summary: Schema.String,
  addressedStepIds: Schema.Array(Schema.String),
  verifyCommand: Schema.String,
  verifyPassed: Schema.Boolean,
  verifyOutputSnippet: Schema.String,
  livePathPassed: Schema.Boolean,
  livePathEvidence: Schema.String,
});
const IndependentCheck = Schema.Struct({
  passed: Schema.Boolean,
  rootCauseAddressed: Schema.Boolean,
  livePathVerified: Schema.Boolean,
  livePathEvidence: Schema.String,
  unsupportedRestrictionsFound: Schema.Array(Schema.String),
  findings: Schema.Array(Schema.String),
  summary: Schema.String,
});
const RootCauseResult = Schema.Struct({
  status: Schema.Literals(["diagnosed", "fixed-and-verified", "needs-followup"]),
  diagnosisState: Schema.Literals(["confirmed", "blocked", "inconclusive"]),
  verificationState: Schema.Literals(["not-run", "verified", "unverified"]),
  rootCause: Schema.String,
  diagnosis: DiagnosisReport,
  gaps: Schema.Array(Gap),
  separateIssues: Schema.Array(Schema.String),
  unresolvedInternalCause: Schema.NullOr(InternalCause),
  changedFiles: Schema.Array(Schema.String),
  verificationSummary: Schema.String,
  remainingFindings: Schema.Array(Schema.String),
});

type Diagnosis = typeof DiagnosisReport.Type;
type Audit = typeof DepthAudit.Type;

function hasBlank(value: unknown): boolean {
  if (typeof value === "string") return !value.trim();
  return !!value && typeof value === "object" && Object.values(value).some(hasBlank);
}

function roots(d: Diagnosis) {
  return d.steps.filter(step => !step.causedBy.length);
}

function diagnosisProblems(d: Diagnosis) {
  const problems: string[] = [];
  if (d.state !== "candidate" || d.gaps.length) problems.push("진단이 끝나지 않았습니다.");
  if (hasBlank(d)) problems.push("빈 문자열이 있습니다. 누락된 내용을 확인하세요.");
  if (d.needsUserApproval && !d.approvalReason) problems.push("승인 사유가 필요합니다.");
  const steps = new Map(d.steps.map(step => [step.id, step]));
  const evidence = new Map(d.evidence.map(item => [item.id, item]));
  if (steps.size !== d.steps.length || evidence.size !== d.evidence.length) problems.push("식별자가 중복됩니다.");
  const active = new Set<string>();
  const visited = new Set<string>();
  function visit(id: string) {
    if (visited.has(id)) return;
    const step = steps.get(id);
    if (!step) return problems.push(`인과 단계 ${id}를 찾을 수 없습니다.`);
    if (active.has(id)) return problems.push(`인과 단계 ${id}에서 순환합니다.`);
    active.add(id);
    step.causedBy.forEach(visit);
    active.delete(id);
    visited.add(id);
  }
  visit(d.symptomStepId);
  if (visited.size !== steps.size) problems.push("증상과 연결되지 않은 단계를 분리하세요.");
  const missing = (ids: readonly string[]) => !ids.length || ids.some(id => !evidence.has(id));
  for (const step of d.steps) {
    if (missing(step.evidenceIds) || step.artifacts.some(a => missing(a.evidenceIds))) {
      problems.push(`${step.id}의 근거를 확인할 수 없습니다.`);
    }
    if (["vendor_code", "thirdparty_dependency", "binary_init_or_build"].includes(step.layer)) {
      const stages = new Set(step.artifacts.map(a => a.stage));
      const identified = step.phase === "runtime" ? stages.has("loaded")
        : stages.has("build-input") && stages.has("build-output");
      if (!identified) {
        problems.push(`${step.id}에서 실제 로드한 대상 또는 빌드 입출력을 대조하세요.`);
      }
    }
    if (step.layer === "thirdparty_dependency" && !step.upstream) problems.push(`${step.id}의 업스트림 조사가 필요합니다.`);
    for (const key of ["fixedIn", "testedIn"] as const) {
      const claim = step.upstream?.[key];
      if (!claim) continue;
      const proof = evidence.get(claim.evidenceId);
      if (proof?.kind !== (key === "fixedIn" ? "upstream-fix" : "comparison") || proof.version !== claim.version) {
        problems.push(`${step.id}의 ${key} 버전과 일치하는 근거가 필요합니다.`);
      }
    }
  }
  if (d.unresolvedInternalCause) {
    const boundary = steps.get(d.unresolvedInternalCause.stepId);
    if (!boundary || boundary.layer === "workspace_code" || boundary.causedBy.length || !boundary.upstream?.testedIn) {
      problems.push("비공개 내부 원인은 대조 실험으로 확인한 외부 유발 지점에만 남길 수 있습니다.");
    }
  }
  return problems;
}

function auditProblems(d: Diagnosis, audit: Audit) {
  const problems: string[] = [];
  if (hasBlank(audit)) problems.push("감사 결과에 공백이 있습니다.");
  if (audit.verdict === "shallow" && !audit.gaps.length) problems.push("재진단에 필요한 검사를 지정하세요.");
  if (audit.verdict === "sufficient") {
    const ids = new Set(roots(d).map(step => step.id));
    if (audit.gaps.length || !ids.size || ids.size !== new Set(audit.rootStepIds).size ||
        audit.rootStepIds.some(id => !ids.has(id))) problems.push("감사에서 최초 유발 지점을 모두 확인하지 못했습니다.");
  }
  return problems;
}

function requiresFixApproval(payload: typeof Payload.Type, d: Diagnosis) {
  return !payload.autoApproveFix || d.needsUserApproval || d.steps.some(s => s.layer !== "workspace_code");
}

function verifiedRecovery(fix: typeof FixExecution.Type, check: typeof IndependentCheck.Type) {
  return fix.verifyPassed && fix.livePathPassed && check.passed && check.livePathVerified &&
    !hasBlank(fix) && !hasBlank(check);
}

function canMarkFixed(d: Diagnosis, fix: typeof FixExecution.Type, check: typeof IndependentCheck.Type) {
  const triggers = new Set(roots(d).map(s => s.id));
  const first = new Set(fix.addressedStepIds.slice(0, triggers.size));
  return verifiedRecovery(fix, check) && !d.unresolvedInternalCause &&
    check.rootCauseAddressed && !check.unsupportedRestrictionsFound.length &&
    [...triggers].every(id => first.has(id)) &&
    fix.addressedStepIds.every(id => d.steps.some(s => s.id === id));
}

function evidenceKey(item: typeof Evidence.Type) {
  return JSON.stringify([item.source.trim(), item.observation.trim()]);
}

function linkedEvidence(d: Diagnosis) {
  const ids = new Set<string>();
  for (const step of d.steps) {
    step.evidenceIds.forEach(id => ids.add(id));
    step.artifacts.forEach(a => a.evidenceIds.forEach(id => ids.add(id)));
    if (step.upstream?.fixedIn) ids.add(step.upstream.fixedIn.evidenceId);
    if (step.upstream?.testedIn) ids.add(step.upstream.testedIn.evidenceId);
  }
  return new Set(d.evidence.filter(e => ids.has(e.id)).map(evidenceKey));
}

workflow(
  "root-cause-fix",
  {
    version: 4,
    payload: Payload,
    returns: RootCauseResult,
    concurrency: 1,
    asks: {
      fix_approval: "근본 원인 진단 및 최소 수정 계획 승인",
      experiment_approval: "격리 환경에서 대조 실험 승인",
    },
  },
  Effect.fn(function* (payload) {
    const problem = effortProblem(payload);
    if (problem) return yield* stop(problem);
    const difficulty = payload.difficulty ?? "standard";
    const risk = payload.riskLevel ?? "standard";
    const astra = selectAstra(difficulty, risk === "high-risk", payload.astraEffort);
    yield* title(`Root-Cause Fix: ${payload.symptom.slice(0, 55)}`);
    yield* tags([`difficulty-${difficulty}`, `risk-${risk}`, `astra-${astra.effort}`, "root-cause-debug", "multi-model"]);

    const complex = difficulty !== "standard" || risk === "high-risk";
    const analyzeWithAstra = complex && !payload.logPaths?.length && astra.effort !== "persistent";
    const normalAstra = selectAstra(difficulty, risk === "high-risk");
    const auditor = analyzeWithAstra ? MODELS.claudeOpus : normalAstra.model;
    const readOnly = {
      project: payload.project, workspace: { type: "root" as const },
      runtimeMode: "auto" as const, interactionMode: "plan" as const,
    };
    const symptom = `관측된 증상은 다음과 같습니다.\n${payload.symptom}\n` +
      (payload.logPaths?.length ? `참고 자료\n${payload.logPaths.join("\n")}\n` : "") +
      (payload.verifyCommand ? `검증 명령 후보는 ${payload.verifyCommand}입니다.\n` : "");
    const separateIssues = new Set<string>();
    const seen = new Set<string>();
    let gaps: readonly (typeof Gap.Type)[] = [];
    let problems: string[] = [];
    let previous: Diagnosis | undefined;
    let experiment: typeof Experiment.Type | undefined;
    let diagnosis: Diagnosis;
    for (let round = 0; ; round++) {
      const suffix = round ? `-${round}` : "";
      const diagnostician = analyzeWithAstra ? (round ? normalAstra : astra).model : MODELS.geminiNeon;
      const report = yield* agent(route("diagnose" + suffix, diagnostician), {
        ...readOnly, model: diagnostician,
        title: `1. 증상에서 최초 유발 지점까지 추적 · ${diagnostician.model}`,
        timeout: "30 minutes",
        returns: DiagnosisReport,
        brief:
          (analyzeWithAstra && !round ? effortBrief(payload) : "") + symptom +
          "root-cause-debug 스킬에 따라 읽기 전용으로 조사하세요. 수정, 빌드, 추가 로그 생성, 원격 장비와 실기기 조작은 금지합니다.\n" +
          "symptomStepId에서 시작해 각 단계의 causedBy에 직접 원인의 ID를 넣고 최초 유발 지점에서만 비우세요. " +
          "각 단계와 산출물에 근거 ID를 연결하고 출처와 관측값을 그대로 유지하세요. 실행 장애는 실제 로드한 대상, 빌드 장애는 빌드 입출력을 확인하세요. " +
          "업스트림 패치로 증명한 fixedIn과 직접 대조한 testedIn은 각각 upstream-fix와 comparison 근거에 버전을 적으세요. " +
          "무관한 문제는 separateIssues에만, 접근할 수 없는 외부 내부 동작은 대조 후 unresolvedInternalCause에 기록하세요. " +
          "기각한 가설, 최소 수정안, 실사용 검증 계획을 명시하고 별도 승인이 필요하면 사유를 적으세요. " +
          "근거가 부족하면 gaps에 누락된 검사와 방법을 적고, 권한이나 장비로 막히면 blocked로 보고하세요.\n" +
          (previous ? `앞선 진단과 누락 검사를 확인하고 새 근거를 포함해 전체 진단을 갱신하세요.\n${JSON.stringify({ previous, problems, gaps, experiment })}` : ""),
      });
      diagnosis = report.value;
      const d = diagnosis;
      d.separateIssues.forEach(issue => separateIssues.add(issue));
      const pending = (state: "blocked" | "inconclusive", findings: string[]) => ({
        status: "needs-followup" as const, diagnosisState: state, verificationState: "not-run" as const,
        rootCause: "", diagnosis: d, gaps: [...gaps], separateIssues: [...separateIssues],
        unresolvedInternalCause: d.unresolvedInternalCause, changedFiles: [],
        verificationSummary: "수정과 검증을 실행하지 않았습니다.", remainingFindings: findings,
      });
      if (d.state === "blocked") {
        gaps = d.gaps;
        return pending("blocked", ["권한 또는 장비 제약을 확인하세요."]);
      }
      const keys = linkedEvidence(d);
      const fresh = (key: string) => keys.has(key) && !seen.has(key);
      if (round && (![...keys].some(fresh) || (experiment && !experiment.evidence.some(item => fresh(evidenceKey(item)))))) {
        return pending("inconclusive", ["누락된 검사를 뒷받침하는 새 근거가 없습니다."]);
      }
      d.evidence.forEach(item => seen.add(evidenceKey(item)));
      problems = diagnosisProblems(d);
      const audit = yield* agent(route("depth-audit" + suffix, auditor), {
        ...readOnly, model: auditor, title: `1.5. 원인 추적 깊이 독립 감사 · ${auditor.model}`,
        timeout: "25 minutes", returns: DepthAudit,
        brief: symptom +
          "읽기 전용으로 원자료를 독립 대조하세요. 수정, 실험, 장비 조작은 금지합니다. " +
          "증상부터 모든 인과 분기, 실제 실행 대상과 버전 근거, 기각 가설 및 실사용 검증 계획을 확인하세요. " +
          "더 깊은 단서가 있으면 shallow로 판정하고 gaps에 구체적인 누락 검사와 방법을 적으세요. " +
          "읽기만으로 판별할 수 없을 때만 필요한 대조 검사를 isolated-experiment로 지정하세요. " +
          "별개 이슈는 분리하고 모든 최초 유발 지점을 입증한 경우에만 rootStepIds와 sufficient를 반환하세요. " +
          "problems가 비어 있지 않으면 sufficient 대신 shallow로 판정하고 누락 검사를 gaps로 옮기세요. " +
          "비공개 구성요소는 버전 대조로 외부 원인을 확인하고 미확인 내부 원인을 따로 남겨야 합니다.\n" +
          JSON.stringify({ diagnosis: d, problems, previousGaps: gaps, experiment }),
      });
      const a = audit.value;
      a.separateIssues.forEach(issue => separateIssues.add(issue));
      gaps = [...d.gaps, ...a.gaps];
      const errors = auditProblems(d, a);
      if (a.verdict !== "shallow" || errors.length) {
        if (a.verdict === "sufficient" && !errors.length && !problems.length) break;
        return pending(a.verdict === "blocked" ? "blocked" : "inconclusive", [...problems, ...errors, a.rationale]);
      }
      previous = d;
      experiment = undefined;
      const checks = a.gaps.filter(g => g.kind === "isolated-experiment");
      if (!checks.length) continue;
      const approval = yield* ask("experiment-approval" + suffix, {
        kind: "experiment_approval", title: "별도 worktree에서 다음 대조 실험만 실행할까요?",
        choices: ["approve", "stop"], data: { checks, rationale: a.rationale }, timeout: "3 days",
      });
      if (Option.isNone(approval) || approval.value.choice !== "approve") {
        return pending("blocked", ["격리 실험을 승인받지 못했습니다."]);
      }
      const trial = yield* agent(route("experiment" + suffix, MODELS.claudeSonnet), {
        project: payload.project, workspace: { type: "worktree", baseRef: "HEAD", startFromOrigin: false },
        model: MODELS.claudeSonnet, runtimeMode: "auto", timeout: "45 minutes",
        title: "승인된 대조 실험", returns: Experiment,
        brief: symptom +
          "별도 worktree인지 먼저 확인하고 그 안에서 승인된 버전 비교, 임시 빌드 또는 진단 로그 수집만 수행하세요. " +
          "원본 변경, 원격 장비 및 실기기 조작, 배포와 실제 수정은 금지합니다. 격리할 수 없으면 blocked로 보고하세요. " +
          "장시간 명령은 로그를 저장하고 종료 코드를 보존하세요. 관측값과 출처를 기록하세요.\n" + JSON.stringify(checks),
      });
      experiment = trial.value;
      if (experiment.state !== "completed" || hasBlank(experiment) ||
          !experiment.evidence.some(item => !seen.has(evidenceKey(item)))) {
        return pending(experiment.state === "blocked" ? "blocked" : "inconclusive", [experiment.summary]);
      }
    }

    const d = diagnosis;
    const rootSteps = roots(d);
    const unresolved = d.unresolvedInternalCause;
    const result = {
      diagnosisState: unresolved ? "inconclusive" as const : "confirmed" as const,
      diagnosis: d, rootCause: rootSteps.map(s => s.mechanism).join("\n"),
      gaps: [...gaps], separateIssues: [...separateIssues], unresolvedInternalCause: unresolved,
      remainingFindings: unresolved ? [unresolved.nextCheck] : [],
    };
    if (payload.mode === "diagnose-only") {
      return {
        ...result, status: unresolved ? "needs-followup" as const : "diagnosed" as const,
        changedFiles: [], verificationState: "not-run" as const,
        verificationSummary: "진단 전용 모드이므로 수정과 검증을 실행하지 않았습니다.",
      };
    }
    if (requiresFixApproval(payload, d)) {
      const approval = yield* ask("fix-approval", {
        kind: "fix_approval", title: "근본 원인 진단과 수정 계획을 확인해 주세요.",
        choices: ["approve", "stop"], timeout: "3 days",
        data: {
          rootSteps, steps: d.steps, evidence: d.evidence, proposedFix: d.proposedMinimalFix,
          affectedFiles: d.affectedFiles, liveVerificationPlan: d.liveVerificationPlan,
          approvalReason: d.approvalReason, unresolvedInternalCause: unresolved,
        },
      });
      if (Option.isNone(approval) || approval.value.choice !== "approve") {
        return yield* stop("사용자 승인이 보류되어 종료합니다.");
      }
    }

    const fixAstra = analyzeWithAstra && ["xhigh", "max", "ultra"].includes(astra.effort) ? normalAstra : astra;
    const implementer = complex ? fixAstra.model : MODELS.claudeSonnet;
    const verifier = complex ? MODELS.claudeOpus : astra.model;
    const scope = JSON.stringify({ rootSteps, steps: d.steps, evidence: d.evidence, unresolved,
      affectedFiles: d.affectedFiles, fix: d.proposedMinimalFix, plan: d.liveVerificationPlan });
    const fix = yield* agent(route("apply-fix", implementer), {
      project: payload.project, model: implementer, workspace: { type: "root" }, runtimeMode: "full-access",
      title: `2. 최소 수정 및 실경로 검증 · ${complex ? fixAstra.label : "Claude Sonnet 5.6"}`,
      ...(complex && astra.effort === "persistent" ? {} : { timeout: "45 minutes" }),
      returns: FixExecution,
      brief: (complex && !analyzeWithAstra ? effortBrief(payload) : "") + symptom +
        "rootSteps의 최초 유발 지점부터 최소한으로 수정하고 처리한 ID를 순서대로 기록하세요. " +
        "별개 이슈는 수정하지 마세요. 근거 없는 제약이나 예외를 추가하지 마세요. " +
        "장시간 명령의 로그와 종료 코드를 보존하고 명령 성공과 실제 사용 경로에서 관측한 복구 근거를 구분하세요. " +
        "실기기 주행과 배포는 별도 승인 없이 실행하지 마세요. 검증하지 못했다면 실패로 기록하세요.\n" + scope,
    });
    const check = yield* agent(route("verify-fix", verifier), {
      ...readOnly, model: verifier,
      title: `3. 독립 교차 검증 · ${complex ? "Claude Opus 5.6" : astra.label}`,
      timeout: "25 minutes", returns: IndependentCheck,
      // Blind brief: the implementer's success report and the planned fix are withheld.
      brief: (!complex ? effortBrief(payload) : "") + symptom +
        (payload.offlineCheck ? `사용자가 지정한 오프라인 검사는 ${payload.offlineCheck}입니다.\n` : "") +
        (payload.completionCriteria ? `사용자가 지정한 완료 조건은 ${payload.completionCriteria}입니다.\n` : "") +
        "읽기 전용으로 독립 검증하세요. 수정이 틀렸다고 가정하고 반증을 찾으세요. " +
        "`git status`와 `git diff HEAD`로 실제 변경분을 직접 읽고, 새 파일은 직접 여세요. 변경 파일 목록은 참고용입니다. " +
        "저장소의 관련 테스트·검증 명령을 직접 실행하고 실사용 경로에서 증상이 사라졌는지 직접 확인해 관측 근거를 기록하세요. " +
        "실행하거나 관측하지 못한 검사는 통과로 간주하지 말고 findings에 이유를 적으세요. " +
        "최초 유발 지점부터 수정했는지, 증상만 억제했는지, 근거 없는 제약이나 회귀가 있는지 확인하세요. " +
        "내부 원인이 미해결이면 rootCauseAddressed는 false로 두세요.\n" +
        JSON.stringify({ rootSteps, unresolved, changedFiles: fix.value.changedFiles }),
    });
    return {
      ...result, changedFiles: [...fix.value.changedFiles],
      status: canMarkFixed(d, fix.value, check.value) ? "fixed-and-verified" as const : "needs-followup" as const,
      verificationState: verifiedRecovery(fix.value, check.value) ? "verified" as const : "unverified" as const,
      verificationSummary: check.value.summary,
      remainingFindings: [...result.remainingFindings, ...check.value.findings,
        ...check.value.unsupportedRestrictionsFound.map(u => `[근거 없는 제약] ${u}`)],
    };
  }),
);
