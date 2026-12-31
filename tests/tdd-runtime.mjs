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
  "triage-neon": { worktreePath, difficulty: "standard", riskLevel: "standard", scope: "local",
    specClarity: "clear", riskReasons: [], scopeReasons: [], relevantFiles: [], missingConstraints: [] },
  "plan-astra": { summary: "return 2", testCommand, definitionOfDone: [], outOfScopeFollowUps: [],
    blockingQuestions: [], assumptions: [], newlyStoppedCases: [], verificationScenarios: [],
    tddUnits: [{ id: "calc", title: "new API", scenarioIds: [], testFiles: ["check.test.js"], redTestCases: [],
      targetFiles: ["calc.js"], implementationNotes: "new function", refactorGoals: [] }] },
  "design-review-claude-0": { evaluator: "reviewer", newlyStoppedCases: [], unverifiedValues: [],
    preserveOrOmitWithoutAsking: [], blockingQuestions: [] },
  "verify-astra-0": { reviewer: "reviewer", passed: true, unitTestsPassed: true, testCommand,
    scenariosVerified: ["returns 2"], scenariosMissingOrFailed: [], findings: [], summary: "checked" },
};
const lateRepair = process.argv[3] === "late-repair";
if (lateRepair) {
  const clean = results["verify-astra-0"];
  results["verify-astra-0"] = { ...clean, passed: false, scenariosFailed: ["wrong total"],
    scenariosMissingOrFailed: ["wrong total"], findings: [{ category: "structure", severity: "major", description: "name calc" }] };
  results["verify-astra-1"] = { ...clean, passed: false,
    scenariosFailed: ["offset not added"], scenariosMissingOrFailed: ["offset not added"], findings: [
    { category: "behavior", severity: "major", location: "calc.js:1", description: "offset ignored" },
  ] };
  results["verify-astra-2"] = clean;
  const passed = { phase: "green", testCommand, redKind: "none", expectedFailure: "", testOutputSnippet: "",
    passedTests: 3, failedTests: 0, refactorDecision: "none", cause: "none", evidence: "tested offset" };
  results["fix-red-sonnet-1"] = { ...passed, phase: "red", redKind: "already_satisfied" };
  results["fix-green-1"] = passed;
  const failureLine = "expected total 3";
  results["fix-red-sonnet-2"] = { ...passed, phase: "red", redKind: "expected", failedTests: 1,
    expectedFailure: failureLine, testOutputSnippet: failureLine, regressions: [{ id: "B2-1", previousId: "B1-1", duplicateIds: ["B2-2"], failureLine }] };
  results["fix-green-2"] = { ...passed, passedTests: 4 };
}
let state = execution.next();
while (!state.done) {
  const { name, perform } = state.value;
  if (perform) {
    state = execution.next(await perform());
    continue;
  }
  const red = name === "tdd-red", refactor = name === "tdd-refactor";
  const phase = red ? "red" : refactor ? "refactor" : "green";
  if (red) {
    writeFileSync(join(worktreePath, "CMakeLists.txt"), "add_test(NAME check COMMAND node check.js)\n");
    writeFileSync(join(worktreePath, "calc.js"), "module.exports = function calc() {}");
    writeFileSync(join(worktreePath, "check.test.js"),
      "require('node:assert').equal(require('./calc')(), 2, 'expected result 2')");
  }
  if (name === "tdd-green") writeFileSync(join(worktreePath, "CMakeLists.txt"),
    "project(check)\nadd_test(NAME check COMMAND node check.js)\n");
  if (refactor) writeFileSync(join(worktreePath, "calc.js"), "module.exports = require('./renamed')");
  if (name === "tdd-green" || name === "tdd-recovery")
    writeFileSync(join(worktreePath, "calc.js"), "module.exports = () => 2");
  if (name === "fix-red-sonnet-1") writeFileSync(join(worktreePath, "check.test.js"),
    "const calc = require('./calc'), assert = require('node:assert'); assert.equal(calc(), 2); assert.equal(calc(0), 2);");
  if (name === "fix-green-1") writeFileSync(join(worktreePath, "calc.js"), "module.exports = function calc() { return 2 }");
  if (name === "fix-red-sonnet-2") writeFileSync(join(worktreePath, "check.test.js"),
    "try { assert.equal(calc(1), 3, 'expected total 3') } catch (err) { console.error('\\x1b[31m' + err.message + '\\x1b[0m'); process.exitCode = 1 }",
    { flag: "a" });
  if (name === "fix-green-2") writeFileSync(join(worktreePath, "calc.js"), "module.exports = function calc(n=0) { return n+2 }");
  assert.ok(results[name] || ["tdd-red", "tdd-green", "tdd-refactor", "tdd-recovery"].includes(name), name);
  state = execution.next({ thread: "agent", outcome: "done", value: results[name] ?? {
    phase, testCommand, redKind: red ? "expected" : "none", expectedFailure: red ? "expected result 2" : "",
    testOutputSnippet: "expected result 2", passedTests: refactor ? 0 : red ? 1 : 2, failedTests: red ? 1 : 0,
    declarationFiles: red ? ["calc.js"] : [], refactorDecision: refactor ? "changed" : "none",
    cause: refactor ? "implementation" : "none", evidence: refactor ? "missing ./renamed" : "public result",
  } });
}
assert.equal(state.value.status, "verified");
assert.deepEqual(Array.from(state.value.evidence, e => e.exitCode),
  [0, 1, 0, 1, 0, 0, ...(lateRepair ? [0, 0, 0, 1, 0, 0] : [])]);
assert.deepEqual(Array.from(state.value.evidence[1].declarationFiles), ["calc.js"]);
assert.equal(state.value.recovery, "implementation");
console.log(JSON.stringify(state.value));
