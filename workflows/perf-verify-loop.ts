const { workflow, agent, step, ask, title } = T3;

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

const S = Schema.NonEmptyString, N = Schema.Number, Texts = Schema.Array(S);
const Command = Schema.Struct({ executable: S, args: Schema.Array(Schema.String) });
const ExecutionTarget = Schema.Union([
  Schema.Struct({ type: Schema.Literal("local") }),
  Schema.Struct({ type: Schema.Literal("wsl"), distro: S, wslWorktreePath: S, wslRunRoot: S }),
]);
const Role = Schema.Literals(["diagnose", "implement", "blind", "asset-author", "asset-review"]);
const ModelKey = Schema.Literals(["codexAstra", "claudeSonnet", "claudeOpus", "geminiNeon"]);
const Payload = Schema.Struct({
  mode: Schema.Literal("issue"), project: S, worktreePath: S, executionTarget: ExecutionTarget,
  experimentId: S, baseRef: S, requirement: S, targetCaseIds: Texts, policyPath: S, runRoot: S,
  buildCommand: Command, evalCommand: Schema.optional(Command), evidenceCommand: Schema.optional(Command),
  protectedPaths: Texts, editablePaths: Texts, maxRounds: N, maxStale: N, maxInfraRetries: N,
  difficulty: Schema.optional(Difficulty), riskLevel: Schema.optional(Schema.Literals(["standard", "high-risk"])),
  ...EffortInputs, pins: Schema.optional(Schema.Array(Schema.Struct({ role: Role, model: ModelKey }))),
});
const Loop = Schema.Literals(["closed", "open"]);
const GroundTruthMode = Schema.Literals(["exact-gt", "pseudo-gt", "self-consistency"]);
const MetricPredicate = Schema.Struct({
  metricKey: S, formula: S, tier: Schema.Literals(["primary", "coupled", "system-canary"]),
  capability: S, unit: S, scope: Schema.Literals(["target", "capability", "suite"]),
  aggregationAxis: Schema.Literals(["within-run", "across-reps", "across-cases"]),
  aggregation: Schema.Literals(["min", "max", "mean", "p50", "p95", "p99", "sum", "count", "rate"]),
  direction: Schema.Literals(["higher-is-better", "lower-is-better"]),
  compareTarget: Schema.Literals(["absolute", "delta-baseline", "delta-accepted"]),
  op: Schema.Literals(["<=", "<", ">=", ">", "=="]), threshold: N, tolerance: N,
  severity: Schema.Literals(["hard-gate", "target", "regression-critical", "regression-minor"]),
  counterMetricKey: Schema.optional(S),
});
const Scenario = Schema.Struct({ caseId: S, capability: S, protected: Schema.optional(Schema.Boolean) });
const Disabled = Schema.Struct({ metricKey: S, reason: S });
const Promotion = Schema.Struct({ action: Schema.Literals(["add", "adjust", "remove"]), metricKey: S, reason: S });
const EvidenceRule = { caseId: S, milestone: S, kind: S, loop: Schema.optional(Loop), metricKeys: Texts };
const Policy = Schema.Struct({
  conditionId: S, planId: S, groundTruthMode: GroundTruthMode, loop: Schema.optional(Loop),
  cases: Schema.Array(Scenario), holdout: Schema.Array(Scenario), holdoutRequired: Schema.Boolean,
  seeds: Texts, repetitions: N, minReproductionRate: N, predicates: Schema.Array(MetricPredicate),
  evidence: Schema.Array(Schema.Struct(EvidenceRule)), disabledPredicates: Schema.Array(Disabled),
  catalogPromoteCandidates: Schema.Array(Promotion),
});
const Metric = Schema.Struct({ key: S, unit: S, value: N });
const Ref = Schema.Struct({ path: S, digest: S });
const CaseResult = Schema.Struct({
  caseId: S, capability: S, status: Schema.Literals(["pass", "fail", "invalid"]),
  hardViolations: Schema.Array(Schema.Struct({ ruleId: S, subject: S, count: N })),
  metrics: Schema.Array(Metric), artifacts: Schema.Array(Ref),
  events: Schema.Array(Schema.Struct({ key: S, offsetMs: N })),
});
const EvalRun = Schema.Struct({
  runId: S, conditionId: S, planId: S, buildId: S, suite: Schema.Literals(["fast", "full", "holdout"]),
  seed: S, repetition: N, loop: Schema.optional(Loop), groundTruthMode: GroundTruthMode,
  cases: Schema.Array(CaseResult), suiteMetrics: Schema.Array(Metric),
});
const EvidenceItem = Schema.Struct({
  ...EvidenceRule, beforeRunId: S, beforePath: S, afterRunId: S, afterPath: S,
});
const Point = Schema.Struct({
  commit: S, tree: S, buildId: S, runs: Schema.Array(EvalRun), rank: Schema.Array(N),
});
const CheckpointState = Schema.Struct({
  baseline: Schema.NullOr(Point), best: Schema.NullOr(Point), accepted: Schema.NullOr(Point),
  current: Schema.NullOr(Point), round: N, stale: N, infraRetries: N,
});
const FallbackEvent = Schema.Struct({
  role: Role, stage: S, from: ModelKey, to: ModelKey, reason: Schema.Literal("usage-limit"),
});
const Status = Schema.Literals(["verified", "blocked", "verification-blocked", "not-reproduced",
  "needs-design", "budget-exhausted", "stalled", "evidence-incomplete"]);
const PerfResult = Schema.Struct({
  experimentId: S, status: Status, reason: S, accepted: Schema.NullOr(S), best: Schema.NullOr(S),
  groundTruthMode: Schema.NullOr(GroundTruthMode), warnings: Texts, evidence: Schema.Array(EvidenceItem),
  disabledPredicates: Schema.Array(Disabled), catalogPromoteCandidates: Schema.Array(Promotion),
  fallbacks: Schema.Array(FallbackEvent), round: N, infraRetries: N, historyPath: S,
});
const BlindReview = Schema.Struct({
  verdict: Schema.Literals(["approve", "reject", "inconclusive"]), missingEvidence: Texts,
  findings: Schema.Array(Schema.Struct({
    severity: Schema.Literals(["blocker", "major", "minor"]), location: S, observation: S, evidenceRefs: Texts,
  })),
});
const Diagnosis = Schema.Struct({ hypothesis: S, needsDesign: Schema.Boolean });
const Change = Schema.Struct({ summary: S });
const Asset = Schema.Struct({ evalCommand: Command, evidenceCommand: Schema.optional(Command) });
const AssetAudit = Schema.Struct({ approved: Schema.Boolean, observations: S });
const Build = Schema.Struct({ commit: S, buildId: S });

type Input = typeof Payload.Type;
type Rules = typeof Policy.Type;
type Predicate = typeof MetricPredicate.Type;
type Run = typeof EvalRun.Type;
type Case = typeof CaseResult.Type;
type Proof = typeof EvidenceItem.Type;
type Candidate = typeof Point.Type;
type State = { -readonly [K in keyof typeof CheckpointState.Type]: (typeof CheckpointState.Type)[K] };
type Model = typeof ModelKey.Type;
type Job = typeof Role.Type;
type Result = typeof PerfResult.Type;
const unique = (xs: readonly string[]) => xs.length === new Set(xs).size;
const positive = (n: number) => Number.isSafeInteger(n) && n > 0;
const contains = (dir: string, file: string) => file === dir || file.startsWith(dir + "/");
const relative = (s: string) => !/[\\:\0]/.test(s) && s.split("/").every(x => x && x !== "." && x !== "..");

function validatePayload(p: Input) {
  const protectedPaths = [...p.protectedPaths, p.policyPath];
  if (!relative(p.experimentId) || p.experimentId.includes("/") || !p.editablePaths.length ||
      ![...protectedPaths, ...p.editablePaths].every(relative) ||
      protectedPaths.some(a => p.editablePaths.some(b => contains(a, b) || contains(b, a)))) return "invalid paths";
  if (!positive(p.maxRounds) || !positive(p.maxStale) || !Number.isSafeInteger(p.maxInfraRetries) ||
      p.maxInfraRetries < 0 || !unique((p.pins ?? []).map(x => x.role))) return "invalid budget or pins";
  return effortProblem(p);
}

function warningOnly(p: Predicate) {
  return p.severity === "regression-minor" && p.tier === "system-canary";
}

function applies(p: Predicate, c: typeof Scenario.Type, targets: readonly string[]) {
  return p.scope !== "suite" && p.capability === c.capability && (p.scope !== "target" || targets.includes(c.caseId));
}

function validatePolicy(policy: Rules, targets: readonly string[]) {
  try { policy = Schema.decodeUnknownSync(Policy)(policy); }
  catch { return "invalid policy schema"; }
  const { cases, predicates, holdout, seeds, repetitions, minReproductionRate: rate } = policy;
  const ids = cases.map(c => c.caseId);
  if (!targets.length || !unique(targets) || !targets.every(id => ids.includes(id)) ||
      !unique([...ids, ...holdout.map(c => c.caseId)]) || (policy.holdoutRequired && !holdout.length) ||
      !seeds.length || !unique(seeds) || !positive(repetitions) || !(rate > 0 && rate <= 1)) return "invalid measurement plan";
  if (!unique([...predicates, ...policy.disabledPredicates].map(p => p.metricKey)) ||
      policy.disabledPredicates.some(x => !x.reason.trim()) || policy.catalogPromoteCandidates.some(x => !x.reason.trim()))
    return "invalid catalog";
  for (const p of predicates) {
    if (![p.metricKey, p.formula, p.capability, p.unit].every(x => x.trim()) ||
        !Number.isFinite(p.threshold) || !Number.isFinite(p.tolerance) || p.tolerance < 0 ||
        (p.aggregationAxis === "across-cases" && p.scope !== "suite") ||
        (p.op.startsWith(">") && p.direction !== "higher-is-better") ||
        (p.op.startsWith("<") && p.direction !== "lower-is-better") ||
        (p.scope !== "suite" && ![...cases, ...holdout].some(c => applies(p, c, targets))))
      return "invalid predicate " + p.metricKey;
    if (p.severity === "target" && policy.groundTruthMode === "self-consistency") {
      const counter = predicates.find(x => x.metricKey === p.counterMetricKey);
      if (!counter || counter.direction === p.direction || warningOnly(counter) ||
          (counter.scope !== "suite" && (p.scope === "suite" || counter.capability !== p.capability ||
           (p.scope === "capability" && counter.scope === "target")))) return "missing counter-metric " + p.metricKey;
    }
  }
  for (const c of [...cases, ...holdout]) {
    const rules = predicates.filter(p => p.scope === "suite" || applies(p, c, targets));
    if (!rules.some(p => !warningOnly(p)) || (targets.includes(c.caseId) &&
        !rules.some(p => p.severity === "target"))) return "uncovered case " + c.caseId;
  }
  if (!targets.every(id => policy.evidence.some(e => e.caseId === id))) return "missing target evidence";
  for (const e of policy.evidence) {
    const c = cases.find(x => x.caseId === e.caseId);
    if (!c || !e.metricKeys.length || (e.loop && policy.loop !== e.loop) ||
        !e.metricKeys.every(key => predicates.some(p => p.metricKey === key &&
          (p.scope === "suite" || applies(p, c, targets))))) return "invalid evidence rule";
  }
}

function policyWarnings(policy: Rules) {
  const warnings = policy.holdout.length ? [] : ["홀드아웃이 없어 일반화 성능을 검증하지 못했습니다."];
  if (policy.groundTruthMode === "self-consistency") {
    for (const p of policy.predicates.filter(p => p.severity === "target"))
      warnings.push(p.metricKey + " 절대 정확도 미검증(self-consistency)");
  }
  return warnings;
}

type Plan = Pick<Run, "runId" | "buildId" | "seed" | "repetition" | "suite"> & { caseIds: readonly string[] };

function validateEvalRun(run: Run, plan: Plan, policy: Rules, targets: readonly string[]) {
  const { caseIds, ...expected } = plan;
  if (Object.entries(expected).some(([k, v]) => run[k as keyof Plan & keyof Run] !== v) ||
      run.groundTruthMode !== policy.groundTruthMode || run.conditionId !== policy.conditionId ||
      run.planId !== policy.planId || run.loop !== policy.loop || run.cases.length !== caseIds.length ||
      !unique(run.cases.map(c => c.caseId))) return "invalid run identity";
  function valid(metrics: Run["suiteMetrics"], rules: readonly Predicate[]) {
    return unique(metrics.map(m => m.key)) && metrics.every(m => Number.isFinite(m.value)) &&
      rules.every(p => metrics.some(m => m.key === p.metricKey && m.unit === p.unit &&
        (p.aggregationAxis !== "across-reps" || p.aggregation !== "rate" || [0, 1].includes(m.value))));
  }
  if (!valid(run.suiteMetrics, policy.predicates.filter(p => p.scope === "suite"))) return "invalid suite metrics";
  for (const c of run.cases) {
    const rules = policy.predicates.filter(p => applies(p, c, targets));
    const scenarios = run.suite === "holdout" ? policy.holdout : policy.cases;
    if (c.status === "invalid" || !caseIds.includes(c.caseId) ||
        !scenarios.some(x => x.caseId === c.caseId && x.capability === c.capability) ||
        !valid(c.metrics, rules) || !unique(c.hardViolations.map(h => JSON.stringify([h.ruleId, h.subject]))) ||
        c.hardViolations.some(h => !positive(h.count) ||
          !rules.some(p => p.severity === "hard-gate" && p.metricKey === h.ruleId))) return "invalid case " + c.caseId;
    // Per-case status covers only absolute single-run gates. Relative and suite gates need matching references.
    const failed = c.hardViolations.length > 0 || rules.some(p =>
      p.compareTarget === "absolute" && p.aggregationAxis === "within-run" && !warningOnly(p) &&
      breached(p, c.metrics.find(m => m.key === p.metricKey)!.value));
    if (failed !== (c.status === "fail")) return "invalid status " + c.caseId;
  }
}

function aggregate(values: number[], op: Predicate["aggregation"]) {
  if (op === "count") return values.length;
  const sum = values.reduce((a, b) => a + b, 0);
  if (op === "sum") return sum;
  if (op === "mean" || op === "rate") return sum / values.length;
  values.sort((a, b) => a - b);
  if (op === "min") return values[0];
  if (op === "max") return values[values.length - 1];
  return values[Math.ceil(values.length * Number(op.slice(1)) / 100) - 1];
}

function margin(p: Predicate, value: number) {
  const diff = value - p.threshold;
  return p.tolerance + (p.op === "==" ? -Math.abs(diff) : p.op.startsWith(">") ? diff : -diff);
}

function breached(p: Predicate, value: number) {
  const gap = margin(p, value);
  return gap < 0 || (gap === 0 && (p.op === ">" || p.op === "<"));
}

function selectCoreCases(policy: Rules, targets: readonly string[], runs: readonly Run[]) {
  const selected = new Set([...targets, ...policy.cases.filter(c => c.protected).map(c => c.caseId)]);
  const missingPassing: string[] = [];
  for (const capability of new Set(policy.cases.map(c => c.capability))) {
    const cases = policy.cases.filter(c => c.capability === capability);
    const rows = cases.map(c => {
      const samples = runs.map(r => r.cases.find(x => x.caseId === c.caseId)!);
      return { id: c.caseId, samples, passed: samples.every(x => x.status === "pass" && !x.hardViolations.length) };
    });
    if (!rows.some(x => x.passed)) missingPassing.push(capability);
    const rules = policy.predicates.filter(p => p.scope === "capability" && p.capability === capability);
    // Compare one unit at a time. Include both extremes for every protected metric.
    for (const rule of rules.length ? rules : [null]) {
      const ordered = rows.map(row => ({
        ...row, margin: rule ? Math.min(...row.samples.map(s =>
          margin(rule, s.metrics.find(m => m.key === rule.metricKey)!.value))) : 0,
      })).sort((a, b) => Number(a.passed) - Number(b.passed) || a.margin - b.margin ||
        (a.id < b.id ? -1 : 1));
      selected.add(ordered[0].id);
      const boundary = ordered.find(r => r.passed);
      if (boundary) selected.add(boundary.id);
    }
  }
  return { caseIds: [...selected].sort(), missingPassing };
}

function observations(runs: readonly Run[], policy: Rules, targets: readonly string[]) {
  const rows = new Map<string, { rule: Predicate; caseId: string | null; values: number[]; violations: Map<string, number> }>();
  for (const r of runs) {
    if (r.groundTruthMode !== policy.groundTruthMode) throw new Error("invalid groundTruthMode");
    for (const p of policy.predicates) {
      const cases = p.scope === "suite" ? [null] : r.cases.filter(c => applies(p, c, targets));
      for (const c of cases) {
        const caseId = c?.caseId ?? null;
        const key = JSON.stringify([r.suite, r.conditionId, r.planId, r.loop, p.metricKey, caseId,
          ...(p.aggregationAxis === "across-reps" ? [] : [r.seed, r.repetition])]);
        const row = rows.get(key) ?? { rule: p, caseId, values: [] as number[], violations: new Map<string, number>() };
        row.values.push((c?.metrics ?? r.suiteMetrics).find(m => m.key === p.metricKey)!.value);
        for (const h of c?.hardViolations ?? []) {
          if (h.ruleId === p.metricKey) row.violations.set(JSON.stringify([r.seed, r.repetition, h.subject]), h.count);
        }
        rows.set(key, row);
      }
    }
  }
  return [...rows].map(([key, { rule, caseId, values, violations }]) => ({
    key, rule, caseId, violations, value: rule.aggregationAxis === "across-reps" ? aggregate(values, rule.aggregation) : values[0],
  })).sort((a, b) => a.key < b.key ? -1 : 1);
}

function introducedViolations(current: Map<string, number>, reference: Map<string, number>) {
  let count = 0;
  for (const [key, value] of current) count += Math.max(0, value - (reference.get(key) ?? 0));
  return count;
}

function score(policy: Rules, targets: readonly string[], runs: readonly Run[], baseline: readonly Run[],
               accepted?: readonly Run[], best?: readonly Run[]) {
  const index = (set: readonly Run[]) => new Map(observations(set, policy, targets).map(row => [row.key, row]));
  const base = index(baseline), prior = accepted ? index(accepted) : base, peak = index(best ?? []);
  const failures: string[] = [], warnings: string[] = [], deltas = [];
  const misses = new Set<string | null>(), regressions = new Set<string>();
  let hard = 0, critical = false;
  const rows = observations(runs, policy, targets);
  const comparable = (other: readonly Run[]) => {
    const pairs = (set: readonly Run[]) => set.map(r => JSON.stringify([r.suite, r.seed, r.repetition, r.planId,
      r.conditionId, r.loop, r.groundTruthMode, r.cases.map(c => c.caseId).sort()])).sort();
    return JSON.stringify(pairs(runs)) === JSON.stringify(pairs(other));
  };
  if (!comparable(baseline) || (accepted && !comparable(accepted)) || (best?.length && !comparable(best)))
    throw new Error("invalid comparison");
  const kpi: number[] = [];
  for (const p of policy.predicates) {
    for (const row of rows.filter(r => r.rule === p)) {
      const { key, value, caseId } = row;
      const b = base.get(key), a = prior.get(key), previous = peak.get(key);
      if (!b || !a || !Number.isFinite(value)) throw new Error("invalid comparison");
      const measured = p.compareTarget === "absolute" ? value : value - (p.compareTarget === "delta-baseline" ? b : a).value;
      const failed = breached(p, measured);
      const label = (caseId ?? "suite") + "/" + p.metricKey;
      const [suite, , , , metricKey, subject, seed, repetition] = JSON.parse(key);
      deltas.push({ suite, metricKey, caseId: subject, seed, repetition, unit: p.unit, value,
        baseline: value - b.value, best: previous ? value - previous.value : null });
      if (p.severity === "target") kpi.push(p.direction === "higher-is-better" ? -value : value);
      if (p.severity === "hard-gate") {
        // Event details and threshold breaches describe one gate. Count a numeric breach once when no events exist.
        const counts = (r: typeof row, breach: boolean) =>
          r.violations.size || !breach ? r.violations : new Map([["threshold", 1]]);
        const ref = p.compareTarget === "absolute" ? 0 : p.compareTarget === "delta-baseline" ? b.value : a.value;
        const current = counts(row, failed);
        hard += Math.max(...[b, a].map(r => introducedViolations(current, counts(r, breached(p, r.value - ref)))));
        if (current.size) critical = true;
        else continue;
      } else if (!failed) continue;
      if (warningOnly(p)) { warnings.push(label); continue; }
      if (p.severity === "target") misses.add(caseId);
      else regressions.add(label);
      if (p.severity === "regression-critical") critical = true;
      failures.push(label);
    }
  }
  return { hard, critical, failures, warnings, deltas, misses: misses.size, rank: [hard, misses.size, regressions.size, ...kpi] };
}

function compareRank(a: readonly number[], b: readonly number[]) {
  for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
  return 0;
}

function recovery(s: State) { return s.accepted ?? s.best ?? s.baseline; }

function decideFinal(result: ReturnType<typeof score>, review?: typeof BlindReview.Type) {
  if (result.hard || review?.findings.some(f => f.severity === "blocker")) return "rollback";
  if (result.failures.length) return "refine";
  if (!review || review.verdict === "inconclusive" || review.missingEvidence.length) return "inconclusive";
  if (review.verdict === "reject" || review.findings.some(f => f.severity === "major")) return "refine";
  return "adopt";
}

function budget(s: State, p: Input) {
  if (s.round >= p.maxRounds) return "budget-exhausted";
  if (s.stale >= p.maxStale) return "stalled";
}

function makeBlindReviewInput(requirement: string, diff: string, commands: readonly (typeof Command.Type)[],
                              runs: readonly Run[], evidence: readonly Proof[]) {
  return { requirement, diff, commands, runs, evidence };
}

function classifyAgentFailure(reason: string) {
  // A provider message quoted in a failed assertion is not an agent quota failure.
  if (/\b(?:assert(?:ion)?(?:error)?|expected|tests? (?:suite )?(?:failed|failure)|failed tests?|pytest)\b/i.test(reason)) return false;
  return [
    /\b(?:insufficient_quota|rate_limit_exceeded|usage_limit_reached|RESOURCE_EXHAUSTED)\b/i,
    /\byou(?:['’]ve| have) hit your [^\n·]*\blimit\b/i,
    /\b(?:\d+[ -]hours?|usage|rate|token)[ -]limit (?:exceeded|reached)\b/i,
    /\b(?:quota (?:exceeded|exhausted)|exceeded (?:your |the )?(?:current )?quota|too many requests)\b/i,
    /\b(?:hit|reached) (?:your |the )?(?:usage|rate|token) limit\b/i,
    /\byou have exhausted your capacity\b[\s\S]*\byour quota will reset\b/i,
  ].some(pattern => pattern.test(reason));
}

function routes(p: Input, role: Job, writers: Set<string>): Model[] {
  const pin = p.pins?.find(x => x.role === role);
  if (pin) return [pin.model];
  const complex = p.riskLevel === "high-risk" || (p.difficulty ?? "standard") !== "standard";
  const heavy: Model[] = ["codexAstra", "claudeOpus", "geminiNeon"];
  if (role === "blind" || role === "asset-review") return heavy.sort((a, b) =>
    Number(writers.has(MODELS[a].instanceId)) - Number(writers.has(MODELS[b].instanceId)));
  if (role === "diagnose") return complex ? heavy : ["geminiNeon", "codexAstra", "claudeOpus"];
  return role === "implement" && complex ? heavy : ["claudeSonnet", "codexAstra", "geminiNeon"];
}

function commandLine(target: Input["executionTarget"], command: typeof Command.Type) {
  return target.type === "local" ? command : {
    executable: "wsl.exe",
    args: ["-d", target.distro, "--cd", target.wslWorktreePath, "--exec", command.executable, ...command.args],
  };
}

async function digest(path: string) {
  const { createHash } = await import("node:crypto");
  const { createReadStream } = await import("node:fs");
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest("hex");
}

async function atomic(path: string, value: unknown) {
  const fs = await import("node:fs/promises");
  const data = JSON.stringify(value);
  const matches = async (file: string) => {
    const existing = await fs.readFile(file, "utf8").catch(e => {
      if (e.code === "ENOENT") return null;
      throw e;
    });
    if (existing === null) return false;
    if (existing !== data) throw new Error("conflicting record " + file);
    return true;
  };
  if (await matches(path)) return;
  const temp = path + ".tmp";
  if (!(await matches(temp))) await fs.writeFile(temp, data, { flag: "wx" });
  await fs.rename(temp, path);
}

async function record(dir: string, file: "events" | "ledger", id: string, data: object) {
  const fs = await import("node:fs/promises");
  const path = dir + "/" + file + ".jsonl";
  const lock = await fs.open(path + ".lock", "wx");
  try {
    const lines = (await fs.readFile(path, "utf8").catch(e => {
      if (e.code === "ENOENT") return "";
      throw e;
    })).split("\n");
    if (!lines.some(line => line && JSON.parse(line).id === id)) {
      await fs.appendFile(path, JSON.stringify({ id, time: new Date().toISOString(), level: "info", ...data }) + "\n");
    }
  } finally { await lock.close(); await fs.unlink(path + ".lock"); }
}

async function runCommand(p: Input, operation: string, spec: typeof Command.Type, request: object) {
  const { spawn } = await import("node:child_process");
  const fs = await import("node:fs/promises");
  const target = p.executionTarget, cwd = p.worktreePath;
  const sub = "/" + p.experimentId + "/" + operation;
  const runDir = p.runRoot + sub;
  const dir = (target.type === "wsl" ? target.wslRunRoot : p.runRoot) + sub;
  const { executable: cmd, args } = commandLine(target, {
    executable: spec.executable, args: [...spec.args, dir + "/request.json", dir + "/result.json"],
  });
  const identity = { command: cmd, args, cwd };
  const meta = runDir + "/meta.json", resultPath = runDir + "/result.json";
  const stdout = runDir + "/stdout.log", stderr = runDir + "/stderr.log";
  await fs.mkdir(runDir, { recursive: true });
  async function completed() {
    const raw = await fs.readFile(meta, "utf8").catch(e => {
      if (e.code === "ENOENT") return null;
      throw e;
    });
    if (!raw) return;
    const receipt = JSON.parse(raw);
    if (JSON.stringify(identity) !== JSON.stringify({ command: receipt.command, args: receipt.args, cwd: receipt.cwd }) ||
        await fs.readFile(runDir + "/request.json", "utf8") !== JSON.stringify(request) ||
        await digest(stdout) !== receipt.stdoutDigest || await digest(stderr) !== receipt.stderrDigest ||
        (receipt.resultDigest && await digest(resultPath) !== receipt.resultDigest)) throw new Error("invalid receipt " + operation);
    return { ...receipt, result: receipt.resultDigest ? await fs.readFile(resultPath, "utf8") : null };
  }
  const cached = await completed();
  if (cached) return cached;
  const lock = await fs.open(runDir + "/running.lock", "wx");
  try {
    const done = await completed();
    if (done) return done;
    await fs.writeFile(runDir + "/request.json", JSON.stringify(request), { flag: "wx" });
    const out = await fs.open(stdout, "wx");
    const err = await fs.open(stderr, "wx").catch(async e => { await out.close(); throw e; });
    const start = Date.now();
    let status: { exitCode: number | null; signal: string | null; error?: string };
    try {
      console.info(JSON.stringify(identity));
      status = await new Promise((resolve) => {
        const child = spawn(cmd, args, { cwd, shell: false, windowsHide: true, stdio: ["ignore", out.fd, err.fd] });
        child.once("error", e => resolve({ exitCode: null, signal: null, error: e.message }));
        child.once("close", (exitCode, signal) => resolve({ exitCode, signal }));
      });
    } finally { await out.close(); await err.close(); }
    const end = Date.now();
    const receipt = { ...identity, ...status, startedAt: new Date(start).toISOString(), finishedAt: new Date(end).toISOString(),
      durationMs: end - start, stdoutDigest: await digest(stdout), stderrDigest: await digest(stderr),
      resultDigest: await digest(resultPath).catch(e => { if (e.code === "ENOENT") return null; throw e; }) };
    await atomic(meta, receipt);
    return await completed();
  } finally { await lock.close(); await fs.unlink(runDir + "/running.lock"); }
}

async function git(p: Input, ...args: string[]) {
  const { execFile } = await import("node:child_process");
  const cmd = commandLine(p.executionTarget, { executable: "git", args });
  return new Promise<string>((resolve, reject) => {
    execFile(cmd.executable, cmd.args, { cwd: p.worktreePath, windowsHide: true, shell: false, encoding: "utf8", maxBuffer: 64 * 1024 * 1024 },
      (err, out) => err ? reject(err) : resolve(out.trimEnd()));
  });
}

async function revision(p: Input) {
  const [commit, tree] = (await git(p, "show", "-s", "--format=%H %T", "HEAD")).split(" ");
  return { commit, tree, dirty: Boolean(await git(p, "status", "--porcelain", "--untracked-files=all")) };
}

async function allowed(p: Input, parent: string, paths: readonly string[]) {
  const changed = await git(p, "diff", "--no-renames", "--name-only", "-z", parent, "HEAD", "--");
  return changed.split("\0").filter(Boolean).every(file => paths.some(path => contains(path, file)));
}

async function preflight(p: Input, dir: string) {
  const fs = await import("node:fs/promises"), path = await import("node:path");
  if (!path.isAbsolute(p.runRoot) || !path.isAbsolute(p.worktreePath)) throw new Error("absolute paths required");
  const root = await fs.realpath(p.worktreePath);
  const outside = (folder: string) => {
    const rel = path.relative(root, folder);
    return rel === ".." || rel.startsWith(".." + path.sep) || path.isAbsolute(rel);
  };
  if (!outside(path.resolve(p.runRoot))) throw new Error("runRoot inside worktree");
  await fs.mkdir(p.runRoot, { recursive: true });
  if (!outside(await fs.realpath(p.runRoot))) throw new Error("runRoot aliases worktree");
  const head = await revision(p);
  if (head.dirty || head.commit !== await git(p, "rev-parse", "--verify", "--end-of-options", p.baseRef + "^{commit}") ||
      await git(p, "rev-parse", "--show-prefix")) throw new Error("expected a clean worktree at baseRef");
  const [gitDir, commonDir] = (await git(p, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir")).split(/\r?\n/);
  if (!commonDir || gitDir === commonDir) throw new Error("expected a linked worktree");
  await fs.mkdir(dir, { recursive: true });
  if (!(await fs.lstat(dir)).isDirectory() || (await fs.readdir(dir)).some(name =>
    name !== "preflight.json" && name !== "preflight.json.tmp")) throw new Error("experiment directory already in use");
  const { createHash } = await import("node:crypto");
  await atomic(dir + "/preflight.json", { head, inputDigest: createHash("sha256").update(JSON.stringify(p)).digest("hex") });
  return head;
}

async function snapshot(p: Input) {
  const fs = await import("node:fs/promises");
  const entries = [];
  for (const file of new Set([p.policyPath, ...p.protectedPaths])) {
    const path = p.worktreePath + "/" + file;
    if (!(await fs.lstat(path)).isFile()) throw new Error("expected protected file " + file);
    await git(p, "--literal-pathspecs", "ls-files", "--error-unmatch", "--", file);
    entries.push({ path: file, digest: await digest(path) });
  }
  return entries;
}

async function readFrozen(dir: string, frozen: string) {
  if (await digest(dir + "/frozen.json").catch(() => "") !== frozen) throw new Error("frozen assets damaged");
  const fs = await import("node:fs/promises");
  const manifest = JSON.parse(await fs.readFile(dir + "/frozen.json", "utf8"));
  for (const [i, file] of manifest.files.entries()) {
    if (await digest(dir + "/asset-" + i).catch(() => "") !== file.digest) throw new Error("frozen assets damaged");
  }
  return manifest;
}

async function intact(p: Input, dir: string, frozen: string, commit: string) {
  const manifest = await readFrozen(dir, frozen);
  const head = await revision(p);
  return head.commit === commit && !head.dirty &&
    JSON.stringify(await snapshot(p).catch(() => null)) === JSON.stringify(manifest.files);
}

async function verifyArtifacts(runs: readonly Run[]) {
  for (const r of runs) for (const c of r.cases) for (const artifact of c.artifacts) {
    if (await digest(artifact.path) !== artifact.digest) throw new Error("invalid artifact " + r.runId);
  }
}

function validEvidence(policy: Rules, before: readonly Run[], after: readonly Run[], evidence: readonly Proof[]) {
  const lookup = (runs: readonly Run[], id: string) => runs.find(r => r.runId === id && r.suite === "full");
  return policy.evidence.every(rule => evidence.some(e => e.caseId === rule.caseId && e.kind === rule.kind &&
    e.milestone === rule.milestone && (!rule.loop || rule.loop === e.loop) &&
    rule.metricKeys.every(k => e.metricKeys.includes(k)))) && evidence.every(e => {
    const b = lookup(before, e.beforeRunId), a = lookup(after, e.afterRunId);
    function linked(r: Run, path: string) {
      const c = r.cases.find(x => x.caseId === e.caseId);
      return c?.events.some(event => event.key === e.milestone) &&
        c.artifacts.some(x => x.path === path) && e.metricKeys.every(k =>
        [...c.metrics, ...r.suiteMetrics].some(m => m.key === k));
    }
    return b && a && b.seed === a.seed && b.repetition === a.repetition && b.conditionId === a.conditionId &&
      b.groundTruthMode === a.groundTruthMode && b.planId === a.planId && e.loop === b.loop && e.loop === a.loop &&
      linked(b, e.beforePath) && linked(a, e.afterPath);
  });
}

// Journal only serializable values. Replaying a completed step never invokes its thunk.
function* io<A>(key: string, thunk: () => Promise<A>) {
  const result = yield* step(key, { returns: Schema.String }, Effect.promise(async () => {
    try { return JSON.stringify({ value: await thunk() }); }
    catch (error) { return JSON.stringify({ error: String(error) }); }
  }));
  const decoded = JSON.parse(result);
  if (decoded.error) throw new Error(decoded.error);
  return decoded.value as A;
}

function* runPerformanceExperiment(payload: Input) {
  const p = payload, dir = p.runRoot + "/" + p.experimentId, targets = p.targetCaseIds;
  const state: State = { baseline: null, current: null, best: null, accepted: null, round: 0, stale: 0, infraRetries: 0 };
  const fallbacks: (typeof FallbackEvent.Type)[] = [], warnings = new Set<string>(), writers = new Set<string>();
  const measured = new Set<string>();
  let policy: Rules | undefined, frozen = "", ready = false, seq = 0;
  let evalCommand = p.evalCommand, evidenceCommand = p.evidenceCommand;
  let feedback = "", proof: readonly Proof[] = [], proofFor: string | null = null;
  let hypothesis = "", summary = "", parentCommit = "", candidateCommit: string | null = null;
  let comparisonBest: string | null = null, artifacts: string[] = [];
  let deltas: ReturnType<typeof score>["deltas"] = [], pending = false;
  const roundDir = () => "round-" + state.round;

  function* log(stage: string, status = "enter", detail = {}) {
    const id = `${++seq}-${roundDir()}-${stage}`;
    yield* io(id, () => record(dir, "events", id, { round: state.round, stage, status, ...detail }));
  }

  function* ledger(action: string, reason: string) {
    // A failed journal entry has already consumed this key. Never issue it again from finish().
    pending = false;
    const id = roundDir();
    yield* io(id + "-ledger", async () => {
      await record(dir, "ledger", id, {
        round: state.round, hypothesis, summary, parentCommit, candidateCommit, baselineCommit: state.baseline?.commit,
        bestCommit: comparisonBest, nextBestCommit: state.best?.commit ?? null, deltas, action, reason,
        logPath: dir + "/" + id, artifacts,
      });
      await atomic(dir + "/" + id + ".json", state);
    });
    yield* log("decision", action, { reason, commit: candidateCommit });
  }

  function* invoke<A>(role: Job, stage: string, brief: string, returns: Schema.Schema<A>) {
    const options = routes(p, role, writers);
    const writing = role === "implement" || role === "asset-author";
    for (const [i, key] of options.entries()) {
      const model = key === "codexAstra" ? selectAstra(p.difficulty ?? "standard", p.riskLevel === "high-risk", p.astraEffort).model : MODELS[key];
      if (writing) writers.add(model.instanceId);
      if ((role === "blind" || role === "asset-review") && writers.has(model.instanceId))
        warnings.add(role + " 검토자가 작성자와 같은 제공자를 사용했습니다.");
      yield* log(stage, "enter", { role, model: key });
      const attempt = yield* agent.try(route(stage, model), {
        project: p.project, model, workspace: { type: "existing_worktree" as const, worktreePath: payload.worktreePath },
        runtimeMode: "auto", ...(writing ? {} : { interactionMode: "plan" as const }),
        brief: writing && i ? brief + "\n이전 에이전트가 중단됐습니다. 현재 Git 변경과 작업 범위를 확인한 뒤 이어서 작업하세요." : brief,
        returns, title: stage,
      });
      if (attempt.outcome === "done") return attempt.value as A;
      const next = options[i + 1];
      if (attempt.outcome !== "failed" || !classifyAgentFailure(attempt.reason) || !next)
        throw new Error("agent unavailable " + stage + "/" + key);
      const event = { stage, role, from: key, to: next, reason: "usage-limit" as const };
      fallbacks.push(event);
      yield* log("fallback", "switch", { role, from: key, to: next, reason: event.reason, agentStage: stage });
    }
    throw new Error("no eligible agent");
  }

  function* check(commit: string) {
    if (!(yield* io("integrity-" + ++seq, () => intact(p, dir, frozen, commit)))) throw new Error("candidate changed");
  }

  function* execute(stage: string, command: typeof Command.Type, data: object, commit: string) {
    yield* check(commit);
    yield* log(stage, "enter", { commit });
    const result = yield* io(stage, () => runCommand(p, stage, command, data));
    yield* log(stage, "exit", { exitCode: result.exitCode, signal: result.signal });
    yield* check(commit);
    return result;
  }

  function* build(commit: string) {
    const receipt = yield* execute(roundDir() + "/build/attempt-0", p.buildCommand, { commit }, commit);
    if (receipt.exitCode === null) throw new Error("build interrupted");
    if (receipt.exitCode !== 0) return null;
    const result = Schema.decodeUnknownSync(Build)(JSON.parse(receipt.result));
    if (result.commit !== commit) throw new Error("build identity mismatch");
    return result.buildId;
  }

  function* measure(suite: Run["suite"], point: Candidate, caseIds: readonly string[]) {
    const runs: Run[] = [];
    for (const [i, seed] of policy!.seeds.entries()) {
      for (let repetition = 1; repetition <= policy!.repetitions; repetition++) {
        for (let attempt = 0; ; attempt++) {
          const stage = `${roundDir()}/${suite}-${i}-${repetition}/attempt-${attempt}`;
          const plan = { runId: stage, suite, caseIds, seed, repetition, buildId: point.buildId };
          const receipt = yield* execute(stage, evalCommand!, { ...plan, policyPath: p.policyPath }, point.commit);
          try {
            if (receipt.exitCode !== 0) throw new Error("evaluation command failed");
            const run = Schema.decodeUnknownSync(EvalRun)(JSON.parse(receipt.result));
            const invalid = validateEvalRun(run, plan, policy!, targets);
            if (invalid) throw new Error(invalid);
            yield* io(stage + "-artifacts", () => verifyArtifacts([run]));
            runs.push(run);
            if (state.round) artifacts.push(...run.cases.flatMap(c => c.artifacts.map(a => a.path)));
            break;
          } catch (error) {
            yield* log(stage, "invalid", { reason: "invalid measurement" });
            if (attempt >= p.maxInfraRetries) throw error;
            state.infraRetries++;
          }
        }
      }
    }
    return runs;
  }

  function* evidence(point: Candidate, phase: string) {
    if (!evidenceCommand) return false;
    const before = state.baseline!.runs.filter(r => r.suite === "full");
    const after = point.runs.filter(r => r.suite === "full");
    const cwdCommit = (yield* io("evidence-head-" + ++seq, () => revision(p))).commit;
    for (let attempt = 0; ; attempt++) {
      const stage = `${roundDir()}/${phase}/attempt-${attempt}`;
      const receipt = yield* execute(stage, evidenceCommand, { before, after, rules: policy!.evidence }, cwdCommit);
      try {
        if (receipt.exitCode !== 0) throw new Error("evidence command failed");
        const items = Schema.decodeUnknownSync(Schema.Array(EvidenceItem))(JSON.parse(receipt.result));
        if (!validEvidence(policy!, before, after, items)) throw new Error("invalid evidence");
        yield* io(stage + "-verify", () => verifyArtifacts([...before, ...after]));
        proof = items;
        proofFor = point.commit;
        return true;
      } catch {
        yield* log(stage, "invalid", { reason: "evidence incomplete" });
        if (attempt >= p.maxInfraRetries) return false;
        state.infraRetries++;
      }
    }
  }

  function* finish(status: Result["status"], reason: string) {
    if (pending) {
      try { yield* ledger("stop", reason); }
      catch (error) {
        warnings.add("라운드 이력을 기록하지 못했습니다. " + String(error));
        status = "verification-blocked";
      }
    }
    const chosen = state.accepted ?? state.best;
    if (chosen && proofFor !== chosen.commit && !state.accepted && frozen) {
      try {
        if (!(yield* evidence(chosen, "best-evidence"))) warnings.add("최선 후보의 전후 증거가 불완전합니다.");
      } catch { warnings.add("최선 후보의 전후 증거를 만들지 못했습니다."); }
    }
    if (ready) {
      try { yield* log("finish", status, { reason }); }
      catch (error) { warnings.add("종료 이벤트를 기록하지 못했습니다. " + String(error)); }
    }
    const result: Result = {
      status, reason, experimentId: p.experimentId,
      accepted: status === "verified" ? state.accepted?.commit ?? null : null, best: state.best?.commit ?? null,
      round: state.round, infraRetries: state.infraRetries, groundTruthMode: policy?.groundTruthMode ?? null,
      warnings: [...warnings], evidence: chosen && chosen.commit === proofFor ? proof : [], fallbacks,
      disabledPredicates: policy?.disabledPredicates ?? [], catalogPromoteCandidates: policy?.catalogPromoteCandidates ?? [],
      historyPath: dir + "/ledger.jsonl",
    };
    if (ready) {
      try { yield* io("result", () => atomic(dir + "/report.json", result)); }
      catch (error) {
        return { ...result, warnings: [...warnings, "보고서 파일을 기록하지 못했습니다. " + String(error)] };
      }
    }
    return result;
  }

  function* rollback() {
    const destination = recovery(state)!;
    yield* log("rollback", "restore", { commit: destination.commit });
    yield* io(roundDir() + "-restore", async () => {
      const manifest = await readFrozen(dir, frozen);
      const fs = await import("node:fs/promises");
      const branch = "perf/" + frozen.slice(0, 12) + "/" + roundDir();
      const existing = await git(p, "branch", "--list", "--format=%(objectname)", branch);
      if (existing && existing !== destination.commit) throw new Error("conflicting recovery branch");
      if ((await revision(p)).dirty) await git(p, "stash", "push", "-u", "-m", p.experimentId + "-" + roundDir());
      if (!existing) await git(p, "switch", "-c", branch, destination.commit);
      else if (await git(p, "branch", "--show-current") !== branch) await git(p, "switch", branch);
      // Git's checkout filters can rewrite bytes (notably core.autocrlf).
      for (const [i, file] of manifest.files.entries()) {
        const path = p.worktreePath + "/" + file.path;
        if ((await fs.lstat(path)).isFile() && await digest(path) !== file.digest) {
          await fs.copyFile(dir + "/asset-" + i, path);
          // Refresh the index stat entry after restoring LF bytes over a CRLF checkout.
          await git(p, "--literal-pathspecs", "add", "--", file.path);
        }
      }
    });
    yield* check(destination.commit);
    state.current = destination;
  }

  const problem = validatePayload(p);
  if (problem) return yield* finish("blocked", problem);
  yield* title("성능 검증 " + p.experimentId);
  try {
    const base = yield* io("preflight", () => preflight(p, dir));
    ready = true;
    yield* log("preflight", "ready", { commit: base.commit });
    let start = base;
    if (!evalCommand) {
      const asset = yield* invoke("asset-author", "asset-author", JSON.stringify({
        requirement: p.requirement, policyPath: p.policyPath, paths: p.protectedPaths,
        task: "평가기와 증거 생성기만 작성하고 로컬 커밋하세요. 명령은 마지막 두 인자로 요청 JSON 경로와 결과 JSON 경로를 받습니다.",
      }), Asset);
      start = yield* io("asset-head", () => revision(p));
      if (start.dirty || !(yield* io("asset-scope", () => allowed(p, base.commit, p.protectedPaths))))
        return yield* finish("verification-blocked", "asset scope");
      const diff = yield* io("asset-diff", () => git(p, "diff", base.commit, start.commit));
      const review = yield* invoke("asset-review", "asset-review", JSON.stringify({
        requirement: p.requirement, diff, asset, task: "실패 재현, 정상 대조군, 누락 검출, 실행 빌드 식별, 정책 준수를 검토하세요.",
      }), AssetAudit);
      if (!review.approved) return yield* finish("verification-blocked", "asset review");
      const approval = yield* ask("asset-approval", {
        kind: "verification_approval", title: "새 검증 자산과 판정 기준을 승인하시겠습니까?",
        choices: ["approve", "stop"], data: { commit: start.commit, asset, review, policyPath: p.policyPath }, timeout: "3 days",
      });
      if (Option.isNone(approval) || approval.value.choice !== "approve") return yield* finish("verification-blocked", "approval");
      evalCommand = asset.evalCommand;
      evidenceCommand ??= asset.evidenceCommand;
    }
    yield* log("validatePolicy");
    policy = yield* io("policy", async () => {
      const fs = await import("node:fs/promises");
      return Schema.decodeUnknownSync(Policy)(JSON.parse(await fs.readFile(p.worktreePath + "/" + p.policyPath, "utf8")));
    });
    const invalid = validatePolicy(policy, targets);
    if (invalid) return yield* finish("verification-blocked", invalid);
    policyWarnings(policy).forEach(w => warnings.add(w));
    yield* log("freeze");
    frozen = yield* io("freeze", async () => {
      const fs = await import("node:fs/promises");
      const files = await snapshot(p);
      for (const [i, file] of files.entries()) {
        const copy = dir + "/asset-" + i;
        await fs.copyFile(p.worktreePath + "/" + file.path, copy, fs.constants.COPYFILE_EXCL).catch(error => {
          if (error.code !== "EEXIST") throw error;
        });
        if (!(await fs.lstat(copy)).isFile() || await digest(copy) !== file.digest)
          throw new Error("frozen asset mismatch " + file.path);
      }
      const actual = Schema.decodeUnknownSync(Policy)(JSON.parse(await fs.readFile(p.worktreePath + "/" + p.policyPath, "utf8")));
      if (JSON.stringify(actual) !== JSON.stringify(policy)) throw new Error("policy changed");
      await atomic(dir + "/frozen.json", {
        experimentId: p.experimentId, policy, files, start, evalCommand, evidenceCommand,
        buildCommand: p.buildCommand, executionTarget: p.executionTarget, targetCaseIds: targets,
      });
      return await digest(dir + "/frozen.json");
    });
    const buildId = yield* build(start.commit);
    if (!buildId) return yield* finish("verification-blocked", "baseline build failed");
    const point = { commit: start.commit, tree: start.tree, buildId, runs: [] as Run[], rank: [] as number[] };
    const all = policy.cases.map(c => c.caseId), holdout = policy.holdout.map(c => c.caseId);
    const full = yield* measure("full", point, all);
    const baseline = score(policy, targets, full, full);
    const rate = full.filter(run => score(policy!, targets, [run], [run]).misses > 0).length / full.length;
    yield* log("baseline", "measured", { rate, buildId });
    if (!baseline.misses || rate < policy.minReproductionRate) return yield* finish("not-reproduced", "target not reproduced");
    const core = selectCoreCases(policy, targets, full);
    yield* io("core", () => atomic(dir + "/core.json", core));
    const fast = yield* measure("fast", point, core.caseIds);
    const held = holdout.length ? yield* measure("holdout", point, holdout) : [];
    state.baseline = state.current = { ...point, rank: baseline.rank, runs: [...full, ...fast, ...held] };
    measured.add(start.tree);
    yield* io("baseline", () => atomic(dir + "/round-0.json", state));
    warnings.add("블라인드 검토 입력만 분리했습니다. 파일 시스템 접근은 격리하지 않았습니다.");

    while (true) {
      state.round++;
      const stage = roundDir(), parent = state.current!;
      parentCommit = parent.commit;
      comparisonBest = state.best?.commit ?? null;
      artifacts = [];
      candidateCommit = null;
      hypothesis = summary = "";
      deltas = [];
      pending = true;
      yield* check(parentCommit);
      const context = {
        requirement: p.requirement, targets, feedback, editablePaths: p.editablePaths,
        runs: parent.runs.filter(r => r.suite === "full"), parentCommit,
      };
      const diagnosis = yield* invoke("diagnose", stage + "-diagnose", JSON.stringify({
        ...context, task: "측정 근거로 원인 가설을 세우고 허용 범위 밖의 설계 변경이 필요한지 판단하세요.",
      }), Diagnosis);
      hypothesis = diagnosis.hypothesis;
      if (diagnosis.needsDesign) return yield* finish("needs-design", "design change required");
      yield* check(parentCommit);
      const change = yield* invoke("implement", stage + "-implement", JSON.stringify({
        ...context, hypothesis, task: "허용 경로만 수정하고 로컬 커밋하세요. 보호 자산과 실험 기록은 수정하지 마세요. 푸시는 금지합니다.",
      }), Change);
      summary = change.summary;
      const head = yield* io(stage + "-head", () => revision(p));
      candidateCommit = head.commit;
      const previousBest = state.best;
      let action: "rollback" | "refine" | "adopt" | "stop" = "rollback", reason = "candidate scope";
      let terminal: Result["status"] | undefined;
      let evaluated: Candidate | undefined;
      try {
        const valid = yield* io(stage + "-scope", async () =>
          await intact(p, dir, frozen, head.commit) && await allowed(p, parentCommit, p.editablePaths) &&
          await git(p, "merge-base", parentCommit, head.commit) === parentCommit);
        if (valid && measured.has(head.tree)) reason = "duplicate tree";
        if (valid && !measured.has(head.tree)) {
          const id = yield* build(head.commit);
          const candidate = { commit: head.commit, tree: head.tree, buildId: id ?? "unbuilt", runs: [] as Run[], rank: [] as number[] };
          state.current = candidate;
          if (!id) {
            action = "refine";
            reason = "build failed";
          } else {
            const quick = yield* measure("fast", candidate, core.caseIds);
            const early = score(policy, targets, quick, fast, undefined,
              previousBest?.runs.filter(r => r.suite === "fast"));
            deltas = early.deltas;
            measured.add(head.tree);
            if (early.hard) reason = "fast hard-gate";
            else {
              const results = yield* measure("full", candidate, all);
              const report = score(policy, targets, results, full, undefined,
                previousBest?.runs.filter(r => r.suite === "full"));
              deltas = [...deltas, ...report.deltas];
              candidate.runs = [...quick, ...results];
              candidate.rank = report.rank;
              evaluated = candidate;
              // A later infrastructure failure must not erase a valid full measurement.
              if (!report.critical && !early.critical && (!previousBest || compareRank(candidate.rank, previousBest.rank) < 0))
                state.best = candidate;
              for (const w of [...early.warnings, ...report.warnings]) warnings.add(stage + " " + w);
              action = report.hard ? "rollback" : "refine";
              reason = [...new Set([...early.failures, ...report.failures])].join(", ");
              if (!reason) {
                if (!(yield* evidence(candidate, "evidence"))) {
                  action = "stop";
                  terminal = "evidence-incomplete";
                  reason = "required evidence missing";
                }
                if (!reason && holdout.length) {
                  const extra = yield* measure("holdout", candidate, holdout);
                  candidate.runs.push(...extra);
                  const gate = score(policy, targets, extra, held, undefined, previousBest?.runs.filter(r => r.suite === "holdout"));
                  deltas.push(...gate.deltas);
                  for (const w of gate.warnings) warnings.add(stage + " holdout " + w);
                  if (gate.failures.length) {
                    action = gate.hard ? "rollback" : "refine";
                    reason = gate.hard ? "holdout hard-gate" : "holdout regression";
                    if (gate.critical) state.best = previousBest;
                  }
                }
                if (!reason) {
                  const diff = yield* io(stage + "-diff", () => git(p, "diff", "--no-ext-diff", "--binary", start.commit, head.commit, "--"));
                  const input = makeBlindReviewInput(p.requirement, diff, [p.buildCommand, evalCommand, evidenceCommand!],
                    [...state.baseline!.runs, ...candidate.runs], proof);
                  for (let attempt = 0; ; attempt++) {
                    const review = yield* invoke("blind", stage + "-blind-" + attempt,
                      "제공한 자료만 독립 검토하세요. Git 이력과 실험 기록은 조회하지 마세요.\n" + JSON.stringify(input), BlindReview);
                    const decision = decideFinal(report, review);
                    if (decision === "inconclusive") {
                      yield* log("blind", "inconclusive", { attempt });
                      if (attempt < p.maxInfraRetries) {
                        state.infraRetries++;
                        if (yield* evidence(candidate, "blind-evidence-" + attempt)) {
                          input.evidence = proof;
                          continue;
                        }
                      }
                      action = "stop";
                      terminal = "verification-blocked";
                      reason = "blind inconclusive";
                    } else {
                      action = decision;
                      if (action === "rollback") state.best = previousBest;
                      reason = action === "adopt" ? "all gates passed" : "blind " + action;
                      for (const f of review.findings) {
                        if (f.severity === "minor") warnings.add(f.location + " " + f.observation);
                      }
                      if (action !== "adopt") feedback = JSON.stringify(review.findings);
                    }
                    break;
                  }
                  yield* check(head.commit);
                  yield* io(stage + "-final-artifacts", () => verifyArtifacts(input.runs));
                }
              }
            }
          }
        }
      } catch (error) {
        if (String(error) !== "Error: candidate changed") throw error;
        action = "rollback";
        terminal = undefined;
        state.best = previousBest;
        reason = "candidate changed";
      }
      const improved = state.best !== previousBest;
      if (action === "adopt") state.accepted = evaluated!;
      if (action === "rollback") yield* rollback();
      state.stale = improved && compareRank(state.best!.rank, previousBest?.rank ?? baseline.rank) < 0 ? 0 : state.stale + 1;
      if (!reason.startsWith("blind ")) feedback = reason;
      yield* ledger(action, reason);
      if (action === "adopt") return yield* finish("verified", reason);
      if (terminal) return yield* finish(terminal, reason);
      const exhausted = budget(state, p);
      if (exhausted) return yield* finish(exhausted, reason);
    }
  } catch (error) {
    return yield* finish(ready ? "verification-blocked" : "blocked", String(error));
  }
}

workflow("perf-verify-loop", {
  version: 1, concurrency: 1, payload: Payload, returns: PerfResult,
  asks: { verification_approval: "신규 검증 자산과 합격 기준 승인" },
}, Effect.fn(runPerformanceExperiment));
