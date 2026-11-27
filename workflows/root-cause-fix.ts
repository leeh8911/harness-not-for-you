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
    model: "gpt-6.2-astra",
    options: [{ id: "reasoningEffort", value: "high" }],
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

const Payload = Schema.Struct({
  project: Schema.String,
  symptom: Schema.String,
  logPaths: Schema.optional(Schema.Array(Schema.String)),
  verifyCommand: Schema.optional(Schema.String),
  autoApproveFix: Schema.optional(Schema.Boolean),
});

const DiagnosisReport = Schema.Struct({
  confirmedRootCause: Schema.String,
  evidenceCitations: Schema.Array(Schema.String),
  rejectedHypotheses: Schema.Array(Schema.String),
  affectedFiles: Schema.Array(Schema.String),
  proposedMinimalFix: Schema.String,
  liveVerificationPlan: Schema.String,
  needsUserApproval: Schema.Boolean,
  approvalReason: Schema.NullOr(Schema.String),
});

const FixExecution = Schema.Struct({
  changedFiles: Schema.Array(Schema.String),
  summary: Schema.String,
  verifyCommand: Schema.String,
  verifyPassed: Schema.Boolean,
  verifyOutputSnippet: Schema.String,
});

const IndependentCheck = Schema.Struct({
  passed: Schema.Boolean,
  rootCauseAddressed: Schema.Boolean,
  unsupportedRestrictionsFound: Schema.Array(Schema.String),
  findings: Schema.Array(Schema.String),
  summary: Schema.String,
});

const RootCauseResult = Schema.Struct({
  status: Schema.Literals(["fixed-and-verified", "needs-followup"]),
  rootCause: Schema.String,
  changedFiles: Schema.Array(Schema.String),
  verificationSummary: Schema.String,
  remainingFindings: Schema.Array(Schema.String),
});

workflow(
  "root-cause-fix",
  {
    version: 1,
    payload: Payload,
    returns: RootCauseResult,
    concurrency: 1,
    asks: {
      fix_approval: "근본 원인 진단 및 최소 수정 계획 승인",
    },
  },
  Effect.fn(function* (payload) {
    yield* title(`Root-Cause Fix: ${payload.symptom.slice(0, 55)}`);
    yield* tags(["root-cause-debug", "multi-model"]);

    const logBlock =
      payload.logPaths && payload.logPaths.length > 0
        ? `\n참고 로그/파일 경로:\n${payload.logPaths.map((p) => `- ${p}`).join("\n")}\n`
        : "";

    // Stage 1: Gemini 4 Neon reads large logs & codebase (read-only) to pinpoint root cause
    const diagnosis = yield* agent("diagnose-gemini-neon", {
      project: payload.project,
      model: MODELS.geminiNeon,
      workspace: { type: "root" },
      runtimeMode: "auto",
      title: "1. 대용량 로그·코드 근본 원인 규명 (Gemini 4 Neon)",
      timeout: "30 minutes",
      returns: DiagnosisReport,
      brief:
        `root-cause-debug 스킬 절차에 따라 아래 장애의 근본 원인을 규명하세요. **read-only이며 파일을 수정하지 마세요.**\n\n` +
        `관측된 증상:\n${payload.symptom}\n` +
        logBlock +
        (payload.verifyCommand ? `\n검증 명령 후보: \`${payload.verifyCommand}\`\n` : "") +
        `\n필수 규칙:\n` +
        `1. 재시작 성공이나 증상 억제를 해결책으로 제시하지 말고, 실제 원인 코드 경로·환경·설정을 증거(파일/라인/로그)로 입증하세요.\n` +
        `2. 근거 없는 안전값·임계값·방어 분기를 제안하지 마세요.\n` +
        `3. 기각한 가설(rejectedHypotheses)과 실사용 경로 검증 계획(liveVerificationPlan)을 명시하세요.`,
    });

    if (!payload.autoApproveFix || diagnosis.value.needsUserApproval) {
      const approval = yield* ask("fix-approval", {
        kind: "fix_approval",
        title: "근본 원인 진단과 수정 계획을 확인해 주세요.",
        choices: ["approve", "stop"],
        data: {
          rootCause: diagnosis.value.confirmedRootCause,
          evidence: diagnosis.value.evidenceCitations,
          proposedFix: diagnosis.value.proposedMinimalFix,
          liveVerificationPlan: diagnosis.value.liveVerificationPlan,
          approvalReason: diagnosis.value.approvalReason,
        },
        timeout: "3 days",
      });
      if (Option.isNone(approval) || approval.value.choice === "stop") {
        return yield* stop("사용자 승인이 보류되어 종료됨");
      }
    }

    // Stage 2: Claude Sonnet 5.5 applies the minimal fix and verifies the live path
    const fix = yield* agent("apply-fix-claude-sonnet", {
      project: payload.project,
      model: MODELS.claudeSonnet,
      workspace: { type: "root" },
      runtimeMode: "full-access",
      title: "2. 최소 원인 수정 및 실경로 검증 (Claude Sonnet 5.5)",
      timeout: "45 minutes",
      returns: FixExecution,
      brief:
        `확정된 근본 원인을 최소 범위로 수정하고 실사용 경로를 검증하세요.\n\n` +
        `근본 원인: ${diagnosis.value.confirmedRootCause}\n` +
        `대상 파일: ${diagnosis.value.affectedFiles.join(", ")}\n` +
        `수정 계획: ${diagnosis.value.proposedMinimalFix}\n` +
        `검증 계획: ${diagnosis.value.liveVerificationPlan}\n` +
        (payload.verifyCommand ? `검증 명령: \`${payload.verifyCommand}\`\n` : "") +
        `\n필수 규칙:\n` +
        `1. 근거 없는 임의 제약·clamp·throw를 추가하지 마세요.\n` +
        `2. 수정 후 실제 검증 명령을 실행하고 결과를 기록하세요.`,
    });

    // Stage 3: GPT-6.2-Astra independently verifies (non-overlapping provider, read-only)
    const check = yield* agent("verify-fix-codex-astra", {
      project: payload.project,
      model: MODELS.codexAstra,
      workspace: { type: "root" },
      runtimeMode: "auto",
      title: "3. 독립 교차 검증 (GPT-6.2-Astra)",
      timeout: "25 minutes",
      returns: IndependentCheck,
      brief:
        `독립 검증자로서 수정 사항을 검토하세요. **read-only이며 파일을 수정하지 마세요.**\n\n` +
        `원래 증상: ${payload.symptom}\n` +
        `진단된 근본 원인: ${diagnosis.value.confirmedRootCause}\n` +
        `수정 파일: ${fix.value.changedFiles.join(", ")}\n` +
        `실행된 검증: \`${fix.value.verifyCommand}\` (passed=${fix.value.verifyPassed})\n` +
        `출력 발췌:\n${fix.value.verifyOutputSnippet}\n\n` +
        `확인 사항:\n` +
        `1. 증상 억제가 아니라 근본 원인이 해결됐는지 확인하세요.\n` +
        `2. 근거 없는 제약·임계값·방어 분기가 diff에 섞이지 않았는지(design-gap-check 기준) 점검하세요.\n` +
        `3. 회귀 위험과 누락된 검증 경로가 있으면 findings에 기록하세요.`,
    });

    const ok = fix.value.verifyPassed && check.value.passed && check.value.rootCauseAddressed && check.value.unsupportedRestrictionsFound.length === 0;
    return {
      status: ok ? ("fixed-and-verified" as const) : ("needs-followup" as const),
      rootCause: diagnosis.value.confirmedRootCause,
      changedFiles: [...fix.value.changedFiles],
      verificationSummary: check.value.summary,
      remainingFindings: [
        ...check.value.findings,
        ...check.value.unsupportedRestrictionsFound.map((u) => `[근거 없는 제약] ${u}`),
      ],
    };
  }),
);
