// Invoked by test_tdd_evidence.py with an isolated home and a real temporary repository.
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { stripTypeScriptTypes } from "node:module";
import { constants, runInNewContext } from "node:vm";
import assert from "node:assert/strict";

const worktreePath = process.argv[2];
const testCommand = '"'+process.execPath+'" check.js';
const source = readFileSync(new URL("../workflows/autonomous-dev.ts", import.meta.url), "utf8");
const run = stripTypeScriptTypes(source);
let entry;
const noop = function* () {};
const agent = (key, options) => (function* () { return yield { name: key.split("/")[0], options }; })();
agent.try = agent;
const T3 = {
  title: noop, tags: noop, agent,
  workflow: (_, schema, fn) => { entry = fn; },
  step: function* (key, options, perform) { return yield { key, perform }; },
  stop: function* (message) { throw Error(message); },
};
const Effect = {
  fn: f => f, promise: f => f,
  all: function* (jobs) { const values = []; for (const job of jobs) values.push(yield* job); return values; },
};
const Schema = new Proxy({}, { get: () => () => ({}) });
runInNewContext(run, { T3, Effect, Schema, process }, { importModuleDynamically: constants.USE_MAIN_CONTEXT_DEFAULT_LOADER });

const execution = entry({ project: "test", task: "return 2", autoApprovePlan: true, testCommand });
const results = {
  "triage-sol": { worktreePath, difficulty: "standard", riskLevel: "standard", scope: "local",
    specClarity: "clear", riskReasons: [], scopeReasons: [], relevantFiles: [], missingConstraints: [] },
  "plan-astra": { summary: "return 2", testCommand, definitionOfDone: [], outOfScopeFollowUps: [],
    blockingQuestions: [], assumptions: [], newlyStoppedCases: [], verificationScenarios: [], tddUnits: [] },
  "design-review-claude-0": { evaluator: "reviewer", newlyStoppedCases: [], unverifiedValues: [],
    preserveOrOmitWithoutAsking: [], blockingQuestions: [] },
  "verify-astra-0": { reviewer: "reviewer", passed: true, unitTestsPassed: true, testCommand,
    scenariosVerified: ["returns 2"], scenariosMissingOrFailed: [], findings: [], summary: "checked" },
};
let state = execution.next();
while (!state.done) {
  const { name, perform } = state.value;
  if (perform) {
    state = execution.next(await perform());
    continue;
  }
  if (name === "tdd-red") writeFileSync(join(worktreePath, "check.test.js"),
    "require('node:assert').equal(require('./calc'), 2, 'expected result 2')");
  if (name === "tdd-green") writeFileSync(join(worktreePath, "calc.js"), "module.exports = 2");
  const phase = name.split("-")[1], red = phase === "red";
  assert.ok(results[name] || ["tdd-red", "tdd-green", "tdd-refactor"].includes(name), name);
  state = execution.next({ thread: "agent", outcome: "done", value: results[name] ?? {
    phase, testCommand, redKind: red ? "expected" : "none", expectedFailure: red ? "expected result 2" : "",
    testOutputSnippet: "expected result 2", passedTests: red ? 0 : 1, failedTests: red ? 1 : 0,
    refactorDecision: phase === "refactor" ? "no_change" : "none", cause: "none", evidence: "public result",
  } });
}
assert.equal(state.value.status, "verified");
assert.deepEqual(Array.from(state.value.evidence, e => e.exitCode), [null, 1, 0, 0, 0]);
console.log(JSON.stringify(state.value));
