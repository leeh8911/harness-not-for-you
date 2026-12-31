import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { stripTypeScriptTypes } from "node:module";
import test from "node:test";
import { runInNewContext } from "node:vm";

const workflows = process.env.HARNESS_TEST_WORKFLOWS ?? new URL("../workflows/", import.meta.url);
const models = JSON.parse(readFileSync(new URL("../workflows/models.json", import.meta.url), "utf8"));
const source = name => readFileSync(typeof workflows === "string"
  ? `${workflows}/${name}.ts` : new URL(`${name}.ts`, workflows), "utf8");

// Run the workflow body up to the next external action. Each test supplies the
// agent results and human replies for its path; no providers or files are touched.
function start(inputs = {}, workflow = "autonomous-dev") {
  const script = stripTypeScriptTypes(source(workflow));
  const observations = inputs.observations ?? {};
  const stepResult = function* (key) {
    if (key === "tdd-start") return 0;
    const stage = key.slice("evidence-".length);
    const red = stage.includes("red");
    return JSON.stringify({
      stage, directory: "logs", tree: "tree", now: 1, elapsedMs: 1,
      changedFiles: red ? ["a.test.ts"] : stage.includes("green") ? ["a.ts"] : [],
      testFiles: red ? ["a.test.ts"] : [], exitCode: red ? 1 : 0, failure: red ? "expected" : null,
      addedSkip: false, deletedTest: false, removedAssertion: false,
      matchedFailures: red ? ["expected 2", "expected 3"] : [], ...observations[stage],
    });
  };
  let entry;
  const action = (name, options) => (function* () { return yield { name, options }; })();
  const agent = (key, options) => (function* () {
    const [name, model, effort] = key.split("/");
    assert.ok(model && effort, key);
    if (options.model) {
      assert.equal(model, options.model.model);
      assert.equal(effort, options.model.options[0].value);
    } else {
      assert.ok(options.thread);
    }
    return yield { name, options, model, effort, key };
  })();
  agent.try = agent;
  const noop = function* () {};
  const T3 = { workflow: (name, options, body) => {
    assert.equal(name, workflow);
    assert.equal(options.version, workflow === "cross-review" ? 3 : 4);
    entry = body;
  }, step: stepResult, agent, ask: action, title: noop, tags: noop, stop: action };
  const Effect = {
    promise: f => f,
    fn: (generator) => generator,
    all: function* (effects) {
      const values = [];
      for (const effect of effects) values.push(yield* effect);
      return values;
    },
  };
  const Schema = new Proxy({}, { get: () => () => ({}) });
  runInNewContext(script, { T3, Effect, Schema, Option: { isNone: (value) => value === null } });
  const run = entry({ project: "example", task: "original request", context: "original context", autoApprovePlan: true, subject: "sample", symptom: "example", ...inputs });
  let step = run.next();
  return {
    get current() { return step.value; },
    send(name, reply) {
      assert.equal(step.value.name, name);
      if (workflow === "autonomous-dev" && /^(tdd|fix)-/.test(name) && reply.value) {
        const red = name.includes("red"), refactor = name.includes("refactor");
        reply = { ...reply, value: {
          phase: red ? "red" : refactor ? "refactor" : "green", testCommand: "run-tests",
          redKind: red ? "expected" : "none", expectedFailure: red ? "expected 2" : "",
          refactorDecision: refactor ? "no_change" : "none", cause: "none", evidence: "contract",
          testOutputSnippet: "expected 2", failedTests: red ? 1 : 0, passedTests: red ? 1 : 2,
          ...reply.value,
        } };
      }
      step = run.next(reply);
    },
  };
}

const triage = (question = null) => ({
  thread: "interviewer",
  value: {
    intentQuestion: question, difficulty: "standard", riskLevel: "standard", scope: "local", specClarity: "clear",
    riskReasons: [], scopeReasons: [], relevantFiles: [], missingConstraints: [],
    detectedTestCommand: "run-tests", simpleTuningOrCleanup: false, introducesNewRestriction: false,
  },
});
const reply = (choice, reason) => ({ value: { choice, reason } });
const turn = (kind, text) => ({ value: { kind, text } });
const plan = { thread: "planner", value: {
  definitionOfDone: ["tests pass"], outOfScopeFollowUps: [], testCommand: "run-tests",
  blockingQuestions: [], assumptions: [], newlyStoppedCases: [], verificationScenarios: [], tddUnits: [],
} };
const question = { id: "scope", question: "Expand the goal?", affectedPath: "report", alternatives: [], revisesIntent: true };
const audit = (questions) => ({ value: {
  evaluator: "reviewer", newlyStoppedCases: [], unverifiedValues: [], preserveOrOmitWithoutAsking: [],
  blockingQuestions: questions, summary: "reviewed",
} });

test("a clear request uses the original task and context without an interview", () => {
  const run = start();
  run.send("triage-neon", triage());
  assert.equal(run.current.name, "plan-astra");
  assert.match(run.current.options.brief, /original request/);
  assert.match(run.current.options.brief, /original context/);
});

test("a correction and explicit confirmation precede a clean planning handoff", () => {
  const run = start();
  run.send("triage-neon", triage("Question with tentative hypothesis"));
  assert.equal(run.current.options.choices[0].requireReason, true);
  run.send("intent-interview-0", reply("answer", "discarded answer"));
  run.send("interview-turn-0", turn("statement", "first draft"));
  run.send("intent-interview-1", reply("revise", "correct the purpose"));
  assert.match(run.current.options.brief, /correct the purpose/);
  run.send("interview-turn-1", turn("question", "one follow-up"));
  run.send("intent-interview-2", reply("answer", "corrected scope"));
  run.send("interview-turn-2", turn("statement", "approved purpose, goal and exclusions"));
  run.send("intent-interview-3", reply("confirm-and-design"));
  assert.match(run.current.options.brief, /approved purpose/);
  run.send("triage-confirmed-intent", triage());
  assert.equal(run.current.options.thread, undefined);
  for (const [name, value] of [["plan-astra", plan], ["design-review-claude-0", audit([])]]) {
    assert.match(run.current.options.brief, /approved purpose/);
    assert.doesNotMatch(run.current.options.brief, /discarded answer|original request|first draft/);
    run.send(name, value);
  }
  assert.equal(run.current.name, "tdd-red");
  assert.match(run.current.options.brief, /approved purpose/);
});

test("saving the confirmed statement ends the run before planning", () => {
  const run = start();
  run.send("triage-neon", triage("why?"));
  run.send("intent-interview-0", reply("answer", "because"));
  run.send("interview-turn-0", turn("statement", "confirmed requirements"));
  run.send("intent-interview-1", reply("save-and-finish", "docs/intent.md"));
  assert.match(run.current.options.brief, /docs\/intent\.md/);
  assert.match(run.current.options.brief, /confirmed requirements/);
  run.send("save-confirmed-intent", { value: { path: "docs/intent.md" } });
  assert.equal(run.current.status, "intent-confirmed");
  assert.equal(run.current.intentPath, "docs/intent.md");
});

test("withdrawing the interview leaves auto-approved development stopped", () => {
  const run = start();
  run.send("triage-neon", triage("why?"));
  run.send("intent-interview-0", null);
  assert.match(run.current.name, /종료/);
});

test("a material conflict reopens the interview and reclassifies the revised goal", () => {
  const run = start({ astraEffort: "xhigh", astraReason: "incompatible coordinate contracts" });
  run.send("triage-neon", triage());
  assert.equal(run.current.effort, "xhigh");
  run.send("plan-astra", plan);
  run.send("design-review-claude-0", audit([question]));
  run.send("revisit-intent-0", reply("reopen-interview"));
  assert.match(run.current.options.brief, /Expand the goal/);
  run.send("intent-revision-1-triage-neon", triage("which goal?"));
  run.send("intent-revision-1-intent-interview-0", reply("answer", "new goal"));
  run.send("intent-revision-1-interview-turn-0", turn("statement", "revised purpose and goal"));
  run.send("intent-revision-1-intent-interview-1", reply("confirm-and-design"));
  run.send("intent-revision-1-triage-confirmed-intent", triage());
  assert.equal(run.current.name, "intent-revision-1-plan-astra");
  assert.equal(run.current.effort, "high");
  assert.match(run.current.options.brief, /revised purpose and goal/);
});

test("keeping the agreed goal removes the conflicting proposal before TDD", () => {
  const run = start();
  run.send("triage-neon", triage());
  run.send("plan-astra", plan);
  run.send("design-review-claude-0", audit([question]));
  run.send("revisit-intent-0", reply("keep-intent"));
  assert.match(run.current.options.brief, /original request/);
  assert.match(run.current.options.brief, /Expand the goal/);
  run.send("preserve-intent-0", plan);
  assert.equal(run.current.name, "tdd-red");
});

const astra = "gpt-6.3-astra";
const neonModel = "gemini-4-neon";
const phase = { thread: "writer", value: {
  testFiles: [], changedFiles: [], summary: "done",
} };
const verification = (passed = true) => ({ value: {
  reviewer: "independent", summary: "independent", passed, testCommand: "run-tests", scenariosVerified: ["scenario"], unitTestsPassed: true, findings: [], scenariosMissingOrFailed: [],
} });

function expectAstra(run, effort) {
  assert.equal(run.current.model, astra);
  assert.equal(run.current.effort, effort);
  assert.equal(run.current.options.model.options[0].id, "reasoningEffort");
  assert.equal(run.current.options.timeout === undefined, effort === "persistent");
}

function develop(input, profile = {}) {
  const run = start(input);
  const classification = triage();
  Object.assign(classification.value, profile);
  assert.equal(run.current.model, neonModel);
  run.send("triage-neon", classification);
  return run;
}

test("all standalone model blocks match the source registry and use the same effort policy", () => {
  let shared;
  for (const file of ["autonomous-dev", "cross-review", "root-cause-fix"]) {
    const ts = source(file);
    const inline = ts.split("const MODELS = ")[1].split(";")[0];
    assert.deepEqual(JSON.parse(JSON.stringify(runInNewContext(`(${inline})`))), models);
    const policy = ts.replaceAll("\r\n", "\n").split("/* @models-end */")[1].split(/const (?:RiskLevel|Payload) =/)[0];
    shared ??= policy;
    assert.equal(policy, shared);
  }
  assert.equal(models.geminiNeon.model, neonModel);
  assert.equal(models.codexAstra.model, astra);
  assert.equal(models.codexAstra.options[0].value, "medium");
});

test("direct T3 delegation names the option and the driving and approval boundaries", () => {
  const instructions = readFileSync(new URL("../instructions/base.md", import.meta.url), "utf8");
  assert.match(instructions, /target\.options\.reasoningEffort.*작은 후속.*medium.*복잡한 구현.*high/);
  assert.match(instructions, /TF.*시각 동기화.*좌표 계약.*xhigh.*이유/);
  assert.match(instructions, /승인.*max.*ultra.*persistent.*오프라인/);
  assert.match(instructions, /주행.*다른 계열.*실기기.*승인/);
});

test("simple tuning keeps Neon planning and the TDD thread, then Astra verifies independently", () => {
  const run = develop({}, { simpleTuningOrCleanup: true });
  assert.equal(run.current.model, neonModel);
  run.send("plan-neon", plan);
  run.send("design-review-claude-0", audit([]));
  const author = run.current.model;
  run.send("tdd-red", phase);
  assert.equal(run.current.model, author);
  run.send("tdd-green", { outcome: "done", ...phase });
  run.send("tdd-refactor", phase);
  expectAstra(run, "medium");
  run.send("verify-astra-0", verification());
  assert.equal(run.current.status, "verified");
});

test("cross-module work routes to Astra, preserving external design and code reviews", () => {
  const run = develop({ scope: "cross-module" });
  expectAstra(run, "high");
  run.send("plan-astra", plan);
  run.send("design-review-gemini-0", audit([]));
  run.send("tdd-red-claude", phase);
  expectAstra(run, "high");
  run.send("tdd-green-astra", { outcome: "done", ...phase });
  run.send("tdd-refactor-claude", phase);
  run.send("verify-neon-0", verification());
  assert.equal(run.current.status, "verified");
});

test("high-risk work excludes GREEN and REFACTOR providers through two rounds of fixes", () => {
  const run = develop({ riskLevel: "high-risk" });
  expectAstra(run, "high");
  run.send("plan-astra", plan);
  run.send("design-review-claude-0", audit([]));
  run.send("tdd-red-claude", phase);
  expectAstra(run, "high");
  run.send("tdd-green-astra", { outcome: "done", ...phase });
  run.send("tdd-refactor-claude", phase);
  for (const n of [0, 1]) {
    run.send(`verify-neon-${n}`, findings("behavior"));
    run.send(`fix-red-sonnet-${n + 1}`, phaseWith({ regressions: [regression(`B${n + 1}-1`)] }));
    assert.equal(run.current.model, n === 0 ? astra : models.claudeOpus.model);
    run.send(`fix-green-${n + 1}`, phase);
  }
  run.send("verify-neon-2", verification());
  assert.equal(run.current.roundsUsed, 3);
  assert.equal(run.current.status, "verified");
});

function reviewAfterAstraFallback() {
  const run = develop({ riskLevel: "high-risk", planner: "claudeOpus", designReview: "both",
    observations: { "tdd-green": { changedFiles: [] } } });
  run.send("plan-opus", plan);
  run.send("design-review-gemini-0", audit([]));
  run.send("tdd-red-claude", phase);
  run.send("tdd-green-astra", { outcome: "failed", reason: "error" });
  run.send("tdd-green-fallback-opus", phase);
  run.send("tdd-refactor-claude", phase);
  return run;
}

test("failed Astra GREEN hands off to Opus and selects two non-Claude reviewers", () => {
  const run = reviewAfterAstraFallback();
  run.send("verify-neon-0", verification());
  run.send("verify-astra-0", verification());
  assert.equal(run.current.status, "verified");
});

test("a fallback keeps the only standard-risk check independent of both GREEN attempts", () => {
  const run = develop({ difficulty: "hard" });
  expectAstra(run, "high");
  run.send("plan-astra", plan);
  run.send("design-review-claude-0", audit([]));
  run.send("tdd-red-claude", phase);
  run.send("tdd-green-astra", { outcome: "done", value: { failedTests: 1, cause: "implementation" } });
  run.send("tdd-green-fallback-opus", phase);
  run.send("tdd-refactor-claude", phase);
  run.send("verify-neon-0", verification());
  assert.equal(run.current.status, "verified");
});

const opinion = { value: {
  reviewer: "blind", verdict: "approve", criticalRisks: [], missingGaps: [],
  unsupportedRestrictions: [], recommendations: [], evidencePaths: [],
} };

for (const difficulty of [undefined, "standard", "complex", "hard", "exceptional", "long-horizon"]) {
  test(`automatic classification stays within budget for ${difficulty}`, () => {
    const ordinary = !difficulty || difficulty === "standard";
    const run = develop({ project: "autonomous-driving" }, { difficulty });
    expectAstra(run, "high");
    run.send("plan-astra", plan);
    run.send("design-review-claude-0", audit([]));
    if (ordinary) {
      assert.equal(run.current.model, models.claudeSonnet.model);
      run.send("tdd-red", phase);
      run.send("tdd-green", { outcome: "done", ...phase });
      run.send("tdd-refactor", phase);
      expectAstra(run, "medium");
    } else {
      run.send("tdd-red-claude", phase);
      expectAstra(run, "high");
    }
    const review = start({ difficulty }, "cross-review");
    review.send("review-claude-opus", opinion);
    expectAstra(review, ordinary ? "medium" : "high");
    review.send("review-codex-astra", opinion);
    review.send("review-gemini-neon", opinion);
    assert.equal(review.current.name, "synthesize-cross-review");
    const debug = start({ difficulty }, "root-cause-fix");
    if (ordinary) assert.equal(debug.current.model, models.geminiNeon.model);
    else expectAstra(debug, "high");
  });
}

const approved = { astraApproved: true, astraReason: "TF and timestamp conflict",
  difficulty: "long-horizon", offlineCheck: "replay rosbag", completionCriteria: "all assertions pass" };

for (const workflow of ["autonomous-dev", "cross-review", "root-cause-fix"]) {
  test(`${workflow} checks reason, explicit approval and offline criteria before starting`, () => {
    assert.match(start({ astraEffort: "xhigh", astraReason: " " }, workflow).current.name, /astraReason/);
    for (const astraEffort of ["max", "ultra", "persistent"]) {
      assert.match(start({ ...approved, astraApproved: false, astraEffort }, workflow).current.name, /astraApproved/);
    }
    for (const missing of ["offlineCheck", "completionCriteria", "difficulty"]) {
      assert.match(start({ ...approved, astraEffort: "persistent", [missing]: undefined }, workflow).current.name, /오프라인/);
    }
  });
}

for (const astraEffort of ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"]) {
  test(`explicit ${astraEffort} is limited to the intended stage`, () => {
    const input = { ...approved, astraEffort, astraApproved: astraEffort !== "xhigh" };
    const review = start(input, "cross-review");
    review.send("review-claude-opus", opinion);
    expectAstra(review, astraEffort);
    const run = develop(input);
    expectAstra(run, astraEffort === "persistent" ? "high" : astraEffort);
    run.send("plan-astra", plan);
    run.send("design-review-claude-0", audit([]));
    run.send("tdd-red-claude", phase);
    const bounded = ["xhigh", "max", "ultra"].includes(astraEffort) ? "high" : astraEffort;
    expectAstra(run, bounded);
    if (astraEffort === "persistent") assert.match(run.current.options.brief, /replay rosbag/);
    const debug = start({ ...input, autoApproveFix: true }, "root-cause-fix");
    if (astraEffort === "persistent") assert.equal(debug.current.model, models.geminiNeon.model);
    else expectAstra(debug, astraEffort);
    confirmDiagnosis(debug, candidate({ needsUserApproval: true, approvalReason: "manual check" }));
    debug.send("fix-approval", reply("approve"));
    expectAstra(debug, bounded);
    debug.send("apply-fix", { value: execution });
    assert.equal(debug.current.model, models.claudeOpus.model);
  });
}

test("expensive planning does not leak into revisions, implementation or repair", () => {
  const run = develop({ ...approved, astraEffort: "ultra", autoApprovePlan: false });
  expectAstra(run, "ultra");
  run.send("plan-astra", plan);
  run.send("design-review-claude-0", audit([]));
  run.send("approve-plan-0", reply("revise", "include reproduction"));
  expectAstra(run, "high");
  assert.equal(run.current.options.thread, undefined);
  assert.match(run.current.options.brief, /tests pass/);
  run.send("revise-plan-1", plan);
  run.send("approve-plan-1", reply("approve"));
  run.send("tdd-red-claude", phase);
  expectAstra(run, "high");
  run.send("tdd-green-astra", { outcome: "done", ...phase });
  run.send("tdd-refactor-claude", phase);
  run.send("verify-neon-0", findings("behavior"));
  run.send("fix-red-sonnet-1", phaseWith({ regressions: [regression("B1-1")] }));
  expectAstra(run, "high");
});

test("log diagnosis stays with Neon even on a complex fix", () => {
  const run = start({ difficulty: "complex", logPaths: ["logs/trace"], autoApproveFix: true }, "root-cause-fix");
  assert.equal(run.current.model, models.geminiNeon.model);
  confirmDiagnosis(run);
  expectAstra(run, "high");
});

test("a straightforward fix retains Sonnet implementation and an independent Astra check", () => {
  const run = start({ difficulty: "standard", autoApproveFix: true }, "root-cause-fix");
  assert.equal(run.current.model, models.geminiNeon.model);
  confirmDiagnosis(run);
  assert.equal(run.current.model, models.claudeSonnet.model);
  run.send("apply-fix", { value: { ...execution, verifyPassed: false } });
  expectAstra(run, "medium");
  run.send("verify-fix", { value: checked });
  assert.equal(run.current.status, "needs-followup");
});

test("default review and debugging leave approvals intact", () => {
  const review = start({ includeGemini: false }, "cross-review");
  review.send("review-claude-opus", opinion);
  expectAstra(review, "medium");
  review.send("review-codex-astra", opinion);
  assert.equal(review.current.name, "synthesize-cross-review");
  const debug = start({}, "root-cause-fix");
  assert.equal(debug.current.model, models.geminiNeon.model);
  confirmDiagnosis(debug);
  debug.send("fix-approval", null);
  assert.match(debug.current.name, /종료/);
});

const observation = { id: "trace", source: "trace:12", observation: "null at startup", kind: "observation", version: null };
const step = {
  id: "trigger", layer: "workspace_code", phase: "runtime", component: "loader", mechanism: "initialization skipped",
  causedBy: [], evidenceIds: ["trace"], artifacts: [], upstream: null,
};
const candidate = (changes = {}) => ({
  state: "candidate", symptomStepId: "trigger", steps: [step], evidence: [observation],
  rejectedHypotheses: ["configuration matches"], affectedFiles: ["loader.ts"],
  proposedMinimalFix: "initialize loader", liveVerificationPlan: "run CLI and observe startup",
  needsUserApproval: false, approvalReason: null, gaps: [], separateIssues: [], unresolvedInternalCause: null,
  ...changes,
});
const sufficient = { verdict: "sufficient", rationale: "trace matches", rootStepIds: ["trigger"], gaps: [], separateIssues: [] };
const gap = { kind: "read-only", missing: "origin", check: "inspect caller" };
const shallow = { ...sufficient, verdict: "shallow", gaps: [gap], rootStepIds: [] };
const execution = {
  changedFiles: ["loader.ts"], summary: "initialized loader", addressedStepIds: ["trigger"],
  verifyCommand: "run CLI", verifyPassed: true, verifyOutputSnippet: "ready",
  livePathPassed: true, livePathEvidence: "CLI reported ready",
};
const checked = { passed: true, rootCauseAddressed: true, livePathVerified: true, livePathEvidence: "CLI startup recorded",
  unsupportedRestrictionsFound: [], findings: [], summary: "CLI recovered" };
const debugRun = (input = {}) => start({ autoApproveFix: true, ...input }, "root-cause-fix");
function confirmDiagnosis(run, diagnosis = candidate(), review = sufficient) {
  const model = run.current.model;
  assert.equal(run.current.options.runtimeMode, "auto");
  run.send("diagnose", { value: diagnosis });
  assert.notEqual(run.current.model, model);
  assert.equal(run.current.options.interactionMode, "plan");
  assert.equal(run.current.options.runtimeMode, "auto");
  run.send("depth-audit", { value: review });
}
function finish(run, fix = execution, check = checked) {
  run.send("apply-fix", { value: fix });
  assert.equal(run.current.options.interactionMode, "plan");
  assert.equal(run.current.options.runtimeMode, "auto");
  run.send("verify-fix", { value: check });
  return run.current;
}
const artifact = stage => ({ stage, identity: "loader 1.0", evidenceIds: ["trace"] });
const upstream = { search: "release history", fixedIn: null, testedIn: null };
const dependency = { ...step, layer: "thirdparty_dependency", artifacts: [artifact("loaded")], upstream };
const comparison = { ...observation, id: "trial", source: "isolated run", observation: "ready with 2.0", kind: "comparison", version: "2.0" };
const claim = { version: "2.0", evidenceId: "trial" };

test("v4 decodes the workflow and agent contracts with real Effect Schema", async t => {
  // The same contract runs with an available Effect package or the desktop server's bundled namespace.
  function contract(Schema, script, examples, assert, runInNewContext) {
    let definition;
    const T3 = { workflow: (_, options) => { definition = options; } };
    const schemas = runInNewContext(script + "\n({ DiagnosisReport, DepthAudit, Experiment, FixExecution, IndependentCheck })",
      { Schema, T3, Effect: { fn: f => f } });
    const decode = Schema.decodeUnknownSync;
    const payload = { project: "sample", symptom: "crash" };
    decode(definition.payload)(payload);
    decode(definition.payload)({ ...payload, mode: "diagnose-only" });
    assert.throws(() => decode(definition.payload)({ ...payload, mode: "fix-only" }));
    for (const [name, value] of Object.entries(examples.agents)) decode(schemas[name])(value);
    const report = examples.agents.DiagnosisReport;
    for (const invalid of [{}, { ...report, state: "confirmed" }, { ...report, steps: [{ ...report.steps[0], layer: "other" }] }]) {
      assert.throws(() => decode(schemas.DiagnosisReport)(invalid));
    }
    for (const result of examples.results) decode(definition.returns)(result);
    const dev = runInNewContext(examples.devScript + "\n({ Evidence, TddPhaseResult, VerificationReport })",
      { Schema, T3, Effect: { fn: f => f } });
    decode(definition.payload)({ project: "demo", task: "demo", verificationGate: "minor" });
    assert.throws(() => decode(definition.payload)({ project: "demo", task: "demo", verificationGate: "never" }));
    decode(dev.TddPhaseResult)(examples.phase);
    decode(definition.returns)(examples.development);
  }
  const normal = debugRun();
  confirmDiagnosis(normal);
  const only = debugRun({ mode: "diagnose-only" });
  confirmDiagnosis(only);
  const pending = debugRun();
  pending.send("diagnose", { value: candidate({ state: "blocked", gaps: [gap] }) });
  const development = verifyRun();
  development.send("verify-astra-0", verification());
  const examples = {
    devScript: stripTypeScriptTypes(source("autonomous-dev")),
    development: { ...development.current, planSummary: "summary" },
    phase: { ...phase.value, phase: "green", testCommand: "run-tests", passedTests: 1, failedTests: 0,
      evidence: "test", testOutputSnippet: "passed", cause: "none", refactorDecision: "none",
      redKind: "none", expectedFailure: "" },
    agents: { DiagnosisReport: candidate({ steps: [dependency] }), DepthAudit: shallow,
      Experiment: { state: "completed", evidence: [comparison], summary: "compared" },
      FixExecution: execution, IndependentCheck: checked },
    results: [finish(normal), only.current, pending.current],
  };
  const script = stripTypeScriptTypes(source("root-cause-fix"));
  const local = await import("effect/Schema").catch(error => {
    if (error.code !== "ERR_MODULE_NOT_FOUND") throw error;
  });
  if (local?.Literals) return contract(local, script, examples, assert, runInNewContext);
  const desktop = join(process.env.LOCALAPPDATA ?? "", "Programs", "t3code");
  const exe = ["T3 Code (Nightly).exe", "T3 Code.exe"].map(name => join(desktop, name)).find(path => existsSync(path));
  if (!exe) return t.skip("Requires Effect v4 or the T3 desktop runtime");
  execFileSync(exe, ["-e", `
    const fs = require("node:fs");
    const dist = require("node:path").join(process.resourcesPath, "server.asar", "apps", "server", "dist");
    const chunk = fs.readdirSync(dist).find(name => /^Schema-.*\\.mjs$/.test(name));
    const Schema = Object.values(require(require("node:path").join(dist, chunk))).find(v => v?.Literals && v?.decodeUnknownSync);
    const { script, examples } = JSON.parse(fs.readFileSync(0, "utf8"));
    (${contract})(Schema, script, examples, require("node:assert/strict"), require("node:vm").runInNewContext);
  `], { env: { ...process.env, ELECTRON_RUN_AS_NODE: "1" }, input: JSON.stringify({ script, examples }) });
});

test("a v3 payload still fixes and verifies after the independent depth audit", () => {
  const run = debugRun();
  assert.equal(run.current.options.interactionMode, "plan");
  assert.equal(run.current.options.runtimeMode, "auto");
  confirmDiagnosis(run);
  const result = finish(run);
  assert.equal(result.status, "fixed-and-verified");
  assert.equal(result.diagnosisState, "confirmed");
  assert.equal(result.verificationState, "verified");
});

for (const [label, changes] of Object.entries({
  empty: { steps: [], evidence: [] },
  whitespace: { steps: [{ ...step, mechanism: " \t " }] },
  noProof: { evidence: [] },
  missingArtifactProof: { steps: [{ ...dependency, artifacts: [{ ...artifact("loaded"), evidenceIds: ["none"] }] }] },
  duplicateProof: { evidence: [observation, observation] },
  missingCause: { steps: [{ ...step, causedBy: ["none"] }] },
  cycle: { steps: [{ ...step, causedBy: ["other"] }, { ...step, id: "other", causedBy: ["trigger"] }] },
  disconnected: { steps: [step, { ...step, id: "unrelated" }] },
  declaredOnly: { steps: [{ ...dependency, artifacts: [artifact("declared")] }] },
  installedOnly: { steps: [{ ...dependency, artifacts: [artifact("installed")] }] },
  buildOnlyForRuntime: { steps: [{ ...dependency, artifacts: [artifact("build-input"), artifact("build-output")] }] },
  buildWithoutOutput: { steps: [{ ...dependency, phase: "build", artifacts: [artifact("build-input")] }] },
  missingUpstream: { steps: [{ ...dependency, upstream: null }] },
  missingPatch: { steps: [{ ...dependency, upstream: { ...upstream, fixedIn: claim } }] },
  mismatchedPatch: { steps: [{ ...dependency, upstream: { ...upstream, fixedIn: claim } }],
    evidence: [observation, { ...comparison, kind: "upstream-fix", version: "2.1" }] },
  testedOnly: { steps: [{ ...dependency, upstream: { ...upstream, fixedIn: claim } }], evidence: [observation, comparison] },
  unresolvedGap: { gaps: [gap] },
  inconclusive: { state: "inconclusive" },
})) {
  test(`a positive audit cannot override invalid diagnosis: ${label}`, () => {
    const run = debugRun();
    confirmDiagnosis(run, candidate(changes));
    assert.equal(run.current.diagnosisState, "inconclusive");
    assert.equal(run.current.status, "needs-followup");
  });
}

test("diagnosis only preserves separate issues without approval or implementation", () => {
  const run = debugRun({ mode: "diagnose-only", autoApproveFix: false });
  confirmDiagnosis(run, candidate({ separateIssues: ["unrelated crash"] }), { ...sufficient, separateIssues: ["typo"] });
  assert.equal(run.current.status, "diagnosed");
  assert.equal(run.current.verificationState, "not-run");
  assert.deepEqual([...run.current.separateIssues], ["unrelated crash", "typo"]);
});

test("every external layer requires approval, including a build-time dependency", () => {
  for (const layer of ["vendor_code", "thirdparty_dependency", "binary_init_or_build", "os_kernel_or_driver", "external_io_or_sensor"]) {
    const run = debugRun();
    confirmDiagnosis(run, candidate({ steps: [{ ...dependency, layer, phase: "build",
      artifacts: [artifact("build-input"), artifact("build-output")] }] }));
    assert.equal(run.current.name, "fix-approval");
  }
});

test("a private binary can recover while its internal mechanism stays open", () => {
  const run = debugRun();
  const unresolved = { stepId: "trigger", accessLimit: "closed source", nextCheck: "request vendor analysis" };
  confirmDiagnosis(run, candidate({ steps: [{ ...dependency, layer: "vendor_code", upstream: { ...upstream, testedIn: claim } }],
    evidence: [observation, comparison], unresolvedInternalCause: unresolved }));
  run.send("fix-approval", reply("approve"));
  const result = finish(run, execution, { ...checked, rootCauseAddressed: false });
  assert.equal(result.verificationState, "verified");
  assert.equal(result.diagnosisState, "inconclusive");
  assert.equal(result.status, "needs-followup");
  assert.deepEqual(result.unresolvedInternalCause, unresolved);
});

test("a verified upstream fix and the version tested locally may differ", () => {
  const run = debugRun();
  const patch = { id: "patch", source: "release notes", kind: "upstream-fix", version: "1.9", observation: "loader fix shipped" };
  confirmDiagnosis(run, candidate({
    steps: [{ ...dependency, upstream: { ...upstream, fixedIn: { version: "1.9", evidenceId: "patch" }, testedIn: claim } }],
    evidence: [observation, patch, comparison],
  }));
  run.send("fix-approval", reply("approve"));
  assert.equal(finish(run).status, "fixed-and-verified");
});

test("access limits and an inconclusive audit preserve the next check without starting a fix", () => {
  for (const verdict of ["blocked", "inconclusive"]) {
    const run = debugRun();
    confirmDiagnosis(run, candidate(), { ...shallow, verdict });
    assert.equal(run.current.diagnosisState, verdict);
    assert.equal(run.current.gaps[0].check, gap.check);
    assert.equal(run.current.verificationState, "not-run");
  }
});

test("a shallow audit requests a specific check and stops on renumbered evidence", () => {
  const run = debugRun();
  confirmDiagnosis(run, candidate(), shallow);
  assert.match(run.current.options.brief, /inspect caller/);
  run.send("diagnose-1", { value: candidate({ evidence: [{ ...observation, id: "renamed" }],
    steps: [{ ...step, evidenceIds: ["renamed"] }] }) });
  assert.equal(run.current.diagnosisState, "inconclusive");
  assert.equal(run.current.gaps[0].check, "inspect caller");
});

test("unreferenced observations cannot keep a shallow investigation running", () => {
  const run = debugRun();
  confirmDiagnosis(run, candidate(), shallow);
  run.send("diagnose-1", { value: candidate({ evidence: [observation, comparison] }) });
  assert.equal(run.current.diagnosisState, "inconclusive");
});

test("a shared cause is valid in a DAG and must be fixed before the upper layer", () => {
  const diagnosis = candidate({ symptomStepId: "visible", steps: [
    { ...step, id: "visible", causedBy: ["left", "right"] }, { ...step, id: "left", causedBy: ["trigger"] },
    { ...step, id: "right", causedBy: ["trigger"] }, step,
  ] });
  for (const [addressedStepIds, status] of [[["trigger", "visible"], "fixed-and-verified"], [["visible", "trigger"], "needs-followup"]]) {
    const run = debugRun();
    confirmDiagnosis(run, diagnosis);
    assert.equal(finish(run, { ...execution, addressedStepIds }).status, status);
  }
});

test("audit must identify every deepest cause and supply actionable gaps for a retry", () => {
  for (const review of [{ ...sufficient, rootStepIds: ["missing"] }, { ...sufficient, gaps: [gap] },
    { ...shallow, gaps: [] }, { ...shallow, gaps: [{ ...gap, check: " " }] }, { ...sufficient, rationale: " " }]) {
    const run = debugRun();
    confirmDiagnosis(run, candidate(), review);
    assert.equal(run.current.diagnosisState, "inconclusive");
  }
});

const needsTrial = { ...shallow, gaps: [{ ...gap, kind: "isolated-experiment" }] };
test("only approved experiments run in a worktree, followed by fresh diagnosis and audit", () => {
  const run = debugRun();
  confirmDiagnosis(run, candidate({ separateIssues: ["other defect"] }), needsTrial);
  run.send("experiment-approval", reply("approve"));
  assert.equal(run.current.options.workspace.type, "worktree");
  assert.equal(run.current.options.workspace.baseRef, "HEAD");
  run.send("experiment", { value: { state: "completed", evidence: [comparison], summary: "comparison" } });
  assert.match(run.current.options.brief, /ready with 2.0/);
  assert.equal(run.current.options.workspace.type, "root");
  run.send("diagnose-1", { value: candidate({ steps: [{ ...step, causedBy: ["deeper"] },
    { ...step, id: "deeper", mechanism: "wrong call order", evidenceIds: ["trial"] }], evidence: [observation, comparison] }) });
  run.send("depth-audit-1", { value: { ...sufficient, rootStepIds: ["deeper"] } });
  assert.match(run.current.options.brief, /wrong call order/);
  assert.doesNotMatch(run.current.options.brief, /other defect/);
  const result = finish(run);
  assert.equal(result.status, "needs-followup");
  assert.deepEqual([...result.separateIssues], ["other defect"]);
});

test("withdrawn or declined experiment approval never launches an experiment", () => {
  for (const answer of [null, reply("stop")]) {
    const run = debugRun();
    confirmDiagnosis(run, candidate(), needsTrial);
    run.send("experiment-approval", answer);
    assert.equal(run.current.diagnosisState, "blocked");
    assert.equal(run.current.verificationState, "not-run");
  }
});

test("a trial that cannot isolate or only repeats existing evidence ends the investigation", () => {
  for (const state of ["blocked", "completed"]) {
    const run = debugRun();
    confirmDiagnosis(run, candidate(), needsTrial);
    run.send("experiment-approval", reply("approve"));
    run.send("experiment", { value: { state, evidence: [observation], summary: "nothing new" } });
    assert.equal(run.current.diagnosisState, state === "blocked" ? "blocked" : "inconclusive");
    assert.equal(run.current.verificationState, "not-run");
  }
});

test("command success cannot replace evidence on the requested live path", () => {
  for (const [fix, check] of [[{ livePathPassed: false }, {}], [{ livePathEvidence: " " }, {}],
    [{}, { livePathVerified: false }], [{}, { livePathEvidence: "" }]]) {
    const run = debugRun();
    confirmDiagnosis(run);
    const result = finish(run, { ...execution, ...fix }, { ...checked, ...check });
    assert.equal(result.status, "needs-followup");
    assert.equal(result.verificationState, "unverified");
  }
});

test("delegated implementation is followed by a blind cross-provider check", () => {
  const instructions = readFileSync(new URL("../instructions/base.md", import.meta.url), "utf8");
  assert.match(instructions, /별도 요청이 없어도.*다른 계열.*독립 검증.*delegate_task/);
  assert.match(instructions, /블라인드.*원본 요구사항.*git diff.*명령.*통과 주장.*설계 해설.*가린다/);
});

test("the verifier gets requirements and user decisions, not the design or implementer narrative", () => {
  const run = develop({ autoApprovePlan: false }, { simpleTuningOrCleanup: true });
  const designed = { ...plan, value: { ...plan.value,
    summary: "SECRET summary", architectureDecisions: "SECRET architecture",
    assumptions: ["SECRET assumption"], definitionOfDone: ["SECRET done"],
    verificationScenarios: [{ id: "S1", title: "SECRET scenario", category: "unit",
      preconditions: "p", action: "a", expectedOutcome: "e" }],
  } };
  run.send("plan-neon", designed);
  run.send("design-review-claude-0", audit([{ ...question, question: "Keep the old column?",
    alternatives: ["keep column", "drop column"], recommended: "SECRET recommended",
    tradeoff: "SECRET tradeoff", revisesIntent: false }]));
  run.send("resolve-gaps-0", reply("answer", "1: 2"));
  run.send("incorporate-gap-answers-1", designed);
  run.send("approve-plan-0", reply("revise", "also cover empty input"));
  run.send("revise-plan-1", designed);
  run.send("approve-plan-1", reply("approve"));
  const report = { ...phase, value: { ...phase.value, summary: "SECRET report",
    testOutputSnippet: "SECRET output", testFiles: ["a.test.ts"], changedFiles: ["a.ts"] } };
  run.send("tdd-red", phase);
  run.send("tdd-green", { outcome: "done", ...report });
  run.send("tdd-refactor", report);

  assert.equal(run.current.name, "verify-astra-0");
  const { brief } = run.current.options;
  for (const expected of ["original request", "original context", "Keep the old column?",
    "(1) keep column / (2) drop column", "답변: 1: 2", "also cover empty input", "run-tests", "a.test.ts", "a.ts", "git diff HEAD"]) {
    assert.ok(brief.includes(expected), expected);
  }
  assert.doesNotMatch(brief, /SECRET/);
});

test("the fix verifier never sees the implementer's success report or planned fix", () => {
  const run = debugRun({ logPaths: ["logs/trace"], verifyCommand: "run CLI" });
  confirmDiagnosis(run);
  run.send("apply-fix", { value: { ...execution, summary: "SECRET summary",
    verifyOutputSnippet: "SECRET output", livePathEvidence: "SECRET evidence" } });

  assert.equal(run.current.name, "verify-fix");
  const { brief } = run.current.options;
  for (const expected of ["example", "logs/trace", "run CLI", "initialization skipped", "loader.ts", "git diff HEAD"]) {
    assert.ok(brief.includes(expected), expected);
  }
  assert.doesNotMatch(brief, /SECRET|verifyPassed|livePathPassed|initialize loader|run CLI and observe startup/);
});

for (const extra of [{ astraEffort: "persistent" }, {}]) {
  const label = extra.astraEffort ?? "default effort";
  test(`the user's offline check and completion criteria reach both verifiers (${label})`, () => {
    const input = { ...approved, ...extra };

    const run = develop(input);
    run.send("plan-astra", plan);
    run.send("design-review-claude-0", audit([]));
    run.send("tdd-red-claude", phase);
    run.send("tdd-green-astra", { outcome: "done", ...phase });
    run.send("tdd-refactor-claude", phase);
    assert.equal(run.current.name, "verify-neon-0");
    assert.match(run.current.options.brief, /replay rosbag/);
    assert.match(run.current.options.brief, /all assertions pass/);

    const debug = debugRun(input);
    confirmDiagnosis(debug);
    debug.send("apply-fix", { value: execution });
    assert.equal(debug.current.name, "verify-fix");
    assert.match(debug.current.options.brief, /replay rosbag/);
    assert.match(debug.current.options.brief, /all assertions pass/);
  });
}

test("delegated defaults reach the verifier as bare options, without the designer's reasoning", () => {
  const run = develop({}, { simpleTuningOrCleanup: true });
  const gap = (id, recommended) => ({ ...question, id, question: `${id}?`, revisesIntent: false,
    alternatives: [`${id} keep`, `${id} keep all`, `${id} drop`], recommended, tradeoff: "SECRET tradeoff" });
  run.send("plan-neon", plan);
  run.send("design-review-claude-0", audit([
    gap("exact", "exact keep is unsafe. Use the last option instead."),
    gap("same", "same keep all"),
    gap("spacing", "  Spacing   KEEP "),
    gap("explained", "explained keep all because SECRET reason"),
    gap("separated", "separated keep: SECRET reason"),
    gap("paraphrased", "SECRET free-form advice"),
    gap("none", null),
  ]));
  run.send("resolve-gaps-0", reply("proceed-with-defaults"));
  run.send("apply-deferred-gaps-0", plan);
  run.send("tdd-red", phase);
  run.send("tdd-green", { outcome: "done", ...phase });
  run.send("tdd-refactor", phase);

  assert.equal(run.current.name, "verify-astra-0");
  const { brief } = run.current.options;
  assert.match(brief, /same\? -> same keep all\n/);
  assert.match(brief, /spacing\? -> spacing keep\n/);
  for (const id of ["exact", "explained", "separated", "paraphrased", "none"]) {
    assert.ok(brief.includes(`${id}? -> 기본값 위임 (선택지: ${id} keep / ${id} keep all / ${id} drop)`), id);
  }
  assert.doesNotMatch(brief, /is unsafe/);
  assert.doesNotMatch(brief, /SECRET/);
});

function redRun(inputs = {}) {
  const run = develop(inputs);
  assert.match(run.current.options.brief, /최소 테스트/);
  run.send("plan-astra", plan);
  assert.match(run.current.options.brief, /중복·누락/);
  run.send("design-review-claude-0", audit([]));
  return run;
}
const phaseWith = value => ({ ...phase, value: { ...phase.value, ...value } });
const regression = (id, previousId = null, failureLine = "expected 2") => ({ id, previousId, failureLine });
function refactorRun(inputs = {}) {
  const run = redRun(inputs);
  run.send("tdd-red", phase);
  run.send("tdd-green", { outcome: "done", ...phase });
  return run;
}
function verifyRun(inputs = {}) {
  const run = refactorRun(inputs);
  run.send("tdd-refactor", phase);
  return run;
}
function findings(category, severity = "major", fields = {}) {
  return { value: { ...verification().value, findings: [{ category, severity, description: "issue" }], ...fields } };
}

test("RED distinguishes intended failure, broken setup and justified existing behavior", () => {
  for (const failure of ["environment", "unexpected", "mutated", null]) {
    const run = redRun({ observations: { "tdd-red": { failure, exitCode: failure ? 1 : 0 } } });
    run.send("tdd-red", phase);
    assert.match(run.current.name, /tdd-red/);
  }
  for (const redKind of ["characterization", "already_satisfied"]) {
    const run = redRun({ observations: { "tdd-red": { failure: null, exitCode: 0 } } });
    run.send("tdd-red", phaseWith({ redKind, passedTests: 2, failedTests: 0 }));
    assert.equal(run.current.name, "tdd-green");
  }
});

test("a real GREEN failure needs a successful fallback and tests cannot change in GREEN", () => {
  const run = redRun({ observations: { "tdd-green": { failure: "unexpected", exitCode: 1 } } });
  run.send("tdd-red", phase);
  run.send("tdd-green", { outcome: "done", ...phase });
  run.send("tdd-green-fallback", phaseWith({ failedTests: 1 }));
  assert.match(run.current.name, /fallback.*중단/);
  const weakened = redRun({ observations: { "tdd-green": { testFiles: ["test.py"] } } });
  weakened.send("tdd-red", phase);
  weakened.send("tdd-green", { outcome: "done", ...phase });
  assert.match(weakened.current.name, /scope/);
});

for (const cause of ["implementation", "coupled_test", "unknown", "environment"]) {
  test("REFACTOR recovery is scoped and bounded for " + cause, () => {
    const coupled = cause === "coupled_test";
    const inputs = { observations: {
      "tdd-refactor": { failure: "unexpected", exitCode: 1, changedFiles: ["a.ts"] },
      "tdd-recovery": coupled ? { changedFiles: ["test.py"], testFiles: ["test.py"], removedAssertion: true } : { changedFiles: ["a.ts"] },
    } };
    const failed = phaseWith({ failedTests: 1, cause, refactorDecision: "changed" });
    const run = refactorRun(inputs);
    run.send("tdd-refactor", failed);
    if (["unknown", "environment"].includes(cause)) {
      assert.match(run.current.name, /중단/);
      return;
    }
    assert.match(run.current.options.brief, coupled ? /테스트만/ : /코드만/);
    run.send("tdd-recovery", phase);
    if (coupled) assert.match(run.current.options.brief, /tdd-recovery.diff/);
    run.send("verify-astra-0", verification());
    assert.equal(run.current.recovery, cause);
    const retry = refactorRun(inputs);
    retry.send("tdd-refactor", failed);
    retry.send("tdd-recovery", phaseWith({ failedTests: 1, cause }));
    assert.match(retry.current.name, /tdd-recovery.*중단/);
  });
}

test("the gate is blind, keeps nonblocking findings and rejects missing scenarios", () => {
  for (const [verificationGate, severity] of [["blocker", "major"], [undefined, "minor"]]) {
    const run = verifyRun({ verificationGate });
    assert.doesNotMatch(run.current.options.brief, /blocker|major|minor|verificationGate/);
    assert.match(run.current.options.brief, /단언 약화.*코드 중복/);
    run.send("verify-astra-0", findings("behavior", severity));
    assert.equal(run.current.status, "verified");
    assert.equal(run.current.findings.length, 1);
    assert.equal(run.current.firstVerificationPassed, true);
  }
  const unverified = verifyRun({ verificationGate: "blocker" });
  unverified.send("verify-astra-0", findings("behavior", "minor", { scenariosVerified: [] }));
  assert.equal(unverified.current.name, "verification-unresolved");
  const failed = verifyRun({ verificationGate: "blocker" });
  failed.send("verify-astra-0", findings("behavior", "minor", {
    scenariosMissingOrFailed: ["wrong result"], scenariosFailed: ["wrong result"],
  }));
  failed.send("fix-red-sonnet-1", phaseWith({ failedTests: 0 }));
  assert.match(failed.current.name, /fix-red.*중단/);
});

test("behavior requires a regression test while other fixes use one direct correction", () => {
  for (const category of ["behavior", "structure", "static", "test_quality"]) {
    const quality = category === "test_quality";
    const run = verifyRun({ verificationGate: "minor", observations: {
      "fix-green-1": quality ? { changedFiles: ["test.py"], testFiles: ["test.py"] } : {},
    } });
    run.send("verify-astra-0", findings(category, "minor"));
    if (category === "behavior") run.send("fix-red-sonnet-1", phaseWith({ regressions: [regression("B1-1")] }));
    assert.equal(run.current.name, "fix-green-1");
    assert.match(run.current.options.brief, quality ? /해당 테스트만/ : /테스트를 변경하지/);
    run.send("fix-green-1", phase);
    run.send("verify-astra-1", verification());
    assert.equal(run.current.fixes, 1);
    assert.equal(run.current.firstVerificationPassed, false);
    assert.equal(run.current.findings.length, 1);
  }
  const run = verifyRun();
  run.send("verify-astra-0", findings("structure"));
  run.send("fix-green-1", phaseWith({ failedTests: 1 }));
  assert.match(run.current.name, /fix-green.*중단/);
});

test("static reporting and new-only exceptions have distinct outcomes", () => {
  for (const staticMode of ["report", "new-only"]) {
    const run = verifyRun({ staticMode, observations: {
      "tdd-refactor": { staticMode, staticStatus: "new", newWarnings: 1 },
    } });
    run.send("verify-astra-0", verification());
    if (staticMode === "new-only") {
      run.send("static-exception-0", reply("allow", "approved"));
      assert.equal(run.current.evidence.find(r => r.stage === "tdd-refactor").exception, "approved");
    }
    assert.equal(run.current.status, "verified");
  }
});

test("new-only stays blocked without a reason and repairs static issues without a RED round", () => {
  const observations = { "tdd-refactor": { staticMode: "new-only", staticStatus: "new", newWarnings: 1 },
    "fix-green-1": { staticMode: "new-only", staticStatus: "clean", newWarnings: 0 } };
  const blocked = verifyRun({ maxFixRounds: 0, observations });
  blocked.send("verify-astra-0", verification());
  blocked.send("static-exception-0", reply("allow", " "));
  assert.match(blocked.current.name, /차단/);
  const repaired = verifyRun({ observations });
  repaired.send("verify-astra-0", verification());
  repaired.send("static-exception-0", reply("fix"));
  repaired.send("fix-green-1", phase);
  repaired.send("verify-astra-1", verification());
  assert.equal(repaired.current.status, "verified");
  assert.equal(repaired.current.firstVerificationPassed, false);
});

test("the orchestrator applies severity independently and requires a real correction", () => {
  const run = verifyRun();
  run.send("verify-astra-0", findings("structure", "minor", { passed: false }));
  assert.equal(run.current.status, "verified");
  const quality = verifyRun();
  quality.send("verify-astra-0", findings("test_quality"));
  quality.send("fix-green-1", phase);
  assert.match(quality.current.name, /scope|test-evidence/);
});

test("REFACTOR allows evidence-backed deferral and stops test changes outside recovery", () => {
  const run = refactorRun();
  run.send("tdd-refactor", phaseWith({ refactorDecision: "deferred", evidence: "unrelated code" }));
  assert.equal(run.current.name, "verify-astra-0");
  const changed = refactorRun({ observations: { "tdd-refactor": { testFiles: ["test.py"] } } });
  changed.send("tdd-refactor", phase);
  assert.match(changed.current.name, /scope/);
});

test("default gap answers preserve the independent test strategy audit", () => {
  const run = develop({});
  assert.match(run.current.options.brief, /cmd\.exe/);
  run.send("plan-astra", plan);
  const checked = audit([{ ...question, revisesIntent: false }]);
  checked.value.preserveOrOmitWithoutAsking = ["cover empty inputs without another mock"];
  run.send("design-review-claude-0", checked);
  run.send("resolve-gaps-0", reply("proceed-with-defaults"));
  assert.match(run.current.options.brief, /cover empty inputs without another mock/);
});

test("compilation failures are not RED and need evidence of a code regression for recovery", () => {
  const broken = { failure: "build", exitCode: 1, changedFiles: ["a.ts"] };
  const red = redRun({ observations: { "tdd-red": { ...broken, changedFiles: ["a.test.ts"] } } });
  red.send("tdd-red", phaseWith({ cause: "implementation" }));
  assert.match(red.current.name, /중단/);
  for (const cause of ["implementation", "unknown", "environment"]) {
    const run = refactorRun({ observations: { "tdd-refactor": broken } });
    run.send("tdd-refactor", phaseWith({ cause, refactorDecision: "changed", passedTests: 0, failedTests: 0 }));
    if (cause === "implementation") assert.equal(run.current.name, "tdd-recovery");
    else assert.match(run.current.name, /중단/);
  }
  const run = redRun({ observations: { "tdd-green": broken } });
  run.send("tdd-red", phase);
  run.send("tdd-green", { outcome: "done", ...phaseWith({ cause: "implementation", passedTests: 0, failedTests: 0 }) });
  assert.equal(run.current.name, "tdd-green-fallback");
});

test("a command discrepancy is unresolved verification, not a regression", () => {
  const run = verifyRun();
  const report = verification();
  report.value.testCommand += " && lint";
  run.send("verify-astra-0", report);
  assert.equal(run.current.name, "verification-unresolved");
  run.send("verification-unresolved", reply("accept"));
  assert.equal(run.current.status, "accepted-with-findings");
});

test("missing coverage and duplicate cases can be corrected with passing tests only", () => {
  for (const type of ["missing", "duplicate"]) {
    const run = verifyRun({ observations: {
      "fix-red-1": { exitCode: 0, failure: null },
      "fix-green-1": { changedFiles: ["test.py"], testFiles: ["test.py"] },
    } });
    const report = type === "missing" ? verification(false) : findings("test_quality");
    if (type === "missing") report.value.scenariosMissingOrFailed.push("empty input");
    run.send("verify-astra-0", report);
    if (type === "missing") {
      run.send("fix-red-sonnet-1", phaseWith({ passedTests: 3, failedTests: 0, redKind: "already_satisfied" }));
    } else {
      run.send("fix-green-1", phaseWith({ passedTests: 1, evidence: "same assertions in table" }));
    }
    run.send("verify-astra-1", verification());
    assert.equal(run.current.status, "verified");
  }
});

test("baseline failures and unplanned production edits cannot become RED", () => {
  const run = redRun({ observations: { baseline: { failure: "preexisting", exitCode: 1 } } });
  assert.match(run.current.name, /baseline.*preexisting/);
  const edited = redRun({ observations: {
    baseline: { failure: "empty", exitCode: 5 },
    "tdd-red": { changedFiles: ["a.test.ts", "a.ts"] },
  } });
  edited.send("tdd-red", phaseWith({ declarationFiles: ["a.ts"] }));
  assert.match(edited.current.name, /scope/);
});

test("an interrupted GREEN with partial, uncompilable code gets exactly one fallback", () => {
  const broken = { failure: "build", changedFiles: ["source.cpp"], exitCode: 1 };
  const run = redRun({ observations: { "tdd-green": broken, "tdd-green-fallback": broken } });
  run.send("tdd-red", phase);
  run.send("tdd-green", { outcome: "failed", reason: "timeout" });
  run.send("tdd-green-fallback", phaseWith({ cause: "implementation", passedTests: 0, failedTests: 0 }));
  assert.match(run.current.name, /fallback.*중단/);
});

test("CMake test registration at either RED does not lock the entire shared build file", () => {
  const registration = { changedFiles: ["CMakeLists.txt", "test.cpp"], testFiles: ["test.cpp"],
    registrationFiles: ["CMakeLists.txt"] };
  const run = verifyRun({ observations: { "tdd-red": registration, "fix-red-1": registration,
    "tdd-green": { changedFiles: ["CMakeLists.txt"] } } });
  run.send("verify-astra-0", findings("behavior"));
  run.send("fix-red-sonnet-1", phaseWith({ regressions: [regression("B1-1")] }));
  run.send("fix-green-1", phase);
  run.send("verify-astra-1", verification());
  assert.equal(run.current.status, "verified");
  assert.equal(run.current.testFiles.includes("CMakeLists.txt"), false);
});

test("failed coverage becomes RED within the same fix round", () => {
  const run = verifyRun();
  const gap = verification(false);
  gap.value.scenariosMissingOrFailed.push("empty input");
  run.send("verify-astra-0", gap);
  run.send("fix-red-sonnet-1", phase);
  run.send("fix-green-1", phase);
  run.send("verify-astra-1", verification());
  assert.equal(run.current.fixes, 1);
});

test("unreproduced behavior requires a user decision, not a spurious code edit", () => {
  const run = verifyRun({ observations: { "fix-red-1": { failure: null, exitCode: 0 } } });
  run.send("verify-astra-0", findings("behavior"));
  run.send("fix-red-sonnet-1", phaseWith({ redKind: "already_satisfied", failedTests: 0, passedTests: 3 }));
  run.send("verification-unresolved", reply("accept"));
  assert.equal(run.current.status, "accepted-with-findings");
  assert.equal(run.current.roundsUsed, 1);
});

test("command formatting never prevents a demonstrated blocker from being repaired", () => {
  for (const command of ["run-tests ", "run-tests && lint"]) {
    const run = verifyRun();
    run.send("verify-astra-0", findings("behavior", "blocker", { testCommand: command }));
    assert.equal(run.current.name, "fix-red-sonnet-1");
  }
  const run = verifyRun();
  run.send("verify-astra-0", findings("test_quality", "minor", { testCommand: "  run-tests " }));
  assert.equal(run.current.status, "verified");
});

test("test consolidation requires an actual surviving changed test and an explanation", () => {
  for (const kept of [false, true]) {
    const files = kept ? ["a.test.ts", "b.test.ts"] : ["a.test.ts"];
    const run = verifyRun({ observations: { "fix-green-1": {
      deletedTest: true, deletedTestFiles: ["a.test.ts"], changedFiles: files, testFiles: files,
    } } });
    run.send("verify-astra-0", findings("test_quality"));
    run.send("fix-green-1", phaseWith({ passedTests: 1, evidence: "moved both cases to b.test.ts" }));
    if (kept) assert.equal(run.current.name, "verify-astra-1");
    else assert.match(run.current.name, /scope/);
  }
});

test("coverage and consolidation share one test repair with the same evidence checks", () => {
  for (const kept of [true, false]) {
    const files = kept ? ["old.test.ts", "merged.test.ts"] : ["old.test.ts"];
    const run = verifyRun({ observations: { "fix-red-1": {
      changedFiles: files, testFiles: files, deletedTest: true, deletedTestFiles: ["old.test.ts"],
      exitCode: 0, failure: null,
    } } });
    run.send("verify-astra-0", findings("test_quality", "major", { scenariosMissingOrFailed: ["empty input"] }));
    run.send("fix-red-sonnet-1", phaseWith({
      redKind: "already_satisfied", passedTests: 1, failedTests: 0,
      evidence: "empty input and both previous cases now run in merged.test.ts",
    }));
    if (!kept) {
      assert.match(run.current.name, /scope/);
      continue;
    }
    run.send("verify-astra-1", verification());
    assert.equal(run.current.fixes, 1);
  }
});

test("an unreproduced behavior leaves actionable structural and static repairs in scope", () => {
  for (const category of ["structure", "static"]) {
    const run = verifyRun({ observations: { "fix-red-1": { failure: null, exitCode: 0 } } });
    const report = findings("behavior");
    report.value.findings[0].description = "unconfirmed behavior";
    report.value.findings.push({ category, severity: "major", description: "actionable repair" });
    run.send("verify-astra-0", report);
    run.send("fix-red-sonnet-1", phaseWith({ redKind: "already_satisfied", failedTests: 0, passedTests: 3 }));
    assert.equal(run.current.name, "fix-green-1");
    assert.match(run.current.options.brief, /actionable repair/);
    assert.doesNotMatch(run.current.options.brief, /unconfirmed behavior/);
    run.send("fix-green-1", phaseWith({ passedTests: 3 }));
    run.send("verify-astra-1", verification());
    run.send("verification-unresolved", reply("accept"));
    assert.equal(run.current.status, "accepted-with-findings");
    assert.equal(run.current.roundsUsed, 2);
    assert.equal(run.current.fixes, 1);
  }
});

test("unparsed static output is reported and cannot silently pass new-only", () => {
  for (const staticMode of ["new-only", "report"]) {
    const run = verifyRun({ observations: {
      "tdd-refactor": { staticMode, staticStatus: "unparsed", newWarnings: null },
    } });
    run.send("verify-astra-0", verification());
    if (staticMode === "new-only") {
      assert.equal(run.current.name, "static-exception-0");
      run.send("static-exception-0", reply("stop"));
      assert.match(run.current.name, /통과하지 못했습니다/);
    } else {
      assert.equal(run.current.status, "verified");
      assert.equal(run.current.evidence.at(-2).staticStatus, "unparsed");
    }
  }
});

test("coverage and same-file consolidation require a quality finding and evidence", () => {
  for (const mode of ["supported", "no-reason", "no-quality-finding"]) {
    const run = verifyRun({ observations: { "fix-red-1": {
      changedFiles: ["test_a.py"], testFiles: ["test_a.py"], exitCode: 0, failure: null,
    } } });
    const report = findings("test_quality", "major", { scenariosMissingOrFailed: ["empty input"] });
    if (mode === "no-quality-finding") report.value.findings = [];
    run.send("verify-astra-0", report);
    run.send("fix-red-sonnet-1", phaseWith({ redKind: "already_satisfied", passedTests: 1, failedTests: 0,
      evidence: mode === "no-reason" ? "" : "Both cases and empty input use the same table assertions." }));
    if (mode === "supported") {
      run.send("verify-astra-1", verification());
      assert.equal(run.current.status, "verified");
    } else assert.match(run.current.name, /중단/);
  }
});

test("a later reproduced and repaired finding clears only the matching dispute", () => {
  for (const another of [null, "finding", "scenario"]) {
    const run = verifyRun({ observations: { "fix-red-1": { failure: null, exitCode: 0 } } });
    const failed = another === "scenario" ? ["wrong result", "separate issue"] : ["wrong result"];
    const first = findings("behavior", "major", { scenariosFailed: failed, scenariosMissingOrFailed: failed });
    first.value.findings.push({ category: "structure", severity: "major", description: "duplicate paths" });
    if (another === "finding") first.value.findings.push({ category: "behavior", severity: "major", description: "separate issue" });
    run.send("verify-astra-0", first);
    run.send("fix-red-sonnet-1", phaseWith({ redKind: "already_satisfied", failedTests: 0, passedTests: 3 }));
    run.send("fix-green-1", phaseWith({ passedTests: 3 }));
    run.send("verify-astra-1", findings("behavior", "major", {
      scenariosFailed: ["wrong result"], scenariosMissingOrFailed: ["wrong result"],
    }));
    run.send("fix-red-sonnet-2", phaseWith({ passedTests: 3, failedTests: 2, testOutputSnippet: "expected 2\nexpected 3",
      regressions: [regression("B2-1", "B1-1"), regression("B2-2", another === "scenario" ? "B1-3" : "B1-2", "expected 3")] }));
    run.send("fix-green-2", phaseWith({ passedTests: 5 }));
    run.send("verify-astra-2", verification());
    if (another) {
      assert.equal(run.current.name, "verification-unresolved");
      assert.equal(run.current.options.data.unreproduced.length, 1);
      assert.match(JSON.stringify(run.current.options.data.unreproduced), /separate issue/);
      run.send("verification-unresolved", reply("accept"));
    }
    assert.equal(run.current.status, another ? "accepted-with-findings" : "verified");
    assert.equal(run.current.fixes, 2);
    assert.equal(run.current.findings.length, another === "finding" ? 4 : 3);
  }
});

function disputedBehavior({ scenario = false, second = false } = {}) {
  const run = verifyRun({ observations: { "fix-red-1": { failure: null, exitCode: 0 } } });
  const first = findings("structure");
  if (scenario) {
    first.value.scenariosMissingOrFailed = ["wrong total"];
    first.value.scenariosFailed = ["wrong total"];
  } else first.value.findings.push({ category: "behavior", severity: "major", location: "src/a.ts:42", description: "wrong total" });
  if (second) first.value.findings.push({ category: "behavior", severity: "major", description: "wrong tax" });
  run.send("verify-astra-0", first);
  assert.match(run.current.options.brief, /B1-1/);
  run.send("fix-red-sonnet-1", phaseWith({ redKind: "already_satisfied", failedTests: 0, passedTests: 3 }));
  run.send("fix-green-1", phaseWith({ passedTests: 3 }));
  assert.doesNotMatch(run.current.options.brief, /B1-1|wrong total|wrong tax|verificationGate/);
  return run;
}

test("stable IDs connect rerun evidence across moved lines, rewording and scenario-to-finding changes", () => {
  for (const [scenario, location, description] of [
    [false, "src/a.ts:38", "wrong total"],
    [false, "src/a.ts:42", "total is wrong"],
    [true, "src/a.ts:38", "total is wrong"],
  ]) {
    const run = disputedBehavior({ scenario });
    const report = findings("behavior");
    Object.assign(report.value.findings[0], { location, description });
    run.send("verify-astra-1", report);
    assert.match(run.current.options.brief, /B1-1/);
    assert.match(run.current.options.brief, /B2-1/);
    run.send("fix-red-sonnet-2", phaseWith({ passedTests: 3, regressions: [regression("B2-1", "B1-1")] }));
    run.send("fix-green-2", phaseWith({ passedTests: 4 }));
    run.send("verify-astra-2", verification());
    assert.equal(run.current.status, "verified");
    const proof = run.current.evidence.find(row => row.stage === "fix-red-2").regressions[0];
    assert.equal(proof.previousId, "B1-1");
    assert.equal(proof.failureLine, "expected 2");
  }
});

test("a partial RED only authorizes and clears the item with a matching failure", () => {
  const run = disputedBehavior({ second: true });
  const report = findings("behavior");
  report.value.findings[0].description = "wrong tax";
  report.value.findings.push({ category: "behavior", severity: "major", location: "src/a.ts:42", description: "wrong total" });
  run.send("verify-astra-1", report);
  run.send("fix-red-sonnet-2", phaseWith({ passedTests: 3, regressions: [
    regression("B2-1", "B1-2", ""), regression("B2-2", "B1-1"),
  ] }));
  assert.doesNotMatch(run.current.options.brief, /wrong tax/);
  assert.match(run.current.options.brief, /wrong total/);
  run.send("fix-green-2", phaseWith({ passedTests: 4 }));
  run.send("verify-astra-2", verification());
  assert.equal(run.current.name, "verification-unresolved");
  const remaining = run.current.options.data.unreproduced;
  assert.equal(remaining.length, 1);
  assert.equal(remaining[0].id, "B1-2");
  assert.match(remaining[0].issue, /wrong tax/);
});

test("unmatched log lines, unknown IDs and reusing one failure cannot clear disputed items", () => {
  for (const regressions of [
    [regression("B2-1", "B1-1", "invented")],
    [regression("B2-1", "B1-9")],
    [regression("B2-9", "B1-1")],
    [regression("B2-1", "B1-1"), regression("B2-2", "B1-2")],
  ]) {
    const run = disputedBehavior({ second: true });
    const report = findings("behavior");
    report.value.findings.push({ category: "behavior", severity: "major", description: "tax" });
    run.send("verify-astra-1", report);
    run.send("fix-red-sonnet-2", phaseWith({ passedTests: 3, regressions, testOutputSnippet: "expected 2\ninvented" }));
    assert.match(run.current.name, /중단/);
  }
});

test("ANSI styling does not change the required RED line or allow its reuse", () => {
  const colored = "\x1b[31mexpected\x1b[0m 2";
  for (const duplicate of [false, true]) {
    const run = verifyRun();
    const report = findings("behavior");
    const regressions = [regression("B1-1", null, duplicate ? colored : "expected 2")];
    if (duplicate) {
      report.value.findings.push({ category: "behavior", severity: "major", description: "different" });
      regressions.push(regression("B1-2"));
    }
    run.send("verify-astra-0", report);
    run.send("fix-red-sonnet-1", phaseWith({ regressions, testOutputSnippet: colored }));
    if (duplicate) assert.match(run.current.name, /중단/);
    else assert.equal(run.current.name, "fix-green-1");
  }
});

function duplicateReport() {
  const report = findings("behavior", "major", { scenariosFailed: ["wrong total"], scenariosMissingOrFailed: ["wrong total"] });
  Object.assign(report.value.findings[0], { description: "total is wrong", location: "src/a.ts:42" });
  return report;
}

function duplicateReviewerReports(extraFinding = false) {
  const run = reviewAfterAstraFallback();
  // Both reports use the same self-reported reviewer name.
  const report = (scenario, description) => findings("behavior", "major", {
    passed: false, scenariosFailed: [scenario], scenariosMissingOrFailed: [scenario],
    findings: [{ category: "behavior", severity: "major", description, location: "src/a.ts:42" }],
  });
  const neon = report("wrong total", "wrong total");
  const astra = report("total wrong", "total is wrong");
  if (extraFinding) astra.value.findings.push({ category: "behavior", severity: "major", description: "wrong tax" });
  run.send("verify-neon-0", neon);
  run.send("verify-astra-0", astra);
  return run;
}

test("one RED line covers explicitly grouped duplicate reports from both independent reviewers", () => {
  for (const extra of [false, true]) {
    const run = duplicateReviewerReports(extra);
    const group = { ...regression("B1-1"), duplicateIds: ["B1-2", "B1-3", "B1-4"] };
    run.send("fix-red-sonnet-1", phaseWith({ regressions: [group] }));
    assert.equal(run.current.name, "fix-green-1");
    assert.doesNotMatch(run.current.options.brief, /wrong tax/);
    run.send("fix-green-1", phase);
    run.send("verify-neon-1", verification());
    run.send("verify-astra-1", verification());
    if (extra) {
      assert.equal(run.current.name, "verification-unresolved");
      assert.equal(run.current.options.data.unreproduced.length, 1);
      assert.match(run.current.options.data.unreproduced[0].issue, /wrong tax/);
    } else {
      assert.equal(run.current.status, "verified");
      assert.equal(run.current.fixes, 1);
    }
  }
});

test("two independent findings can share a single explicit group without scenario entries", () => {
  const run = reviewAfterAstraFallback();
  run.send("verify-neon-0", findings("behavior"));
  run.send("verify-astra-0", findings("behavior"));
  run.send("fix-red-sonnet-1", phaseWith({ regressions: [{ ...regression("B1-1"), duplicateIds: ["B1-2"] }] }));
  run.send("fix-green-1", phase);
  run.send("verify-neon-1", verification());
  run.send("verify-astra-1", verification());
  assert.equal(run.current.status, "verified");
});

test("a group cannot hide two findings from the same reviewer behind another reviewer's scenario", () => {
  const run = duplicateReviewerReports(true);
  run.send("fix-red-sonnet-1", phaseWith({ regressions: [
    { ...regression("B1-1"), duplicateIds: ["B1-4", "B1-5"] },
  ] }));
  assert.match(run.current.name, /중단/);
});

test("an explicitly grouped scenario and finding share one failure and retain the previous ID", () => {
  for (const late of [false, true]) {
    const run = late ? disputedBehavior() : verifyRun();
    const round = late ? 2 : 1;
    run.send("verify-astra-" + (round - 1), duplicateReport());
    assert.match(run.current.options.brief, /duplicateIds/);
    const primary = late ? regression("B2-2", "B1-1") : regression("B1-1");
    const group = { ...primary, duplicateIds: [late ? "B2-1" : "B1-2"] };
    run.send("fix-red-sonnet-" + round, phaseWith({ passedTests: 3, regressions: [group] }));
    assert.match(run.current.options.brief, /wrong total/);
    assert.match(run.current.options.brief, /src\/a.ts:42/);
    run.send("fix-green-" + round, phaseWith({ passedTests: 4 }));
    run.send("verify-astra-" + round, verification());
    assert.equal(run.current.status, "verified");
    assert.equal(run.current.fixes, round);
  }
});

test("grouped unreproduced reports stay one dispute and cannot clear an unrelated one", () => {
  const run = verifyRun({ observations: { "fix-red-1": { failure: null, exitCode: 0 } } });
  const report = duplicateReport();
  report.value.findings.push({ category: "behavior", severity: "major", description: "wrong tax" },
    { category: "structure", severity: "major", description: "dup" });
  run.send("verify-astra-0", report);
  run.send("fix-red-sonnet-1", phaseWith({ redKind: "already_satisfied", failedTests: 0, passedTests: 3,
    regressions: [{ ...regression("B1-1", null, ""), duplicateIds: ["B1-2"] }, regression("B1-3", null, "")] }));
  run.send("fix-green-1", phaseWith({ passedTests: 3 }));
  run.send("verify-astra-1", duplicateReport());
  run.send("fix-red-sonnet-2", phaseWith({ passedTests: 3,
    regressions: [{ ...regression("B2-1", "B1-1"), duplicateIds: ["B2-2"] }] }));
  run.send("fix-green-2", phaseWith({ passedTests: 4 }));
  run.send("verify-astra-2", verification());
  assert.equal(run.current.name, "verification-unresolved");
  const pending = run.current.options.data.unreproduced;
  assert.equal(pending.length, 1);
  assert.equal(pending[0].id, "B1-3");
  assert.match(pending[0].issue, /wrong tax/);
});

test("duplicates require explicit, disjoint current scenario and finding IDs", () => {
  const group = (id, ...duplicateIds) => ({ ...regression(id), duplicateIds });
  for (const links of [
    [group("B1-1", "B1-9")],
    [group("B1-1", "B1-1")],
    [group("B1-1", "B1-2", "B1-2")],
    [group("B1-1", "B1-2"), regression("B1-2", null, "")],
    [group("B1-2", "B1-3")],
  ]) {
    const run = verifyRun();
    const report = duplicateReport();
    report.value.findings.push({ category: "behavior", severity: "major", description: "wrong tax" });
    run.send("verify-astra-0", report);
    run.send("fix-red-sonnet-1", phaseWith({ regressions: links }));
    assert.match(run.current.name, /중단/);
  }
  const run = verifyRun();
  run.send("verify-astra-0", duplicateReport());
  run.send("fix-red-sonnet-1", phaseWith({ regressions: [regression("B1-1")] }));
  run.send("fix-green-1", phase);
  run.send("verify-astra-1", verification());
  assert.equal(run.current.options.data.unreproduced[0].id, "B1-2");
});

test("a newly failing coverage case survives an unrelated unreproduced finding", () => {
  const run = verifyRun();
  const report = findings("behavior", "major", { scenariosMissingOrFailed: ["empty input"] });
  report.value.findings[0].description = "wrong total";
  run.send("verify-astra-0", report);
  run.send("fix-red-sonnet-1", phaseWith({ regressions: [regression("B1-1", null, "")] }));
  assert.equal(run.current.name, "fix-green-1");
  assert.match(run.current.options.brief, /empty input/);
  assert.doesNotMatch(run.current.options.brief, /wrong total/);
  run.send("fix-green-1", phase);
  run.send("verify-astra-1", verification());
  assert.match(run.current.options.data.unreproduced[0].issue, /wrong total/);
});
