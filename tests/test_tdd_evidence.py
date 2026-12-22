import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.tdd_evidence import diagnostics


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

    def test_distinct_nonexecution_and_mutation(self):
        self.assertEqual(self.run_stage("baseline")["staticStatus"], "not-run")
        self.assertEqual(self.run_stage("off", runStatic=True, staticMode="off")["staticStatus"], "off")
        self.assertEqual(self.run_stage("ci", runStatic=True, heavyCheck=True)["staticStatus"], "ci")
        (self.root / "check.py").write_text("open('unexpected', 'w').close()")
        self.assertEqual(self.run_stage("test")["failure"], "mutated")
