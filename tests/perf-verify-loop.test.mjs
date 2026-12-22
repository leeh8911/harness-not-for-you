import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { stripTypeScriptTypes } from "node:module";

const source = readFileSync(process.env.HARNESS_TEST_WORKFLOWS
  ? join(process.env.HARNESS_TEST_WORKFLOWS, "perf-verify-loop.ts")
  : new URL("../workflows/perf-verify-loop.ts", import.meta.url), "utf8");
const script = stripTypeScriptTypes(source);
const load = Function("T3", "Schema", "Effect", "Option", "console", script + `
return { validatePayload, validatePolicy, validateEvalRun, selectCoreCases, compareRank, recovery, budget,
  score, decideFinal, policyWarnings, routes, classifyAgentFailure, commandLine, runCommand, record,
  makeBlindReviewInput, validEvidence, preflight, git, Policy, EvalRun, EvidenceItem, CheckpointState, MODELS };`);
const local = await import("effect/Schema").catch(error => {
  if (error.code !== "ERR_MODULE_NOT_FOUND") throw error;
});
const mock = new Proxy({ decodeUnknownSync: () => x => x }, {
  get: (o, key) => o[key] ?? (() => ({})),
});
function start(schema = local?.Literals ? local : mock) {
  let entry, definition;
  const agent = { try: function* (name, options) { return yield { name, options }; } };
  const T3 = {
    workflow(name, config, body) {
      assert.equal(name, "perf-verify-loop");
      assert.equal(config.version, 1);
      assert.equal(config.concurrency, 1);
      entry = body;
      definition = config;
    },
    agent, title: function* () {}, ask: agent.try,
    step: function* (name, options, run) { return yield { name, run }; },
  };
  const api = load(T3, schema, { fn: f => f, promise: f => f }, { isNone: v => !v }, { info() {} });
  return { ...api, entry, definition };
}
const api = start();
const target = {
  metricKey: "error", formula: "mean absolute residual", tier: "primary", capability: "search",
  unit: "px", scope: "target", aggregationAxis: "within-run", aggregation: "mean",
  direction: "lower-is-better", compareTarget: "absolute", op: "<=", threshold: 2,
  tolerance: 0, severity: "target", counterMetricKey: "coverage",
};
const counter = {
  ...target, metricKey: "coverage", unit: "%", formula: "100 * matched / total", scope: "suite",
  direction: "higher-is-better", aggregationAxis: "across-cases", aggregation: "rate", threshold: 90,
  op: ">=", severity: "regression-critical", counterMetricKey: undefined,
};
const hard = { ...target, metricKey: "crashes", unit: "count", scope: "capability",
  threshold: 0, severity: "hard-gate", counterMetricKey: undefined };
const blind = { verdict: "approve", findings: [], missingEvidence: [] };
const scenario = caseId => ({ caseId, capability: "search" });
const rule = { caseId: "A", milestone: "query", kind: "trace", metricKeys: ["error"] };
const policy = {
  conditionId: "env", planId: "plan", groundTruthMode: "self-consistency", cases: [scenario("A")],
  holdout: [], holdoutRequired: false, seeds: ["x"], repetitions: 1, minReproductionRate: 1,
  predicates: [target, counter, hard], evidence: [rule],
  disabledPredicates: [{ metricKey: "unused", reason: "out of scope" }],
  catalogPromoteCandidates: [{ action: "add", metricKey: "coverage", reason: "protect recall" }],
};
const plan = { runId: "r", seed: "x", repetition: 1, buildId: "b", suite: "full", caseIds: ["A"] };
const sample = (error = 1, coverage = 100, crashes = 0) => ({
  runId: "r", seed: "x", repetition: 1, buildId: "b", suite: "full", conditionId: "env", planId: "plan",
  groundTruthMode: "self-consistency", suiteMetrics: [{ key: "coverage", unit: "%", value: coverage }],
  cases: [{ ...scenario("A"), status: error > 2 || crashes ? "fail" : "pass", artifacts: [], events: [{ key: "query", offsetMs: 10 }],
    metrics: [{ key: "error", unit: "px", value: error }, { key: "crashes", unit: "count", value: crashes }],
    hardViolations: crashes ? [{ ruleId: "crashes", subject: "process", count: crashes }] : [] }],
});
const cmd = { executable: process.execPath, args: [] };
const payload = {
  mode: "issue", project: "test", baseRef: "HEAD", requirement: "Improve search", targetCaseIds: ["A"],
  worktreePath: "test", runRoot: "outside", experimentId: "exp", executionTarget: { type: "local" },
  policyPath: "rules.json", protectedPaths: ["runner.cjs"], editablePaths: ["product"],
  buildCommand: cmd, evalCommand: cmd, evidenceCommand: cmd, maxRounds: 2, maxStale: 2, maxInfraRetries: 1,
};
const score = (r, b = sample(5), rules = policy, a) => api.score(rules, ["A"], [r], [b], a && [a]);
test("registered models match the sync source", () => {
  assert.deepEqual(api.MODELS, JSON.parse(readFileSync(new URL("../workflows/models.json", import.meta.url))));
  assert.doesNotMatch(source, /^\s*import\s+/m);
});
test("real Effect schemas decode payload, policy, run, checkpoint and report", t => {
  function contract(Schema, script, values, assert) {
    let config;
    const T3 = { workflow: (_, def) => { config = def; } };
    const defs = Function("T3", "Schema", "Effect", script + "\nreturn { Policy, EvalRun, CheckpointState };")(T3, Schema, { fn: f => f });
    const decode = Schema.decodeUnknownSync;
    const { payload, policy, run, report } = values;
    decode(config.payload)(payload);
    decode(config.payload)({ ...payload, executionTarget: { type: "wsl", distro: "Ubuntu", wslWorktreePath: "/work", wslRunRoot: "/logs" } });
    decode(defs.Policy)(policy);
    decode(defs.EvalRun)(run);
    decode(defs.CheckpointState)({ baseline: null, best: null, current: null, accepted: null, round: 0, stale: 0, infraRetries: 0 });
    decode(config.returns)(report);
    assert.throws(() => decode(config.payload)({ ...payload, mode: "improve" }));
    assert.throws(() => decode(config.payload)({ ...payload, executionTarget: { type: "wsl" } }));
    assert.throws(() => decode(defs.Policy)({ ...policy, predicates: [{ formula: "fast" }] }));
    assert.throws(() => decode(defs.EvalRun)({ ...run, groundTruthMode: "unknown" }));
    assert.throws(() => decode(defs.EvalRun)({ ...run, suiteMetrics: undefined }));
    assert.throws(() => decode(config.returns)({ ...report, status: "ok" }));
  }
  const report = { experimentId: "exp", status: "stalled", reason: "repeat", round: 2, infraRetries: 0,
    groundTruthMode: policy.groundTruthMode, accepted: null, best: "abc", warnings: [], evidence: [], fallbacks: [],
    disabledPredicates: policy.disabledPredicates, catalogPromoteCandidates: policy.catalogPromoteCandidates, historyPath: "ledger.jsonl" };
  const values = JSON.parse(JSON.stringify({ payload, policy, run: sample(), report }));
  if (local?.Literals) return contract(local, script, values, assert);
  const desktop = join(process.env.LOCALAPPDATA ?? "", "Programs", "t3code");
  const exe = ["T3 Code (Nightly).exe", "T3 Code.exe"].map(name => join(desktop, name)).find(p => existsSync(p));
  if (!exe) return t.skip("Requires Effect v4 or T3 desktop");
  execFileSync(exe, ["-e", `
    const fs = require("node:fs"), path = require("node:path");
    const dist = path.join(process.resourcesPath, "server.asar", "apps", "server", "dist");
    const chunk = fs.readdirSync(dist).find(name => /^Schema-.*\\.mjs$/.test(name));
    const Schema = Object.values(require(path.join(dist, chunk))).find(v => v?.Literals && v?.decodeUnknownSync);
    const { script, values } = JSON.parse(fs.readFileSync(0, "utf8"));
    (${contract})(Schema, script, values, require("node:assert/strict"));
  `], { env: { ...process.env, ELECTRON_RUN_AS_NODE: "1" }, input: JSON.stringify({ script, values }) });
});

test("quantitative gate rejects gaps and requires an active opposite counter-metric", () => {
  assert.equal(api.validatePolicy(policy, ["A"]), undefined);
  for (const change of [{ formula: " " }, { unit: "" }, { threshold: NaN }, { tolerance: -1 },
    { counterMetricKey: "crashes" }, { counterMetricKey: undefined }, { counterMetricKey: "unused" }]) {
    assert.ok(api.validatePolicy({ ...policy, predicates: [{ ...target, ...change }, counter, hard] }, ["A"]));
  }
  assert.ok(api.validatePolicy({ ...policy, holdoutRequired: true }, ["A"]));
  assert.ok(api.validatePolicy({ ...policy, predicates: [target, { ...counter, tier: "system-canary", severity: "regression-minor" }] }, ["A"]));
  assert.ok(api.validatePayload({ ...payload, policyPath: "product/rules" }));
  assert.ok(api.validatePayload({ ...payload, maxStale: 0 }));
  assert.match(api.policyWarnings(policy).join(), /error.*절대 정확도 미검증\(self-consistency\)/);
});
test("invalid results, unmatched grades, missing cases, units and build ids cannot pass", () => {
  const run = sample();
  assert.equal(api.validateEvalRun(run, plan, policy, ["A"]), undefined);
  for (const patch of [{ buildId: "other" }, { seed: "other" }, { groundTruthMode: "pseudo-gt" },
    { suiteMetrics: [] }, { cases: [] }, { cases: [...run.cases, ...run.cases] }, { cases: [{ ...run.cases[0], status: "invalid" }] }])
    assert.ok(api.validateEvalRun({ ...run, ...patch }, plan, policy, ["A"]));
  run.cases[0].metrics[0].unit = "s";
  assert.ok(api.validateEvalRun(run, plan, policy, ["A"]));
  assert.throws(() => score(sample(), { ...sample(), groundTruthMode: "exact-gt" }));
});
test("core selection is stable across ties, explicit protection and no passing cases", () => {
  const cases = ["Z", "C", "B", "A", "D"].map(scenario);
  cases[4].protected = true;
  const runs = [{ ...sample(), cases: cases.map((c, i) => ({ ...sample([9, 2, 2, 5, 1][i]).cases[0], ...c })) }];
  const rules = { ...policy, cases, predicates: [{ ...target, scope: "capability" }] };
  assert.deepEqual(api.selectCoreCases(rules, ["A"], runs).caseIds, ["A", "B", "D", "Z"]);
  runs[0].cases.forEach(c => c.status = "fail");
  assert.deepEqual(api.selectCoreCases(rules, ["A"], runs).missingPassing, ["search"]);
});
test("severity mapping, paired counts, suite gates, tiers and blind review", () => {
  const decide = (r, b, rules, a) => api.decideFinal(score(r, b, rules, a), blind);
  assert.equal(decide(sample()), "adopt");
  assert.equal(decide(sample(4)), "refine");
  assert.equal(decide(sample(1, 80)), "refine");
  assert.equal(decide(sample(1, 100, 1)), "rollback");
  const crash = sample(1, 100, 1);
  assert.equal(decide(crash, crash), "refine");
  assert.equal(decide(crash, crash, policy, sample()), "rollback");
  assert.equal(decide(sample(1, 100, 2), crash), "rollback");
  for (const tier of ["primary", "coupled", "system-canary"]) {
    const report = score(sample(1, 80), sample(), { ...policy, predicates: [target, { ...counter, tier, severity: "regression-minor" }] });
    assert.equal(api.decideFinal(report, blind), tier === "system-canary" ? "adopt" : "refine");
    assert.equal(report.warnings.length, Number(tier === "system-canary"));
  }
  for (const [severity, action] of [["major", "refine"], ["blocker", "rollback"]])
    assert.equal(api.decideFinal(score(sample()), { ...blind, findings: [{ severity }] }), action);
  assert.equal(api.decideFinal(score(sample()), { ...blind, verdict: "inconclusive" }), "inconclusive");
});
test("delta comparisons, tolerance and across-repetition aggregation", () => {
  for (const compareTarget of ["delta-baseline", "delta-accepted"]) {
    const rules = { ...policy, predicates: [{ ...target, compareTarget, threshold: -2, tolerance: 1 }] };
    assert.equal(score(sample(4), sample(5), rules, sample(4)).misses, Number(compareTarget === "delta-accepted"));
  }
  const runs = [sample(3), { ...sample(1), repetition: 2 }];
  assert.equal(api.score({ ...policy, predicates: [{ ...target, aggregationAxis: "across-reps" }] }, ["A"], runs, runs).misses, 0);
});
test("rank, recovery and shared budget", () => {
  assert.equal(api.compareRank([0, 1, 2], [0, 2, 1]), -1);
  assert.equal(api.compareRank([0, 1], [0, 1]), 0);
  const state = { baseline: "initial", best: "best", current: "bad", accepted: "accepted" };
  assert.equal(api.recovery(state), "accepted");
  assert.equal(api.recovery({ ...state, accepted: null }), "best");
  assert.equal(api.recovery({ ...state, accepted: null, best: null }), "initial");
  assert.equal(api.budget({ round: 2, stale: 2 }, payload), "budget-exhausted");
  assert.equal(api.budget({ round: 1, stale: 2 }, payload), "stalled");
});

const read = path => readFileSync(path, "utf8");
const json = path => JSON.parse(read(path));
const rows = path => read(path).trim().split("\n").map(line => JSON.parse(line));
function temp(t) {
  const path = mkdtempSync(join(tmpdir(), "perf-verify-"));
  t.after(() => rmSync(path, { recursive: true, force: true }));
  return path;
}
test("T3.step command receipts preserve failed exits, logs and retries, refusing partial or modified outputs", async t => {
  const path = temp(t), p = { ...payload, worktreePath: path, runRoot: path };
  const spec = { executable: process.execPath, args: ["-e", "console.log('raw'); console.error('err'); process.exitCode=7;"] };
  const run = attempt => api.runCommand(p, "round-1/build/attempt-" + attempt, spec, {});
  const dir = join(path, "exp", "round-1", "build", "attempt-0");
  const first = await run(0);
  assert.equal(first.exitCode, 7);
  const meta = json(join(dir, "meta.json"));
  for (const field of ["command", "args", "cwd", "startedAt", "finishedAt", "durationMs", "signal", "exitCode"])
    assert.ok(Object.hasOwn(meta, field));
  assert.deepEqual(await run(0), first);
  assert.equal((await run(1)).exitCode, 7);
  assert.deepEqual(json(join(dir, "meta.json")), meta);
  assert.equal(read(join(dir, "stdout.log")).trim(), "raw");
  assert.equal(read(join(dir, "stderr.log")).trim(), "err");
  writeFileSync(join(dir, "stdout.log"), "changed");
  await assert.rejects(run(0), /invalid receipt/);
  const busy = join(dir, "..", "attempt-2");
  mkdirSync(busy);
  writeFileSync(join(busy, "running.lock"), "");
  await assert.rejects(run(2), /EEXIST/);
  assert.equal(existsSync(join(busy, "stdout.log")), false);
  const wsl = api.commandLine({ type: "wsl", distro: "Ubuntu", wslWorktreePath: "/src" },
    { executable: "run", args: ["x y"] });
  assert.deepEqual(wsl, { executable: "wsl.exe", args: ["-d", "Ubuntu", "--cd", "/src", "--exec", "run", "x y"] });
});
test("append-only events and ledger keep earlier bytes and deduplicate replayed ids", async t => {
  const dir = temp(t);
  for (const file of ["events", "ledger"]) {
    const path = join(dir, file + ".jsonl");
    await api.record(dir, file, "a", { round: 1 });
    const previous = read(path);
    await api.record(dir, file, "a", { round: 2 });
    assert.equal(read(path), previous);
    await api.record(dir, file, "b", { round: 2 });
    assert.ok(read(path).startsWith(previous));
    assert.deepEqual(rows(path).map(r => r.round), [1, 2]);
  }
});

// The only simulated boundaries here are T3's journal, agents and approval.
// Git, child processes, raw files, SHA-256 checks and persisted records are real.
const runner = String.raw`
const fs = require("node:fs"), crypto = require("node:crypto");
const [, , kind, request, output] = process.argv;
const q = JSON.parse(fs.readFileSync(request));
const write = v => fs.writeFileSync(output, JSON.stringify(v));
const policy = JSON.parse(fs.readFileSync("rules.json"));
const product = JSON.parse(fs.readFileSync("product"));
console.log(kind); console.error("diagnostics");
if (kind === "build") write({commit:q.commit,buildId:q.commit+"-bin"});
if (kind === "evaluate") {
  const error = product.error, crashes = (q.suite==="holdout" ? product.held : product.crashes) ?? 0;
  const path = output+".trace";
  fs.writeFileSync(path, product.corrupt ? "tampered" : q.runId);
  const digest = crypto.createHash("sha256").update(q.runId).digest("hex");
  write({
    ...q, groundTruthMode:product.invalidHeld && q.suite==="holdout" ? "pseudo-gt" : policy.groundTruthMode, conditionId:"env", planId:"plan",
    suiteMetrics:[{key:"coverage",unit:"%",value:product.coverage??100}],
    cases:q.caseIds.map(caseId => ({
      caseId,capability:"search",status:(caseId==="A"&&error>2)||crashes?"fail":"pass",events:[{key:"query",offsetMs:10}],artifacts:[{path,digest}],
      metrics:[{key:"error",value:error,unit:"px"},{key:"crashes",unit:"count",value:crashes}],
      hardViolations:crashes?[{ruleId:"crashes",subject:"process",count:crashes}]:[]
    }))
  });
}
if (kind === "evidence") {
  if (product.retry && request.includes("attempt-0")) process.exit(8);
  const b=q.before[0],a=q.after[0];
  write([{...q.rules[0],beforeRunId:b.runId,beforePath:b.cases[0].artifacts[0].path,
    afterRunId:a.runId,afterPath:a.cases[0].artifacts[0].path}]);
}
`;
function fixture(t, options = {}, rules = policy) {
  const root = temp(t), main = join(root, "repo"), runRoot = join(root, "runs");
  let cwd = main;
  mkdirSync(cwd);
  const git = (...args) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();
  const write = (name, v) => writeFileSync(join(cwd, name), typeof v === "string" ? v : JSON.stringify(v));
  const commit = () => { git("add", "."); git("commit", "-qm", "test"); };
  git("init", "-q");
  git("config", "user.name", "Test");
  git("config", "user.email", "test@example.invalid");
  git("config", "commit.gpgsign", "false");
  write("rules.json", rules);
  write("product", { error: 5 });
  write("runner.cjs", runner);
  commit();
  git("worktree", "add", "-q", "-b", "experiment", join(root, "work"), "HEAD");
  cwd = join(root, "work");
  const command = kind => ({ executable: process.execPath, args: ["runner.cjs", kind] });
  const input = { ...payload, worktreePath: cwd, runRoot, buildCommand: command("build"),
    evalCommand: command("evaluate"), evidenceCommand: command("evidence"), ...options };
  async function run(reply, replay = []) {
    const actions = [], keys = new Set();
    const workflow = api.entry(input);
    let turn = workflow.next();
    while (!turn.done) {
      const { name, run, options } = turn.value;
      assert.ok(!keys.has(name), "duplicate journal key " + name);
      keys.add(name);
      if (run) {
        const first = await run();
        if (replay.includes(name)) assert.equal(await run(), first, "interrupted step " + name);
        turn = workflow.next(first);
      } else {
        actions.push({ name, options });
        if (options.model) {
          assert.deepEqual(options.workspace, { type: "existing_worktree", worktreePath: cwd });
          assert.equal(options.thread, undefined);
        }
        const response = reply(name, options);
        turn = workflow.next(response.outcome ? response : { outcome: "done", value: response });
      }
    }
    return { actions, result: turn.value };
  }
  return { run, git, write, commit, input, main, dir: join(runRoot, "exp") };
}
const diagnosis = { needsDesign: false, hypothesis: "PRIVATE HYPOTHESIS" };
const change = { summary: "PRIVATE SUMMARY" };
test("existing evaluators cannot bypass validation", async t => {
  const f = fixture(t, {}, { ...policy, predicates: [target] });
  const { result } = await f.run(() => assert.fail("unexpected agent"));
  assert.equal(result.status, "verification-blocked", result.reason);
  assert.match(result.reason, /counter-metric/);
  assert.equal(existsSync(join(f.dir, "frozen.json")), false);
});
test("verified with self-consistency, quota fallback, evidence retry and blind firewall", async t => {
  const f = fixture(t);
  const { result, actions } = await f.run((name, options) => {
    if (name.includes("diagnose")) return diagnosis;
    if (name.includes("claude-sonnet")) return { outcome: "failed", reason: "usage limit reached" };
    if (name.includes("implement")) { f.write("product", { error: 1, retry: true }); f.commit(); return change; }
    assert.match(name, /blind/);
    assert.doesNotMatch(options.brief, /PRIVATE|hypothesis|ledger\.jsonl|summary/);
    assert.match(options.brief, /diff --git/);
    assert.match(options.brief, /beforeRunId/);
    assert.match(options.brief, /suiteMetrics/);
    return blind;
  });
  assert.equal(result.status, "verified", result.reason);
  assert.equal(result.accepted, f.git("rev-parse", "HEAD"));
  assert.equal(result.infraRetries, 1);
  assert.equal(result.fallbacks.length, 1);
  assert.match(result.warnings.join(), /절대 정확도 미검증/);
  assert.equal(result.evidence.length, 1);
  assert.deepEqual(result.disabledPredicates, policy.disabledPredicates);
  assert.deepEqual(result.catalogPromoteCandidates, policy.catalogPromoteCandidates);
  assert.notEqual(actions.at(-1).options.model.instanceId, actions.at(-2).options.model.instanceId);
  const events = rows(join(f.dir, "events.jsonl"));
  assert.ok(events.every(r => r.level === "info" && r.time && r.stage && r.status));
  assert.ok(events.some(r => r.status === "switch" && r.from === "claudeSonnet" && r.to === "codexAstra"));
  assert.equal(events.at(-1).status, "verified");
  const [ledger] = rows(result.historyPath);
  assert.equal(ledger.hypothesis, diagnosis.hypothesis);
  assert.equal(ledger.action, "adopt");
  assert.ok(ledger.deltas.some(x => x.baseline === -4));
  for (const [attempt, exit] of [[0, 8], [1, 0]]) {
    const path = join(ledger.logPath, "evidence", "attempt-" + attempt);
    assert.equal(json(join(path, "meta.json")).exitCode, exit);
    assert.match(read(join(path, "stdout.log")), /evidence/);
    assert.match(read(join(path, "stderr.log")), /diagnostics/);
  }
});
test("unresolved hard rollback restores best and emits comparison evidence at budget exhaustion", async t => {
  const f = fixture(t);
  const { result } = await f.run(name => {
    if (name.includes("diagnose")) return diagnosis;
    f.write("product", name.startsWith("round-1") ? { error: 3 } : { error: 1, crashes: 1 });
    f.commit();
    return change;
  });
  assert.equal(result.status, "budget-exhausted", result.reason);
  assert.equal(result.accepted, null);
  assert.equal(result.best, f.git("rev-parse", "HEAD"));
  assert.equal(result.evidence.length, 1);
  const ledger = rows(result.historyPath);
  assert.deepEqual(ledger.map(r => r.action), ["refine", "rollback"]);
  assert.equal(ledger[0].candidateCommit, ledger[1].parentCommit);
  assert.ok(ledger[1].deltas.some(x => x.best === -2));
});
test("protected file edits discard only the candidate, while a damaged freeze blocks", async t => {
  for (const damage of [false, true]) {
    const f = fixture(t, { maxRounds: 1 });
    const base = f.git("rev-parse", "HEAD");
    const { result } = await f.run(name => {
      if (name.includes("diagnose")) return diagnosis;
      if (damage) writeFileSync(join(f.dir, "frozen.json"), "tampered");
      else { f.write("runner.cjs", "// changed"); f.commit(); }
      return change;
    });
    assert.equal(result.status, damage ? "verification-blocked" : "budget-exhausted", result.reason);
    assert.equal(f.git("rev-parse", "HEAD"), base);
    assert.equal(result.accepted, null);
  }
});
test("non-quota failures and pinned roles never auto-switch", async t => {
  for (const reason of ["test failed", "quota test failed", "timeout", "rate limit test failed"]) assert.equal(api.classifyAgentFailure(reason), false);
  for (const reason of ["quota exhausted", "rate_limit_exceeded", "Too many requests"]) assert.equal(api.classifyAgentFailure(reason), true);
  const f = fixture(t, { pins: [{ role: "diagnose", model: "geminiNeon" }] });
  const { result, actions } = await f.run(() => ({ outcome: "failed", reason: "quota exceeded" }));
  assert.equal(actions.length, 1);
  assert.equal(result.fallbacks.length, 0);
  assert.equal(result.status, "verification-blocked");
});

test("holdout rollback spends the last round without adopting the candidate", async t => {
  const f = fixture(t, { maxRounds: 1 }, { ...policy, holdoutRequired: true, holdout: [scenario("hidden")] });
  const { result } = await f.run((name, options) => {
    assert.doesNotMatch(options.brief, /hidden/);
    if (name.includes("diagnose")) return diagnosis;
    assert.match(name, /implement/);
    f.write("product", { error: 1, held: 1 });
    f.commit();
    return change;
  });
  assert.equal(result.status, "budget-exhausted", result.reason);
  assert.equal(result.best, null);
  assert.equal(result.accepted, null);
  assert.equal(rows(result.historyPath)[0].action, "rollback");
});
test("blind inconclusive regenerates evidence, then blocks without accepting", async t => {
  const f = fixture(t);
  const { result, actions } = await f.run(name => {
    if (name.includes("diagnose")) return diagnosis;
    if (name.includes("implement")) { f.write("product", { error: 1 }); f.commit(); return change; }
    return { ...blind, verdict: "inconclusive", missingEvidence: ["trace"] };
  });
  assert.equal(result.status, "verification-blocked", result.reason);
  assert.equal(result.reason, "blind inconclusive");
  assert.equal(result.accepted, null);
  assert.equal(actions.filter(a => a.name.includes("-blind-")).length, 2);
  assert.ok(existsSync(join(f.dir, "round-1", "blind-evidence-0", "attempt-0", "meta.json")));
});
test("new asset approval still reaches the same freeze gate", async t => {
  const f = fixture(t, { evalCommand: undefined }, { ...policy, predicates: [{ ...target, formula: " " }, counter, hard] });
  const { result } = await f.run(name => {
    if (name.includes("asset-author")) return { evalCommand: cmd };
    if (name.includes("asset-review")) return { approved: true, observations: "reviewed" };
    assert.equal(name, "asset-approval");
    return { choice: "approve" };
  });
  assert.equal(result.status, "verification-blocked");
  assert.match(result.reason, /invalid predicate/);
  assert.equal(existsSync(join(f.dir, "frozen.json")), false);
});
test("partial evidence, mismatched run ids and contradictory case status fail closed", () => {
  const before = sample(5), after = { ...sample(), runId: "after" };
  before.cases[0].artifacts = [{ path: "a", digest: "a" }];
  after.cases[0].artifacts = [{ path: "b", digest: "b" }];
  const item = { ...rule, beforeRunId: "r", afterRunId: "after", beforePath: "a", afterPath: "b" };
  assert.equal(api.validEvidence(policy, [before], [after], [item]), true);
  for (const side of [before, after]) {
    const events = side.cases[0].events;
    side.cases[0].events = [{ key: "other", offsetMs: 10 }];
    assert.equal(api.validEvidence(policy, [before], [after], [item]), false);
    side.cases[0].events = events;
  }
  for (const patch of [{ metricKeys: [] }, { afterRunId: "r" }, { beforePath: "b" }, { loop: "open" }])
    assert.equal(api.validEvidence(policy, [before], [after], [{ ...item, ...patch }]), false);
  before.cases[0].status = "pass";
  assert.match(api.validateEvalRun(before, plan, policy, ["A"]), /invalid status/);
});

test("stalled still reports best evidence without adopting an unresolved candidate", async t => {
  const f = fixture(t, { maxStale: 1 });
  const { result } = await f.run(name => {
    if (name.includes("diagnose")) return diagnosis;
    f.write("product", { error: 6 });
    f.commit();
    return change;
  });
  assert.equal(result.status, "stalled", result.reason);
  assert.equal(result.best, f.git("rev-parse", "HEAD"));
  assert.equal(result.accepted, null);
  assert.equal(result.evidence.length, 1);
  assert.deepEqual(json(join(f.dir, "report.json")), result);
});
test("the documented example is executable policy data", () => {
  const text = readFileSync(new URL("../docs/perf-verify-loop.md", import.meta.url), "utf8");
  const example = JSON.parse(text.split("```json")[1].split("```")[0]);
  assert.equal(api.validatePolicy(example, ["A"]), undefined);
});

test("provider limit messages trigger fallback but quoted assertions and failures do not", () => {
  for (const reason of [
    "You've hit your limit · resets 3pm", "You've hit your weekly limit · resets Sunday",
    "5-hour limit reached", "usage_limit_reached", "RESOURCE_EXHAUSTED",
    "You have exhausted your capacity... Your quota will reset",
  ]) assert.equal(api.classifyAgentFailure(reason), true, reason);
  for (const reason of [
    "test failed: expected 'quota exceeded' message", "AssertionError: RESOURCE_EXHAUSTED",
    "tests failed\nusage_limit_reached", "assert: You've hit your limit · resets 3pm",
    "test suite failed: quota exhausted", "timeout", "model failed", "quota will reset",
  ]) assert.equal(api.classifyAgentFailure(reason), false, reason);
});

test("preflight rejects primary checkout and reuses only the same worktree and experiment input", async t => {
  const f = fixture(t);
  await assert.rejects(api.preflight({ ...f.input, worktreePath: f.main }, f.dir), /linked worktree/);
  const head = await api.preflight(f.input, f.dir);
  assert.deepEqual(await api.preflight(f.input, f.dir), head);
  await assert.rejects(api.preflight({ ...f.input, requirement: "different" }, f.dir), /conflicting record/);
});
test("git returns a complete diff exceeding the default one MiB buffer", async t => {
  const f = fixture(t);
  f.write("product", "x".repeat(1024 * 1024) + "end-of-diff");
  const diff = await api.git(f.input, "diff", "--no-ext-diff", "--binary", "HEAD", "--");
  assert.ok(diff.length > 1024 * 1024);
  assert.match(diff, /end-of-diff/);
});
test("a changed result file invalidates a completed command", async t => {
  const path = temp(t), p = { ...payload, worktreePath: path, runRoot: path };
  const spec = { executable: process.execPath, args: ["-e", "require('fs').writeFileSync(process.argv[2], 'original')"] };
  const run = () => api.runCommand(p, "check", spec, {});
  assert.equal((await run()).result, "original");
  writeFileSync(join(path, "exp", "check", "result.json"), "different");
  await assert.rejects(run(), /invalid receipt/);
});
test("rollback replays safely after side effects and retains uncommitted work in stash", async t => {
  const f = fixture(t, { maxRounds: 1 });
  const { result } = await f.run(name => {
    if (name.includes("diagnose")) return diagnosis;
    f.write("product", "pending change");
    f.write("new-file", "untracked");
    return change;
  }, ["preflight", "freeze", "round-1-restore", "round-1-ledger", "result"]);
  assert.equal(result.status, "budget-exhausted", result.reason);
  assert.equal(f.git("stash", "list").split("\n").length, 1);
  assert.equal(f.git("show", "stash@{0}:product"), "pending change");
  assert.equal(f.git("show", "stash@{0}^3:new-file"), "untracked");
  assert.equal(f.git("status", "--porcelain"), "");
  assert.equal(rows(result.historyPath).length, 1);
});
test("scope and duplicate tree are rejected before any candidate command", async t => {
  const f = fixture(t);
  const { result } = await f.run(name => {
    if (name.includes("diagnose")) return diagnosis;
    if (name.startsWith("round-1")) { f.write("unapproved", "outside allowed scope"); f.commit(); }
    else f.git("commit", "-qm", "no change", "--allow-empty");
    return change;
  });
  assert.equal(result.status, "budget-exhausted", result.reason);
  assert.deepEqual(rows(result.historyPath).map(r => r.reason), ["candidate scope", "duplicate tree"]);
  for (const n of [1, 2]) assert.equal(existsSync(join(f.dir, "round-" + n, "build")), false);
});
test("needs-design is terminal and does not invoke an implementer", async t => {
  const f = fixture(t);
  const { result, actions } = await f.run(() => ({ ...diagnosis, needsDesign: true }));
  assert.equal(result.status, "needs-design", result.reason);
  assert.equal(actions.length, 1);
  assert.equal(rows(result.historyPath)[0].candidateCommit, null);
});
test("stale ledger lock still returns a report without reissuing the same step", async t => {
  const f = fixture(t, { maxRounds: 1 });
  const { result } = await f.run(name => {
    if (name.includes("diagnose")) return diagnosis;
    writeFileSync(join(f.dir, "ledger.jsonl.lock"), "busy");
    f.write("product", { error: 3 });
    f.commit();
    return change;
  });
  assert.equal(result.status, "verification-blocked");
  assert.match(result.reason, /ledger.jsonl.lock/);
  assert.deepEqual(json(join(f.dir, "report.json")), result);
  assert.equal(read(join(f.dir, "ledger.jsonl.lock")), "busy");
  assert.equal(result.accepted, null);
});
for (const [label, product, status, expected] of [
  ["altered measurement artifact", { error: 1, corrupt: true }, "verification-blocked", /invalid artifact/],
  ["critical regression", { error: 1, coverage: 0 }, "budget-exhausted", /coverage/],
]) test(label + " cannot become best", async t => {
  const f = fixture(t, { maxRounds: 1, maxInfraRetries: 0 });
  const { result } = await f.run(name => {
    if (name.includes("diagnose")) return diagnosis;
    f.write("product", product);
    f.commit();
    return change;
  });
  assert.equal(result.status, status, result.reason);
  assert.match(result.reason, expected);
  assert.equal(result.best, null);
  assert.equal(result.accepted, null);
});
const finding = severity => ({ severity, observation: "review", location: "product", evidenceRefs: ["trace"] });
for (const [label, review, status, keep] of [
  ["major", { ...blind, findings: [finding("major")] }, "budget-exhausted", true],
  ["reject", { ...blind, verdict: "reject" }, "budget-exhausted", true],
  ["blocker", { ...blind, findings: [finding("blocker")] }, "budget-exhausted", false],
  ["review failure", { outcome: "failed", reason: "test failed: expected 'quota exceeded' message" }, "verification-blocked", true],
  ["invalid holdout", null, "verification-blocked", true],
]) test("best after " + label, async t => {
  const f = fixture(t, { maxRounds: 1, maxInfraRetries: 0 }, review ? policy : { ...policy, holdout: [scenario("hidden")] });
  let candidate;
  const { result, actions } = await f.run(name => {
    if (name.includes("diagnose")) return diagnosis;
    if (name.includes("implement")) {
      f.write("product", { error: 1, invalidHeld: !review });
      f.commit();
      candidate = f.git("rev-parse", "HEAD");
      return change;
    }
    assert.ok(review);
    return review;
  });
  assert.equal(result.status, status, result.reason);
  assert.equal(result.best, keep ? candidate : null);
  assert.equal(result.accepted, null);
  assert.equal(result.evidence.length, Number(keep));
  assert.equal(actions.filter(a => a.name.includes("blind")).length, Number(Boolean(review)));
});
