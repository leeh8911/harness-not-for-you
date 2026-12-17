#!/usr/bin/env python3
"""Project one 't3 workflow show RUN --json' onto safe evaluation fields."""

import datetime as dt
import json
import math
import pathlib
import sys


REGISTRY = pathlib.Path(__file__).resolve().parents[1] / "workflows" / "models.json"
MODELS = {item["model"] for item in json.loads(REGISTRY.read_text(encoding="utf-8")).values()}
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
    "tdd-red", "tdd-green-fallback", "tdd-green", "tdd-refactor", "fix-red", "fix-green",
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
    for key in ("findings", "scenariosMissingOrFailed", "criticalRisks", "missingGaps",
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


def metrics(report):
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
        sys.exit("Expected one T3 workflow show --json report on stdin.")
