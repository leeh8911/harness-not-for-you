import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.tdd_evidence import detect, diagnostics


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'repo'
        self.root.mkdir()
        self.git("init", "-q")
        self.source = self.root / "source.py"
        self.source.write_text("a = 1\n")
        self.git("add", ".")
        self.git("-c", "user.name=Tester", "-c", "user.email=test@example.org", "commit", "-qm", "base")
        self.command = f'"{sys.executable}" check.py'
        (self.root / "check.py").write_text("print('AssertionError: expected 2')\nexit(1)\n")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root)

    def run_stage(self, stage, **kwargs):
        args = dict(worktreePath=str(self.root), stage=stage, testCommand=self.command, **kwargs)
        if stage != "baseline":
            args.update(directory=self.last["directory"], tree=self.last["tree"])
        proc = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "scripts/tdd_evidence.py")],
                              env={**os.environ, 'TMPDIR': str(self.root.parent)}, input=json.dumps(args), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.last = json.loads(proc.stdout)
        return self.last

    def test_worktree_index_untracked_and_failure_signature(self):
        self.source.write_text("a = 2\n")
        self.git("add", ".")
        original = self.git("write-tree")
        self.run_stage("baseline")
        test = self.root / "test_a.py"
        test.write_text("assert a == 2\n")
        red = self.run_stage("red", expectedFailure="expected 2")
        self.assertEqual(red["failure"], "expected")
        self.assertEqual(red["testFiles"], ["test_a.py"])
        self.assertEqual(self.git("write-tree"), original)
        test.write_text("pytest.skip()\n")
        (self.root / "check.py").write_text("print('ModuleNotFoundError: expected 2')\nexit(1)\n")
        result = self.run_stage("green", expectedFailure="expected 2")
        self.assertEqual(result["failure"], "environment")
        self.assertTrue(result["removedAssertion"] and result["addedSkip"])
        self.assertTrue((Path(result["directory"]) / "green.diff").exists())

    def test_warnings_compare_content_and_multiplicity(self):
        self.assertEqual(diagnostics("/p/file.ts\n  1:2 warning message rule"),
                         diagnostics("/p/file.ts\n  9:2 warning message rule"))
        lint = self.root / "lint.py"
        lint.write_text("print('a.py:1:2: W1 first')\nexit(1)")
        opts = dict(staticCommand=f'"{sys.executable}" lint.py', staticMode="new-only")
        self.assertEqual(self.run_stage("baseline", **opts)["staticStatus"], "baseline")
        lint.write_text("print('a.py:4:1: W1 first')\nprint('b.py:4:1: W1 first')\nexit(1)")
        result = self.run_stage("final", runStatic=True, **opts)
        self.assertEqual(result["newWarnings"], 1)
        self.assertEqual(result["staticExit"], 1)

    def test_detects_read_only_project_lint_and_rejects_compilation_as_red(self):
        (self.root / "package.json").write_text('{"scripts":{"lint":"eslint . --fix"}}')
        self.assertEqual(detect(self.root), "")
        (self.root / "package.json").write_text('{"scripts":{"lint":"eslint ."}}')
        self.assertIn("lint", detect(self.root))
        self.run_stage("baseline", staticMode="off")
        (self.root / "check.py").write_text("print('foo.cpp:5:7: error: expected 2')\\nexit(1)")
        self.assertEqual(self.run_stage("red", expectedFailure="expected 2")["failure"], "environment")

    def test_distinct_nonexecution_and_mutation(self):
        self.assertEqual(self.run_stage("baseline")["staticStatus"], "not-run")
        self.assertEqual(self.run_stage("off", runStatic=True, staticMode="off")["staticStatus"], "off")
        self.assertEqual(self.run_stage("ci", runStatic=True, heavyCheck=True)["staticStatus"], "ci")
        (self.root / "check.py").write_text("open('unexpected', 'w').close()")
        self.assertEqual(self.run_stage("test")["failure"], "mutated")

    def test_workflow_step_runs_collector_and_projects_metrics(self):
        import shutil
        from scripts.workflow_metrics import metrics
        node = shutil.which("node")
        if not node or int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"])) < 23:
            self.skipTest("Node with TypeScript stripping required")
        home = self.root.parent
        state = home / ".agent-harness"
        state.mkdir()
        state.joinpath("state.json").write_text(json.dumps({
            "python_bin": sys.executable, "repo_dir": str(Path(__file__).resolve().parents[1]),
        }), encoding="utf-8")
        (self.root / "calc.js").write_text("module.exports = 1")
        (self.root / "check.js").write_text("require('./check.test')")
        proc = subprocess.run([node, str(Path(__file__).with_name("tdd-runtime.mjs")), str(self.root)],
                              env={**os.environ, "HOME": str(home), "USERPROFILE": str(home), "TMPDIR": str(home)},
                              capture_output=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        record = metrics({"run": {"workflow": "autonomous-dev", "status": "completed", "result": result},
                          "steps": []})
        self.assertTrue(record["firstVerificationPassed"])
        self.assertEqual(record["evidence"][1]["testFiles"], 1)
        self.assertNotIn(str(home), json.dumps(record))
