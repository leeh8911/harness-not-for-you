import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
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
  const T3 = { workflow: (name, options, body) => { assert.equal(name, workflow); assert.equal(options.version, 2); entry = body; }, agent, ask: action, title: noop, tags: noop, stop: action };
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
  const run = start();
  run.send("triage-sol", triage());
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
    const policy = ts.split("/* @models-end */")[1].split(/const (?:RiskLevel|Payload) =/)[0];
    shared ??= policy;
    assert.equal(policy, shared);
  }
  assert.equal(models.codexSol.model, sol);
  assert.equal(models.codexAstra.model, astra);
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
  expectAstra(run, "high");
  run.send("verify-astra-0", verification());
  assert.equal(run.current.status, "verified");
});

test("cross-module work routes to Astra, preserving external design and code reviews", () => {
  const run = develop({ scope: "cross-module" });
  expectAstra(run, "xhigh");
  run.send("plan-astra", plan);
  run.send("design-review-gemini-0", audit([]));
  run.send("tdd-red-claude", phase);
  expectAstra(run, "xhigh");
  run.send("tdd-green-astra", { outcome: "done", ...phase });
  run.send("tdd-refactor-claude", phase);
  run.send("verify-neon-0", verification());
  assert.equal(run.current.status, "verified");
});

test("high-risk work excludes the current GREEN provider through two rounds of fixes", () => {
  const run = develop({ riskLevel: "high-risk" });
  expectAstra(run, "max");
  run.send("plan-astra", plan);
  run.send("design-review-claude-0", audit([]));
  run.send("tdd-red-claude", phase);
  expectAstra(run, "max");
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
  expectAstra(run, "max");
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
  expectAstra(run, "max");
  run.send("plan-astra", plan);
  run.send("design-review-claude-0", audit([]));
  run.send("tdd-red-claude", phase);
  run.send("tdd-green-astra", { outcome: "done", value: { failedTests: 1 } });
  run.send("tdd-green-fallback-opus", phase);
  run.send("tdd-refactor-claude", phase);
  run.send("verify-neon-0", verification());
  assert.equal(run.current.status, "verified");
});

test("a reclassified high-risk goal can select persistent and keep it during revisions", () => {
  const run = start({ riskLevel: "high-risk", autoApprovePlan: false });
  run.send("triage-sol", triage("question"));
  run.send("intent-interview-0", reply("answer", "live experiment"));
  run.send("interview-turn-0", turn("statement", "test until reproducible"));
  run.send("intent-interview-1", reply("confirm-and-design"));
  const confirmed = triage();
  confirmed.value.difficulty = "long-horizon";
  run.send("triage-confirmed-intent", confirmed);
  expectAstra(run, "persistent");
  run.send("plan-astra", plan);
  run.send("design-review-claude-0", audit([]));
  run.send("approve-plan-0", reply("revise", "include reproduction"));
  assert.equal(run.current.options.thread, "planner");
  assert.equal(run.current.options.timeout, undefined);
  assert.equal(run.current.effort, "persistent");
});

const opinion = { value: {
  reviewer: "blind", verdict: "approve", criticalRisks: [], missingGaps: [],
  unsupportedRestrictions: [], recommendations: [], evidencePaths: [],
} };
for (const [difficulty, effort] of [["exceptional", "ultra"], ["long-horizon", "persistent"]]) {
  test(`triage can select ${effort} without an effort override`, () => {
    const run = develop({}, { difficulty });
    expectAstra(run, effort);
    run.send("plan-astra", plan);
    run.send("design-review-claude-0", audit([]));
    run.send("tdd-red-claude", phase);
    expectAstra(run, effort);
  });

  test(`blind review uses ${effort} and independent Claude and Gemini threads`, () => {
    const run = start({ difficulty }, "cross-review");
    run.send("review-claude-opus", opinion);
    expectAstra(run, effort);
    run.send("review-codex-astra", opinion);
    run.send("review-gemini-neon", opinion);
    assert.equal(run.current.name, "synthesize-cross-review");
  });

  test(`diagnosis and fix can use ${effort} without bypassing required approval`, () => {
    const run = start({ difficulty, autoApproveFix: true }, "root-cause-fix");
    expectAstra(run, effort);
    run.send("diagnose", { value: { affectedFiles: [], needsUserApproval: true } });
    run.send("fix-approval", reply("approve"));
    expectAstra(run, effort);
    run.send("apply-fix", { value: { changedFiles: [], verifyPassed: true } });
    assert.equal(run.current.model, models.claudeOpus.model);
    run.send("verify-fix", { value: { passed: true, rootCauseAddressed: true,
      unsupportedRestrictionsFound: [], findings: [] } });
    assert.equal(run.current.status, "fixed-and-verified");
  });
}

test("explicit Astra effort takes precedence in every workflow, without changing other providers", () => {
  for (const astraEffort of ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"]) {
    const input = { astraEffort, riskLevel: "high-risk", difficulty: "exceptional" };
    expectAstra(develop(input), astraEffort);
    const review = start(input, "cross-review");
    assert.equal(review.current.effort, "high");
    review.send("review-claude-opus", opinion);
    expectAstra(review, astraEffort);
    expectAstra(start(input, "root-cause-fix"), astraEffort);
  }
});

test("a straightforward fix retains Sonnet implementation and an independent Astra check", () => {
  const run = start({ difficulty: "standard", autoApproveFix: true }, "root-cause-fix");
  assert.equal(run.current.model, models.geminiNeon.model);
  run.send("diagnose", { value: { affectedFiles: [] } });
  assert.equal(run.current.model, models.claudeSonnet.model);
  run.send("apply-fix", { value: { changedFiles: [], verifyPassed: false } });
  expectAstra(run, "high");
  run.send("verify-fix", { value: { passed: true, rootCauseAddressed: true,
    unsupportedRestrictionsFound: [], findings: [] } });
  assert.equal(run.current.status, "needs-followup");
});

test("default review and debugging use xhigh and leave approvals intact", () => {
  const review = start({ includeGemini: false }, "cross-review");
  review.send("review-claude-opus", opinion);
  expectAstra(review, "xhigh");
  review.send("review-codex-astra", opinion);
  assert.equal(review.current.name, "synthesize-cross-review");
  const debug = start({}, "root-cause-fix");
  expectAstra(debug, "xhigh");
  debug.send("diagnose", { value: { affectedFiles: [], needsUserApproval: false } });
  debug.send("fix-approval", null);
  assert.match(debug.current.name, /종료/);
});
