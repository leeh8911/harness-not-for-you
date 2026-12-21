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
    assert.equal(options.version, workflow === "root-cause-fix" ? 4 : 3);
    entry = body;
  }, agent, ask: action, title: noop, tags: noop, stop: action };
  const Effect = {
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
  run.send("triage-sol", triage());
  assert.equal(run.current.name, "plan-astra");
  assert.match(run.current.options.brief, /original request/);
  assert.match(run.current.options.brief, /original context/);
});

test("a correction and explicit confirmation precede a clean planning handoff", () => {
  const run = start();
  run.send("triage-sol", triage("Question with tentative hypothesis"));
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
  run.send("triage-sol", triage("why?"));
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
  run.send("triage-sol", triage("why?"));
  run.send("intent-interview-0", null);
  assert.match(run.current.name, /종료/);
});

test("a material conflict reopens the interview and reclassifies the revised goal", () => {
  const run = start({ astraEffort: "xhigh", astraReason: "incompatible coordinate contracts" });
  run.send("triage-sol", triage());
  assert.equal(run.current.effort, "xhigh");
  run.send("plan-astra", plan);
  run.send("design-review-claude-0", audit([question]));
  run.send("revisit-intent-0", reply("reopen-interview"));
  assert.match(run.current.options.brief, /Expand the goal/);
  run.send("intent-revision-1-triage-sol", triage("which goal?"));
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
  run.send("triage-sol", triage());
  run.send("plan-astra", plan);
  run.send("design-review-claude-0", audit([question]));
  run.send("revisit-intent-0", reply("keep-intent"));
  assert.match(run.current.options.brief, /original request/);
  assert.match(run.current.options.brief, /Expand the goal/);
  run.send("preserve-intent-0", plan);
  assert.equal(run.current.name, "tdd-red");
});

const astra = "gpt-6.3-astra";
const sol = "gpt-6.2-sol";
const phase = { thread: "writer", value: {
  testFiles: [], changedFiles: [], passedTests: 2, failedTests: 0, summary: "done",
} };
const verification = (passed = true) => ({ value: {
  reviewer: "independent", passed, unitTestsPassed: true, findings: [], scenariosMissingOrFailed: [],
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
  assert.equal(run.current.model, sol);
  run.send("triage-sol", classification);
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
  assert.equal(models.codexSol.model, sol);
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

test("simple tuning keeps Sol and the TDD thread, then Astra verifies independently", () => {
  const run = develop({}, { simpleTuningOrCleanup: true });
  assert.equal(run.current.model, sol);
  run.send("plan-sol", plan);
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

test("high-risk work excludes the current GREEN provider through two rounds of fixes", () => {
  const run = develop({ riskLevel: "high-risk" });
  expectAstra(run, "high");
  run.send("plan-astra", plan);
  run.send("design-review-claude-0", audit([]));
  run.send("tdd-red-claude", phase);
  expectAstra(run, "high");
  run.send("tdd-green-astra", { outcome: "done", ...phase });
  run.send("tdd-refactor-claude", phase);
  for (const n of [0, 1]) {
    run.send(`verify-neon-${n}`, verification(false));
    run.send(`verify-opus-${n}`, verification());
    run.send(`fix-red-sonnet-${n + 1}`, phase);
    assert.equal(run.current.model, n === 0 ? astra : models.claudeOpus.model);
    run.send(`fix-green-${n + 1}`, phase);
  }
  run.send("verify-neon-2", verification());
  expectAstra(run, "high");
  run.send("verify-astra-2", verification());
  assert.equal(run.current.roundsUsed, 3);
  assert.equal(run.current.status, "verified");
});

test("failed Astra GREEN hands off to Opus and selects two non-Claude reviewers", () => {
  const run = develop({ riskLevel: "high-risk", planner: "claudeOpus", designReview: "both" });
  run.send("plan-opus", plan);
  run.send("design-review-gemini-0", audit([]));
  run.send("tdd-red-claude", phase);
  run.send("tdd-green-astra", { outcome: "failed", reason: "error" });
  run.send("tdd-green-fallback-opus", phase);
  run.send("tdd-refactor-claude", phase);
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
  run.send("tdd-green-astra", { outcome: "done", value: { failedTests: 1 } });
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
  run.send("verify-neon-0", verification(false));
  run.send("fix-red-sonnet-1", phase);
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
  }
  const normal = debugRun();
  confirmDiagnosis(normal);
  const only = debugRun({ mode: "diagnose-only" });
  confirmDiagnosis(only);
  const pending = debugRun();
  pending.send("diagnose", { value: candidate({ state: "blocked", gaps: [gap] }) });
  const examples = {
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
  run.send("plan-sol", designed);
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
  run.send("tdd-red", report);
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
  run.send("plan-sol", plan);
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
