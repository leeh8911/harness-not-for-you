#!/usr/bin/env python3
"""Project T3 run reports or in-thread TDD receipts onto safe evaluation fields."""

import datetime as dt
import json
import math
import pathlib
import sys


REGISTRY = pathlib.Path(__file__).resolve().parents[1] / "workflows" / "models.json"
HISTORICAL_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "gpt-6.2-astra", "gpt-6.2-sol"}
MODELS = {item["model"] for item in json.loads(REGISTRY.read_text(encoding="utf-8")).values()} | HISTORICAL_MODELS
EFFORTS = {"low", "medium", "high", "xhigh", "max", "ultra", "persistent"}
WORKFLOWS = {"autonomous-dev", "cross-review", "root-cause-fix"}
STATES = {"completed", "failed", "running", "waiting", "paused", "stopped", "skipped", "cancelled"}
PROFILE = {
    "standard", "high-risk", "risk-standard", "risk-high-risk", "local", "cross-module", "clear", "ambiguous",
    "difficulty-standard", "difficulty-complex", "difficulty-hard", "difficulty-exceptional", "difficulty-long-horizon",
}
# Never copy a raw name, title, tool output, error, prompt, file, or reviewer comment.
STAGES = (
    "triage", "interview-turn", "save-confirmed-intent", "plan", "design-review",
    "reconcile-gap", "preserve-intent", "apply-deferred", "incorporate-gap", "revise-plan",
    "tdd-red", "tdd-green-fallback", "tdd-green", "tdd-refactor", "tdd-recovery", "fix-red", "fix-green",
    "diagnose", "depth-audit", "experiment", "apply-fix", "verify-fix", "verify", "review", "synthesize",
)


def allowed(value, choices):
    return value if isinstance(value, str) and value in choices else None


def elapsed_ms(record):
    start, end = record.get("startedAt"), record.get("endedAt")
    if not start or not end:
        return None
    # Python 3.10 on Ubuntu 22.04 requires an explicit UTC offset.
    delta = dt.datetime.fromisoformat(end.replace("Z", "+00:00")) - dt.datetime.fromisoformat(start.replace("Z", "+00:00"))
    return round(delta.total_seconds() * 1000)


def agent_metrics(step):
    name, _, route = step["name"].partition("/")
    model, _, effort = route.partition("/")
    if name.startswith("intent-revision-"):
        name = name.split("-", 3)[-1]
    stage = next((s for s in STAGES if name == s or name.startswith(s + "-")), None)
    row = {
        "stage": stage,
        "requestedModel": allowed(model, MODELS),
        "requestedEffort": allowed(effort, EFFORTS),
        "state": allowed(step.get("status"), STATES),
        "elapsedMs": elapsed_ms(step),
        "attempts": step.get("attempts") if type(step.get("attempts")) is int else None,
    }
    result = step.get("result")
    if not isinstance(result, dict):
        return row
    for key in ("passedTests", "failedTests"):
        count = result.get(key)
        if type(count) in (int, float) and math.isfinite(count):
            row[key] = count
    for key in ("passed", "unitTestsPassed", "verifyPassed", "rootCauseAddressed", "livePathPassed", "livePathVerified"):
        if isinstance(result.get(key), bool):
            row[key] = result[key]
    for key in ("findings", "scenariosMissingOrFailed", "scenariosFailed", "criticalRisks", "missingGaps",
                "unsupportedRestrictions", "unsupportedRestrictionsFound", "disagreements", "gaps", "separateIssues"):
        if isinstance(result.get(key), list):
            row[key] = len(result[key])
    if stage == "verify" and isinstance(result.get("findings"), list):
        row["blockers"] = sum(isinstance(f, dict) and f.get("severity") == "blocker" for f in result["findings"])
    if stage == "review":
        row["verdict"] = allowed(result.get("verdict"), {"approve", "approve-with-changes", "revise", "reject"})
    if stage == "depth-audit":
        row["verdict"] = allowed(result.get("verdict"), {"sufficient", "shallow", "blocked", "inconclusive"})
    if stage == "diagnose":
        row["diagnosisState"] = allowed(result.get("state"), {"candidate", "blocked", "inconclusive"})
    return row


CATEGORIES = {"behavior", "structure", "static", "test_quality"}
SEVERITIES = {"blocker", "major", "minor"}
FAILURES = {"environment", "implementation", "coupled_test", "unknown", "unexpected", "agent",
            "scope", "decision", "report", "red", "empty", "build", "preexisting", "mutated", "collector", "test-evidence"}
DECISIONS = {"changed", "no_change", "deferred", "expected", "characterization", "already_satisfied"}
STATIC = {"off", "ci", "not-run", "baseline", "error", "unparsed", "no-baseline", "new", "clean"}


def journal(report):
    rows = {}
    for step in report["steps"]:
        if not step.get("name", "").startswith(("evidence-", "decision-")):
            continue
        value = step.get("result")
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                continue
        if isinstance(value, dict) and isinstance(value.get("stage"), str):
            rows.setdefault(value["stage"], {}).update(value)
    return list(rows.values())


def observation(row):
    name = row.get("stage")
    if not isinstance(name, str):
        return {}
    stage = next((s for s in ("baseline", *STAGES) if name == s or name.startswith(s + "-")), None)
    data = {"stage": stage}
    for field in ("elapsedMs", "exitCode", "newWarnings", "staticExit", "passedTests", "failedTests"):
        if type(row.get(field)) is int:
            data[field] = row[field]
    for field in ("testFiles", "changedFiles", "declarationFiles", "registrationFiles", "deletedTestFiles"):
        if isinstance(row.get(field), list):
            data[field] = len(row[field])
    for field in ("addedSkip", "deletedTest", "removedAssertion", "buildFailed"):
        if type(row.get(field)) is bool:
            data[field] = row[field]
    for field, choices in (("failure", FAILURES), ("cause", FAILURES), ("decision", DECISIONS),
                           ("staticMode", {"off", "new-only", "report"}), ("staticStatus", STATIC)):
        if allowed(row.get(field), choices):
            data[field] = row[field]
    if row.get("exception"):
        data["staticException"] = True
    return data


def development_metrics(report, result, agents):
    result = result if isinstance(result, dict) else {}
    rows = result.get("evidence")
    if not isinstance(rows, list):
        rows = journal(report)
    checks = [observation(row) for row in rows if isinstance(row, dict)]
    record = {"evidence": checks}
    if type(result.get("firstVerificationPassed")) is bool:
        record["firstVerificationPassed"] = result["firstVerificationPassed"]
    if type(result.get("fixes")) is int:
        record["fixes"] = result["fixes"]
    if type(result.get("fallback")) is bool:
        record["fallback"] = result["fallback"]
    for field, choices in (("verificationGate", SEVERITIES), ("recovery", {"none", "implementation", "coupled_test"})):
        if allowed(result.get(field), choices):
            record[field] = result[field]
    record["recoveriesStarted"] = sum(a["stage"] == "tdd-recovery" for a in agents)
    findings = result.get("findings")
    if not isinstance(findings, list):
        findings = []
        for step in report["steps"]:
            value = step.get("result")
            if step["kind"] == "agent" and isinstance(value, dict) and isinstance(value.get("findings"), list):
                findings.extend(value["findings"])
    for key, choices in (("category", CATEGORIES), ("severity", SEVERITIES)):
        record[key + "Counts"] = {
            value: sum(isinstance(f, dict) and f.get(key) == value for f in findings)
            for value in sorted(choices)
        }
    return record


def in_thread_metrics(report):
    # Only aggregate stages actually observed. Receipts alone cannot prove a verdict.
    if isinstance(report, list):
        report = {"evidence": report}
    elif isinstance(report, dict) and "stage" in report:
        report = {"evidence": [report]}
    rows = report["evidence"]
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("stage"), str) for r in rows):
        raise ValueError("Invalid TDD receipts")
    record = development_metrics({"steps": []}, report, [])
    record.update(workflow="autonomous-dev", mode="in-thread")
    stages = [r["stage"] for r in rows]
    record["recoveriesStarted"] = stages.count("tdd-recovery")
    record["fallbacksStarted"] = stages.count("tdd-green-fallback")
    record["fixRoundsStarted"] = len({s.split("-", 2)[-1] for s in stages if s.startswith(("fix-red-", "fix-green-"))})
    return record


def metrics(report):
    if isinstance(report, list) or isinstance(report, dict) and "run" not in report:
        return in_thread_metrics(report)
    run = report["run"]
    result = run.get("result")
    outcome = result.get("status") if isinstance(result, dict) else None
    agents = [agent_metrics(step) for step in report["steps"] if step["kind"] == "agent"]
    record = {
        "workflow": allowed(run["workflow"], WORKFLOWS),
        "profile": [tag for tag in run.get("tags", []) if allowed(tag, PROFILE)],
        "state": allowed(run["status"], STATES),
        "outcome": allowed(outcome, {"verified", "accepted-with-findings", "intent-confirmed",
                                     "fixed-and-verified", "needs-followup", "diagnosed"}),
        "elapsedMs": elapsed_ms(run),
        "fixRoundsStarted": sum(a["stage"] == "fix-green" for a in agents),
        "fallbacksStarted": sum(a["stage"] == "tdd-green-fallback" for a in agents),
        "agents": agents,
    }
    if record["workflow"] == "autonomous-dev":
        record.update(development_metrics(report, result, agents))
        # A coverage-only fix can complete in the test phase.
        names = {step["name"].partition("/")[0].split("-")[-1] for step in report["steps"]
                 if step["kind"] == "agent" and step["name"].startswith(("fix-red-", "fix-green-"))}
        if names:
            record["fixRoundsStarted"] = len(names)
    if record["workflow"] == "root-cause-fix":
        result = result if isinstance(result, dict) else {}
        record["diagnosisState"] = allowed(result.get("diagnosisState"), {"confirmed", "blocked", "inconclusive"})
        record["verificationState"] = allowed(result.get("verificationState"), {"not-run", "verified", "unverified"})
        audits = [a for a in agents if a["stage"] == "depth-audit"]
        record["depthAuditsStarted"] = len(audits)
        record["shallowAudits"] = sum(a.get("verdict") == "shallow" for a in audits)
        record["inconclusiveAudits"] = sum(a.get("verdict") == "inconclusive" for a in audits)
        record["experimentsStarted"] = sum(a["stage"] == "experiment" for a in agents)
        if isinstance(result.get("separateIssues"), list):
            record["separateIssues"] = len(result["separateIssues"])
        if "unresolvedInternalCause" in result:
            record["unresolvedInternalCause"] = isinstance(result["unresolvedInternalCause"], dict)
    return record


if __name__ == "__main__":
    try:
        print(json.dumps(metrics(json.load(sys.stdin)), separators=(",", ":")))
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        sys.exit("Expected a T3 run report or TDD receipts as JSON on stdin.")
