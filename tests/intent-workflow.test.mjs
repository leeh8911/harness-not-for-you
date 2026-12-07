import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../workflows/autonomous-dev.ts", import.meta.url), "utf8");
const script = stripTypeScriptTypes(source);

// Run the workflow body up to the next external action. Each test supplies the
// agent results and human replies for its path; no providers or files are touched.
function start() {
  let entry;
  const action = (name, options) => (function* () { return yield { name, options }; })();
  const noop = function* () {};
  const T3 = { workflow: (_name, _options, body) => { entry = body; }, agent: action, ask: action, title: noop, tags: noop, stop: action };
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
  const run = entry({ project: "example", task: "original request", context: "original context", autoApprovePlan: true });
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
    intentQuestion: question, riskLevel: "standard", scope: "local", specClarity: "clear",
    riskReasons: [], scopeReasons: [], relevantFiles: [], missingConstraints: [],
    detectedTestCommand: "run-tests", simpleTuningOrCleanup: false, introducesNewRestriction: false,
  },
});
const reply = (choice, reason) => ({ value: { choice, reason } });
const turn = (kind, text) => ({ value: { kind, text } });
const plan = { thread: "planner", value: {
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
