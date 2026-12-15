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
  const T3 = { workflow: (name, options, body) => { assert.equal(name, workflow); assert.equal(options.version, 3); entry = body; }, agent, ask: action, title: noop, tags: noop, stop: action };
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
    debug.send("diagnose", { value: { affectedFiles: [], needsUserApproval: true } });
    debug.send("fix-approval", reply("approve"));
    expectAstra(debug, bounded);
    debug.send("apply-fix", { value: { changedFiles: [], verifyPassed: true } });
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
  run.send("diagnose", { value: { affectedFiles: [] } });
  expectAstra(run, "high");
});

test("a straightforward fix retains Sonnet implementation and an independent Astra check", () => {
  const run = start({ difficulty: "standard", autoApproveFix: true }, "root-cause-fix");
  assert.equal(run.current.model, models.geminiNeon.model);
  run.send("diagnose", { value: { affectedFiles: [] } });
  assert.equal(run.current.model, models.claudeSonnet.model);
  run.send("apply-fix", { value: { changedFiles: [], verifyPassed: false } });
  expectAstra(run, "medium");
  run.send("verify-fix", { value: { passed: true, rootCauseAddressed: true,
    unsupportedRestrictionsFound: [], findings: [] } });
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
  debug.send("diagnose", { value: { affectedFiles: [], needsUserApproval: false } });
  debug.send("fix-approval", null);
  assert.match(debug.current.name, /종료/);
});
