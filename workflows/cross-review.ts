const { workflow, agent, title, tags, stop } = T3;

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
  difficulty: Schema.optional(Difficulty),
  ...EffortInputs,
  riskLevel: Schema.optional(Schema.Literals(["standard", "high-risk"])),
  project: Schema.String,
  subject: Schema.String,
  context: Schema.optional(Schema.String),
  focusAreas: Schema.optional(Schema.Array(Schema.String)),
  includeGemini: Schema.optional(Schema.Boolean),
});

const ReviewerOpinion = Schema.Struct({
  reviewer: Schema.String,
  verdict: Schema.Literals(["approve", "approve-with-changes", "revise", "reject"]),
  summary: Schema.String,
  criticalRisks: Schema.Array(Schema.String),
  missingGaps: Schema.Array(Schema.String),
  unsupportedRestrictions: Schema.Array(Schema.String),
  recommendations: Schema.Array(Schema.String),
  evidencePaths: Schema.Array(Schema.String),
});

const Disagreement = Schema.Struct({
  topic: Schema.String,
  positions: Schema.Array(Schema.String),
  resolutionEvidence: Schema.String,
});

const CrossReviewResult = Schema.Struct({
  consensus: Schema.Array(Schema.String),
  disagreements: Schema.Array(Disagreement),
  actionableNextSteps: Schema.Array(Schema.String),
  openDecisionsForUser: Schema.Array(Schema.String),
  reviewerSummaries: Schema.Array(Schema.String),
});

workflow(
  "cross-review",
  {
    version: 3,
    payload: Payload,
    returns: CrossReviewResult,
    concurrency: 2,
  },
  Effect.fn(function* (payload) {
    const problem = effortProblem(payload);
    if (problem) return yield* stop(problem);
    const difficulty = payload.difficulty ?? "standard";
    const risk = payload.riskLevel ?? "standard";
    const astra = selectAstra(difficulty, risk === "high-risk", payload.astraEffort);
    yield* title(`Cross-Review: ${payload.subject.slice(0, 60)}`);
    yield* tags([`difficulty-${difficulty}`, `risk-${risk}`, `astra-${astra.effort}`, "cross-review", "multi-model", "read-only"]);

    const focusBlock =
      payload.focusAreas && payload.focusAreas.length > 0
        ? `\n집중 검토 항목:\n${payload.focusAreas.map((f) => `- ${f}`).join("\n")}\n`
        : "";
    const ctxBlock = payload.context ? `\n추가 맥락:\n${payload.context}\n` : "";

    const sharedBrief = (reviewerLabel: string) =>
      `당신은 독립 블라인드 리뷰어(${reviewerLabel})입니다. **반드시 read-only로 동작하며 어떤 파일도 수정하지 마세요.**\n\n` +
      `검토 대상:\n${payload.subject}\n` +
      focusBlock +
      ctxBlock +
      `\n검토 기준:\n` +
      `1. 확인한 코드·설정·근거를 바탕으로 핵심 리스크(criticalRisks)와 누락된 설계 빈틈(missingGaps)을 찾으세요.\n` +
      `2. 근거 없는 임의 제약·임계값·방어코드(unsupportedRestrictions)가 있다면 지적하세요.\n` +
      `3. 확인된 사실과 추론을 구분하고, 참고한 파일/경로를 evidencePaths에 남기세요.\n` +
      `4. 다른 리뷰어의 결론을 추측하지 말고 독립적으로 판단하세요. 실기기 주행이나 배포는 실행하지 마세요.`;

    const claudeTask = agent(route("review-claude-opus", MODELS.claudeOpus), {
      project: payload.project,
      model: MODELS.claudeOpus,
      workspace: { type: "root" },
      runtimeMode: "auto",
      title: "1-A. 독립 리뷰 (Claude Opus 5.6)",
      timeout: "25 minutes",
      returns: ReviewerOpinion,
      brief: sharedBrief("Claude Opus 5.6"),
    });

    const codexTask = agent(route("review-codex-astra", astra.model), {
      project: payload.project,
      model: astra.model,
      workspace: { type: "root" },
      runtimeMode: "auto",
      title: `1-B. 독립 리뷰 · ${astra.label}`,
      ...(astra.effort === "persistent" ? {} : { timeout: "25 minutes" }),
      returns: ReviewerOpinion,
      brief: effortBrief(payload) + sharedBrief(astra.label),
    });

    const runGemini = payload.includeGemini ?? true;
    const reviews = runGemini
      ? yield* Effect.all(
          [
            claudeTask,
            codexTask,
            agent(route("review-gemini-neon", MODELS.geminiNeon), {
              project: payload.project,
              model: MODELS.geminiNeon,
              workspace: { type: "root" },
              runtimeMode: "auto",
              title: "1-C. 독립 리뷰 (Gemini 4 Neon)",
              timeout: "25 minutes",
              returns: ReviewerOpinion,
              brief: sharedBrief("Gemini 4 Neon"),
            }),
          ],
          { concurrency: "unbounded" },
        )
      : yield* Effect.all([claudeTask, codexTask], { concurrency: "unbounded" });

    const serializedOpinions = reviews
      .map(
        (r) =>
          `## ${r.value.reviewer} (${r.value.verdict})\n` +
          `요약: ${r.value.summary}\n` +
          `리스크: ${r.value.criticalRisks.join(" | ") || "없음"}\n` +
          `빈틈: ${r.value.missingGaps.join(" | ") || "없음"}\n` +
          `근거 없는 제약: ${r.value.unsupportedRestrictions.join(" | ") || "없음"}\n` +
          `권고: ${r.value.recommendations.join(" | ") || "없음"}\n` +
          `근거 경로: ${r.value.evidencePaths.join(", ") || "없음"}`,
      )
      .join("\n\n");

    const synthesis = yield* agent(route("synthesize-cross-review", MODELS.claudeOpus), {
      project: payload.project,
      model: MODELS.claudeOpus,
      workspace: { type: "root" },
      runtimeMode: "auto",
      title: "2. 합의점·이견 종합 (Claude Opus 5.6)",
      timeout: "15 minutes",
      returns: CrossReviewResult,
      brief:
        `서로 다른 모델이 블라인드로 제출한 독립 리뷰 결과를 종합하세요. **read-only이며 파일을 수정하지 마세요.**\n\n` +
        `원래 검토 대상:\n${payload.subject}\n\n` +
        `리뷰어 제출 결과:\n${serializedOpinions}\n\n` +
        `작성 규칙:\n` +
        `1. 다수결로 이견을 덮지 말고, 의견이 갈린 지점(disagreements)과 이를 가르는 근거(resolutionEvidence)를 명시하세요.\n` +
        `2. 사용자 결정이 필요한 항목(openDecisionsForUser)과 바로 실행 가능한 조치(actionableNextSteps)를 구분하세요.\n` +
        `3. 모든 항목은 간결하고 자연스러운 한국어로 작성하세요.`,
    });

    return synthesis.value;
  }),
);
