import json
import pathlib
import subprocess
import sys
import unittest

from scripts.workflow_metrics import metrics


class TestMetrics(unittest.TestCase):
    def test_depth_audit_rejections_and_diagnosis_only(self):
        record = metrics({
            "run": {"workflow": "root-cause-fix", "status": "completed",
                    "result": {"status": "diagnosed", "diagnosisState": "confirmed",
                               "verificationState": "not-run", "separateIssues": ["private"],
                               "unresolvedInternalCause": None}},
            "steps": [
                {"kind": "agent", "name": "diagnose/gemini-4-neon/high", "result": {"state": "candidate"}},
                {"kind": "agent", "name": "depth-audit/gpt-6.3-astra/medium",
                 "result": {"verdict": "shallow", "gaps": [{"check": "private"}]}},
                {"kind": "agent", "name": "experiment/claude-sonnet-5-5/high", "result": {"summary": "private"}},
                {"kind": "agent", "name": "diagnose-1/gemini-4-neon/high", "result": {"state": "candidate"}},
                {"kind": "agent", "name": "depth-audit-1/gpt-6.3-astra/medium",
                 "result": {"verdict": "sufficient", "rationale": "private"}},
            ],
        })
        self.assertNotIn("private", json.dumps(record))
        self.assertEqual(record["agents"][0]["diagnosisState"], "candidate")
        self.assertEqual(record["agents"][1]["gaps"], 1)
        self.assertEqual(record["depthAuditsStarted"], 2)
        self.assertEqual(record["shallowAudits"], 1)
        self.assertEqual(record["experimentsStarted"], 1)
        self.assertEqual(record["separateIssues"], 1)
        self.assertEqual(record["outcome"], "diagnosed")
        self.assertEqual(record["diagnosisState"], "confirmed")
        self.assertEqual(record["verificationState"], "not-run")
        self.assertFalse(record["unresolvedInternalCause"])

    def test_recovery_does_not_imply_internal_diagnosis(self):
        record = metrics({
            "run": {"workflow": "root-cause-fix", "status": "completed",
                    "result": {"status": "needs-followup", "diagnosisState": "inconclusive",
                               "verificationState": "verified", "unresolvedInternalCause": {"nextCheck": "private"}}},
            "steps": [{"kind": "agent", "name": "verify-fix", "result": {"livePathVerified": True}}],
        })
        self.assertNotIn("private", json.dumps(record))
        self.assertTrue(record["unresolvedInternalCause"])
        self.assertTrue(record["agents"][0]["livePathVerified"])
        self.assertEqual(record["verificationState"], "verified")
        self.assertEqual(record["diagnosisState"], "inconclusive")

    def test_inconclusive_audit_and_unknown_values_are_safe(self):
        record = metrics({
            "run": {"workflow": "root-cause-fix", "status": "completed",
                    "result": {"status": "needs-followup", "diagnosisState": "private", "verificationState": "private"}},
            "steps": [{"kind": "agent", "name": "depth-audit", "result": {"verdict": verdict}}
                      for verdict in ("inconclusive", "private")],
        })
        self.assertNotIn("private", json.dumps(record))
        self.assertEqual(record["inconclusiveAudits"], 1)
        self.assertEqual(record["shallowAudits"], 0)
        self.assertIsNone(record["diagnosisState"])

    def test_safe_projection_of_steps_and_rework(self):
        private = "DO_NOT_EXPORT"
        times = {"startedAt": "2026-12-01T13:00:00+09:00", "endedAt": "2026-12-01T04:00:01.500Z"}
        report = {
            "run": {**times, "workflow": "autonomous-dev", "title": private, "status": "completed",
                    "tags": ["high-risk", "difficulty-exceptional", private],
                    "result": {"status": "accepted-with-findings", "changedFiles": [private]}},
            "steps": [
                {"kind": "ask", "result": private},
                {"kind": "agent", "name": "intent-revision-1-plan-astra/gpt-6.3-astra/ultra",
                 "status": "completed", "result": {"summary": private}},
                {"kind": "agent", "name": "tdd-green-fallback-opus/claude-opus-5-5/high",
                 "result": {"passedTests": 1, "failedTests": 0, "testOutputSnippet": private}},
                {"kind": "agent", "name": "fix-green-1/gpt-6.3-astra/persistent",
                 "status": "completed", "attempts": 2, "said": private, **times},
                {"kind": "agent", "name": "verify-neon-1/gemini-4-neon/high",
                 "result": {"unitTestsPassed": False, "findings": [{"severity": "blocker", "location": private}]}},
                {"kind": "agent", "name": f"{private}/{private}/{private}", "status": private, "detail": private,
                 "result": {"passedTests": private, "verifyPassed": private, "verdict": private}},
            ],
        }
        script = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "workflow_metrics.py"
        proc = subprocess.run([sys.executable, "-B", str(script)], input=json.dumps(report),
                              capture_output=True, text=True, check=True)
        self.assertNotIn(private, proc.stdout + proc.stderr)
        record = json.loads(proc.stdout)
        self.assertEqual(record["elapsedMs"], 1500)
        self.assertEqual(record["fixRoundsStarted"], 1)
        self.assertEqual(record["fallbacksStarted"], 1)
        self.assertEqual(record["outcome"], "accepted-with-findings")
        planning, fallback, repair, verify, unknown = record["agents"]
        self.assertEqual(planning["stage"], "plan")
        self.assertEqual(planning["requestedEffort"], "ultra")
        self.assertEqual(fallback["failedTests"], 0)
        self.assertEqual(repair["elapsedMs"], 1500)
        self.assertEqual(repair["requestedModel"], "gpt-6.3-astra")
        self.assertEqual(repair["requestedEffort"], "persistent")
        self.assertEqual(repair["attempts"], 2)
        self.assertEqual(verify["blockers"], 1)
        self.assertFalse(verify["unitTestsPassed"])
        self.assertIsNone(unknown["requestedModel"])

    def test_interrupted_and_legacy_runs_do_not_invent_usage_effort_or_results(self):
        record = metrics({
            "run": {"workflow": "cross-review", "status": "paused", "endedAt": None},
            "steps": [{"kind": "agent", "name": "review-codex-astra", "status": "failed",
                       "result": None, "detail": "private"}],
        })
        self.assertIsNone(record["outcome"])
        self.assertIsNone(record["elapsedMs"])
        agent = record["agents"][0]
        self.assertIsNone(agent["requestedEffort"])
        self.assertIsNone(agent["requestedModel"])
        self.assertIsNone(agent["attempts"])
        self.assertNotIn("failedTests", agent)
        self.assertNotIn("usage", agent)

    def test_retired_sol_runs_keep_their_model_and_stage(self):
        record = metrics({
            "run": {"workflow": "autonomous-dev", "status": "completed"},
            "steps": [{"kind": "agent", "name": name, "status": "completed"}
                      for name in ("triage-sol/gpt-6.2-sol/medium", "plan-sol/gpt-6.2-sol/medium")],
        })
        self.assertEqual(
            [(a["stage"], a["requestedModel"], a["requestedEffort"]) for a in record["agents"]],
            [("triage", "gpt-6.2-sol", "medium"), ("plan", "gpt-6.2-sol", "medium")])

    def test_review_and_debug_indicators_are_not_counted_as_confirmed_defects(self):
        result = metrics({
            "run": {"workflow": "root-cause-fix", "status": "completed", "result": {"status": "needs-followup"}},
            "steps": [
                {"kind": "agent", "name": "review-claude-opus/claude-opus-5-5/high",
                 "result": {"verdict": "revise", "criticalRisks": ["risk"], "missingGaps": []}},
                {"kind": "agent", "name": "verify-fix", "result": {"rootCauseAddressed": False, "findings": []}},
            ],
        })
        review, debug = result["agents"]
        self.assertEqual(review["criticalRisks"], 1)
        self.assertEqual(review["verdict"], "revise")
        self.assertEqual(debug["findings"], 0)
        self.assertFalse(debug["rootCauseAddressed"])

    def test_development_evidence_and_findings_are_projected_without_prose(self):
        result = {
            "firstVerificationPassed": False, "fixes": 1, "fallback": True, "recovery": "coupled_test",
            "verificationGate": "major", "findings": [
                {"severity": "minor", "category": "test_quality", "description": "private"},
                {"severity": "major", "category": "behavior"}, {"category": "private"}],
            "evidence": [{"stage": "tdd-refactor", "elapsedMs": 25, "exitCode": 1, "decision": "changed",
                          "failure": "coupled_test", "rationale": "private", "testFiles": ["private"],
                          "buildFailed": True, "declarationFiles": ["private"]},
                         {"stage": "fix-green-1", "staticMode": "new-only", "staticStatus": "new",
                          "newWarnings": 2, "exception": "private"},
                         {"stage": "fix-green-2", "staticStatus": "unparsed"}],
        }
        record = metrics({"run": {"workflow": "autonomous-dev", "status": "completed", "result": result},
                          "steps": [{"kind": "agent", "name": "tdd-recovery"}]})
        self.assertNotIn("private", json.dumps(record))
        self.assertEqual(record["recoveriesStarted"], 1)
        self.assertEqual(record["categoryCounts"]["test_quality"], 1)
        self.assertEqual(record["severityCounts"]["major"], 1)
        self.assertFalse(record["firstVerificationPassed"])
        self.assertEqual(record["evidence"][0]["testFiles"], 1)
        self.assertTrue(record["evidence"][0]["buildFailed"])
        self.assertEqual(record["evidence"][0]["declarationFiles"], 1)
        self.assertTrue(record["evidence"][1]["staticException"])
        self.assertEqual(record["evidence"][2]["staticStatus"], "unparsed")

    def test_stopped_gate_joins_journal_evidence_and_decision(self):
        record = metrics({"run": {"workflow": "autonomous-dev", "status": "stopped"}, "steps": [
            {"kind": "step", "name": "evidence-tdd-red", "result": json.dumps({
                "stage": "tdd-red", "elapsedMs": 20, "failure": "expected", "directory": "private"})},
            {"kind": "step", "name": "decision-tdd-red",
             "result": {"stage": "tdd-red", "failure": "red", "decision": "private"}},
        ]})
        self.assertEqual(record["evidence"], [{"stage": "tdd-red", "elapsedMs": 20, "failure": "red"}])
        self.assertNotIn("private", json.dumps(record))

    def test_in_thread_cli_accepts_one_receipt_or_a_sequence_without_copying_raw_fields(self):
        row = {"stage": "fix-red-1", "testFiles": ["private"], "registrationFiles": ["private"],
               "directory": "private", "elapsedMs": 24, "exitCode": 1, "failure": "expected"}
        rows = [row, {"stage": "fix-green-1"}, {"stage": "fix-red-2"}, {"stage": "tdd-recovery"}]
        script = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "workflow_metrics.py"
        for payload in [row, rows, {"evidence": rows, "firstVerificationPassed": False}]:
            proc = subprocess.run([sys.executable, str(script)], input=json.dumps(payload),
                                  text=True, capture_output=True, check=True)
            self.assertNotIn("private", proc.stdout)
            record = json.loads(proc.stdout)
            self.assertEqual(record["mode"], "in-thread")
            self.assertEqual(record["fixRoundsStarted"], 1 if payload is row else 2)
            self.assertEqual(record["evidence"][0]["registrationFiles"], 1)
            self.assertEqual(record["evidence"][0]["elapsedMs"], 24)
            self.assertNotIn("outcome", record)
