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
        self.assertEqual(result["failure"], "build")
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
        self.assertEqual(self.run_stage("red", expectedFailure="expected 2")["failure"], "build")

    def test_distinct_nonexecution_and_mutation(self):
        self.assertEqual(self.run_stage("baseline")["staticStatus"], "not-run")
        self.assertEqual(self.run_stage("off", runStatic=True, staticMode="off")["staticStatus"], "off")
        self.assertEqual(self.run_stage("ci", runStatic=True, heavyCheck=True)["staticStatus"], "ci")
        (self.root / "check.py").write_text("open('unexpected', 'w').close()")
        self.assertEqual(self.run_stage("test")["failure"], "mutated")

    def test_workflow_step_runs_collector_and_projects_metrics(self):
        self.check_workflow("initial")

    def test_workflow_matches_a_later_regression_to_the_real_node_failure(self):
        result = self.check_workflow("late-repair")
        receipt = next(row for row in result["evidence"] if row["stage"] == "fix-red-2")
        self.assertEqual(receipt["regressions"], [{
            "id": "B2-1", "previousId": "B1-1", "duplicateIds": ["B2-2"], "failureLine": "expected total 3",
        }])
        self.assertEqual(result["fixes"], 2)

    def check_workflow(self, mode):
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
        (self.root / "check.js").write_text(
            "require('node:assert').equal(process.env.PYTHONUTF8, '0'); "
            "if (require('fs').existsSync('check.test.js')) require('./check.test')")
        proc = subprocess.run([node, str(Path(__file__).with_name("tdd-runtime.mjs")), str(self.root), mode],
                              env={**os.environ, "HOME": str(home), "USERPROFILE": str(home), "TMPDIR": str(home), "PYTHONUTF8": "0"},
                              capture_output=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        record = metrics({"run": {"workflow": "autonomous-dev", "status": "completed", "result": result},
                          "steps": []})
        self.assertEqual(record["firstVerificationPassed"], mode == "initial")
        self.assertEqual(record["evidence"][1]["testFiles"], 1)
        self.assertEqual(record["evidence"][1]["registrationFiles"], 1)
        self.assertNotIn(str(home), json.dumps(record))
        return result

    def test_exit_status_and_failure_kind(self):
        baseline = self.run_stage("baseline")
        self.assertEqual((baseline["exitCode"], baseline["failure"]), (1, "preexisting"))
        checks = [
            ("print('permission denied SyntaxError ImportError')", None),
            ("print('Ran 0 tests in 0.1s')", "empty"),
            ("import missing_tdd_dependency", "build"),
            ("print('foo.cpp:4:2: error: invalid type')\nexit(1)", "build"),
        ]
        for code, expected in checks:
            (self.root / "check.py").write_text(code)
            self.assertEqual(self.run_stage("tdd-refactor")["failure"], expected)
        self.command = "missing_command_for_tdd_evidence"
        self.assertEqual(self.run_stage("tdd-green")["failure"], "environment")

    def test_git_config_and_skip_signals(self):
        self.git("config", "color.ui", "always")
        self.git("config", "diff.external", "git --version")
        self.run_stage("baseline")
        file = self.root / "example_test.cpp"
        for line, expected in [("skip_header();", False), ("GTEST_SKIP();", True),
                               ("TEST(Foo, DISABLED_example) {}", True), ("pytest.skip()", True)]:
            file.write_text(line)
            self.assertEqual(self.run_stage("red")["addedSkip"], expected, line)
        file.unlink()
        self.assertTrue(self.run_stage("red")["deletedTest"])

    def test_static_diagnostics_are_not_build_failures_or_summaries(self):
        lint = self.root / "lint.py"
        opts = dict(staticCommand=f'"{sys.executable}" lint.py', staticMode="new-only")
        lint.write_text("print('file.py:3: error: wrong type [arg-type]')\n"
                        "print('file.cpp:3:4: error: invalid type')\n"
                        "print('Checked 3 files in 2ms. No fixes applied.')\n"
                        "print('[*] 2 fixable with the --fix option.')\nexit(1)")
        self.assertEqual(self.run_stage("baseline", **opts)["staticStatus"], "baseline")
        lint.write_text(lint.read_text().replace(":3:", ":8:").replace("2ms", "4ms").replace("2 fixable", "1 fixable"))
        self.assertEqual(self.run_stage("final", runStatic=True, **opts)["newWarnings"], 0)
        lint.write_text(lint.read_text().replace("invalid type", "invalid expression"))
        self.assertEqual(self.run_stage("final", runStatic=True, **opts)["newWarnings"], 1)

    def test_red_with_unrelated_logs_and_bytecode_in_unborn_repo(self):
        self.root = self.root.parent / "unborn"
        self.root.mkdir()
        self.git("init", "-q")
        self.command = f'"{sys.executable}" -m unittest discover'
        (self.root / "test_old.py").write_text(
            "import unittest\nclass Tests(unittest.TestCase):\n"
            "    def test_logging(self): print('WARN permission denied for guest: SyntaxError')\n")
        self.assertIsNone(self.run_stage("baseline")["failure"])
        (self.root / "test_new.py").write_text(
            "import unittest\nclass Tests(unittest.TestCase):\n"
            "    def test_result(self): self.assertEqual(1, 2, 'expected two')\n")
        red = self.run_stage("tdd-red", expectedFailure="expected two")
        self.assertEqual(red["failure"], "expected")
        self.assertEqual(red["changedFiles"], ["test_new.py"])

    def test_skip_apis_not_arbitrary_methods(self):
        self.run_stage("baseline")
        file = self.root / "test_ui.js"
        file.write_text("expect(button.disabled).toBe(true)\nstream.skip(1)\nobjects.only('id')\n"
                        "# Parse the file. Skip the header row.\n// test.skip('example')\n")
        self.assertFalse(self.run_stage("tdd-red")["addedSkip"])
        for line in ["@unittest.expectedFailure", "t.SkipNow()", "it.only('case')", "@pytest.mark.xfail"]:
            file.write_text(line)
            self.assertTrue(self.run_stage("tdd-red")["addedSkip"], line)

    def test_registration_diff_is_isolated_from_other_cmake_edits(self):
        cmake = self.root / "CMakeLists.txt"
        cmake.write_text("project(example)\n")
        self.run_stage("baseline")
        for stage in ("tdd-red", "fix-red-1"):
            cmake.write_text(cmake.read_text() + "ament_add_gtest(my_test\n test/test.cpp)\n")
            self.assertEqual(self.run_stage(stage)["registrationFiles"], ["CMakeLists.txt"])
            cmake.write_text(cmake.read_text() + "add_test(NAME x COMMAND x)\nadd_library(prod x.cpp)\n")
            self.assertEqual(self.run_stage(stage)["registrationFiles"], [])

    def test_empty_suite_reports_with_success_exit(self):
        from scripts.tdd_evidence import test_failure
        for line in ["No tests were found!!!", "[==========] Running 0 tests from 0 test suites.",
                     "?   \tpkg\t[no test files]", "Summary: 0 tests, 0 errors, 0 failures, 0 skipped"]:
            self.assertEqual(test_failure(0, line, "", False), "empty", line)
        self.assertIsNone(test_failure(0, "?   \tpkg\t[no test files]\nok\tother\t0.1s", "", False))

    def test_pylint_bitmask_requires_real_diagnostics(self):
        lint = self.root / "lint.py"
        opts = dict(staticCommand=f'"{sys.executable}" lint.py', staticMode="new-only")
        lint.write_text("print('a.py:1:0: W0611: unused (unused-import)')\nraise SystemExit(4)")
        self.assertEqual(self.run_stage("baseline", **opts)["staticStatus"], "baseline")
        lint.write_text("print('a.py:2:1: W0611: unused (unused-import)')\n"
                        "print('Your code has been rated at 5.00/10')\nraise SystemExit(4)")
        self.assertEqual(self.run_stage("final", runStatic=True, **opts)["newWarnings"], 0)
        lint.write_text("print('unrecognized command')\nraise SystemExit(4)")
        self.assertEqual(self.run_stage("final", runStatic=True, **opts)["staticStatus"], "error")

    @unittest.skipUnless(os.getenv("TDD_JS_LINT_BIN"), "Requires local ESLint and Biome executables")
    def test_installed_linters_ignore_position_and_summary_changes(self):
        from unittest.mock import patch
        source = self.root / "sample.js"
        (self.root / "eslint.config.mjs").write_text(
            'export default [{rules:{"prefer-const":"error","no-var":"error"}}];')
        with patch.dict(os.environ, PATH=os.environ["TDD_JS_LINT_BIN"] + os.pathsep + os.environ["PATH"]):
            for command, before, after, extra in [
                ("eslint .", "let a=0;\nvar b=1;\nconsole.log(a,b);", "const a=0;\nvar b=1;\nconsole.log(a,b);", "\nvar c=3;"),
                ("biome lint .", "debugger;\n", "\n\ndebugger;\n", "debugger;\n"),
            ]:
                with self.subTest(command=command):
                    (self.root / "package.json").write_text(json.dumps({"scripts": {"lint": command}}))
                    source.write_text(before)
                    self.assertEqual(self.run_stage("baseline")["staticStatus"], "baseline")
                    source.write_text(after)
                    self.assertEqual(self.run_stage("final", runStatic=True)["newWarnings"], 0)
                    source.write_text(after + extra)
                    self.assertEqual(self.run_stage("final", runStatic=True)["newWarnings"], 1)

            # One lint issue remains unchanged while a file-level format issue appears.
            (self.root / "package.json").write_text(json.dumps({"scripts": {"lint": "biome check sample.js"}}))
            source.write_bytes(b"debugger;\n")
            self.assertEqual(self.run_stage("baseline")["staticStatus"], "baseline")
            source.write_bytes(b"debugger;    \n")
            self.assertEqual(self.run_stage("final", runStatic=True)["newWarnings"], 1)

    @unittest.skipUnless(os.name == "nt", "Requires Windows cmd.exe")
    def test_missing_command_in_both_windows_code_pages(self):
        self.run_stage("baseline")
        original = subprocess.check_output(["chcp.com"]).split()[-1].decode("ascii")
        try:
            for page in ("949", "65001"):
                with self.subTest(page=page):
                    subprocess.check_call(["chcp.com", page], stdout=subprocess.DEVNULL)
                    self.command = "chcp.com && missing_command_for_tdd_evidence"
                    result = self.run_stage("tdd-green")
                    output = (Path(result["directory"]) / "tdd-green.log").read_bytes()
                    self.assertIn(page.encode(), output)
                    self.assertIn(b"missing_command_for_tdd_evidence", output)
                    self.assertEqual(result["failure"], "environment")
        finally:
            subprocess.check_call(["chcp.com", original], stdout=subprocess.DEVNULL)

    def test_shell_and_build_diagnostics_are_not_free_text(self):
        from scripts.tdd_evidence import test_failure
        cases = {
            "FAIL pkg [build failed]": "build",
            "    Cannot find module 'module' from 'a.test.js'": "build",
            "    Cannot find module": "build",
            "[ERROR] COMPILATION ERROR :": "build",
            '  File "a.py", line 1\n    if\nSyntaxError: invalid syntax': "build",
            "E     SyntaxError: invalid syntax": "build",
            "/bin/sh: 1: missing: not found": "environment",
            "bash: missing: command not found": "environment",
            "PermissionError: [Errno 13] Permission denied": "environment",
            "'missing'은(는) 내부 또는 외부 명령, 실행할 수 있는 프로그램, 또는": "environment",
            "'missing' is not recognized as an internal or external command,": "environment",
            "WARN: permission denied": "expected",
            "AssertionError: user: not found": "expected",
            "SyntaxError: sample input": "expected",
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(test_failure(1, line + "\nAssertionError: expected two", "expected two", False),
                                 expected)
                self.assertIsNone(test_failure(0, line, "", False))

    def test_clean_linter_and_diagnostic_summary(self):
        clean = "------------------------------------------------------------------\nYour code has been rated at 10.00/10\n"
        self.assertFalse(diagnostics(clean))
        self.assertFalse(diagnostics("Found 1 error.\n1 unsafe fix available (with --unsafe-fixes)."))
        self.assertEqual(sum(diagnostics("a.js:1:2 lint/suspicious/noDebugger FIXABLE ━━━\n"
                                         "  × unexpected debugger\nb.js format ━━━\n"
                                         "  × Formatter would have printed the following content:\n").values()), 2)

    def test_reported_test_totals_across_binaries(self):
        from scripts.tdd_evidence import test_failure
        empty = "[==========] Running 0 tests from 0 test suites."
        some = "[==========] Running 1 test from 1 test suite."
        self.assertIsNone(test_failure(0, empty + "\n" + some, "", False))
        self.assertIsNone(test_failure(0, some + "\n" + empty, "", False))
        self.assertEqual(test_failure(0, "ok\tpkg\t0.01s [no tests to run]", "", False), "empty")
        self.assertIsNone(test_failure(0, "ok\tpkg\t0.01s [no tests to run]\nok\tpkg2\t0.1s", "", False))

    def test_unborn_empty_repository(self):
        self.root = self.root.parent / "empty"
        self.root.mkdir()
        self.git("init", "-q")
        self.command = f'"{sys.executable}" -c "print(1)"'
        self.assertIsNone(self.run_stage("baseline")["failure"])
        self.assertEqual(self.git("status", "--porcelain"), b"")

    def test_long_key_value_log_does_not_hide_assertion(self):
        self.run_stage("baseline")
        (self.root / "check.py").write_text(
            "print('key: value: ' * 40 + 'end')\nprint('AssertionError: expected two')\nexit(1)")
        self.assertEqual(self.run_stage("tdd-red", expectedFailure="expected two")["failure"], "expected")

    def test_skip_calls_and_unrelated_lookalikes(self):
        from scripts.tdd_evidence import adds_skip
        for call in ["t.skip('later')", "t.todo()", "ctx.skip()", "test.skipIf(broken)",
                     "it.concurrent.skip('case')", "test.each([[1], [2]]).skip('a')",
                     "cls.skipTest('later')", "raise unittest.SkipTest()"]:
            self.assertTrue(adds_skip(call), call)
        for line in ["stream.skip(1)", "expect(button.disabled).toBe(true)", "objects.only('id')",
                     "test.each([1]).run()", "ctx.skipped()", "# t.skip()", "it('case', () => data.skip(1))"]:
            self.assertFalse(adds_skip(line), line)
        self.run_stage("baseline")
        (self.root / "test_case.js").write_text("t.skip('later')")
        self.assertTrue(self.run_stage("fix-red-1")["addedSkip"])

    def test_cmake_dependency_scope_is_limited_to_registered_targets(self):
        from scripts.tdd_evidence import registers_tests
        ament = "+ament_add_gtest(test_a test.cpp)\n"
        exe = "+add_executable(test_b test_b.cpp)\n"
        link = "+target_link_libraries(test_a PRIVATE library)\n"
        discover = "+gtest_discover_tests(test_b)\n"
        for change in [ament + link, "+if(BUILD_TESTING)\n" + ament + link +
                       "+ament_target_dependencies(test_a rclcpp)\n+endif()\n",
                       exe + "+target_link_libraries(test_b GTest::gtest_main)\n" + discover,
                       exe + "+add_test(NAME test_b COMMAND test_b)\n"]:
            self.assertTrue(registers_tests(change), change)
        for change in [link, ament + "+target_link_libraries(prod x)", ament + exe,
                       "+if(BUILD_TESTING)\n" + ament, ament + "-add_library(prod x)",
                       discover + "+ament_target_dependencies(test_b prod)", exe + "+gtest_discover_tests(prod)"]:
            self.assertFalse(registers_tests(change), change)

    def test_real_assertion_with_syntax_and_permission_logs(self):
        self.run_stage("baseline")
        (self.root / "check.py").write_text(
            "print('WARN: permission denied', flush=True)\nprint('SyntaxError: bad input', flush=True)\n"
            "assert False, 'user: not found'")
        self.assertEqual(self.run_stage("tdd-red", expectedFailure="user: not found")["failure"], "expected")

    def test_node_syntax_frames_are_build_failures_but_logged_syntax_is_not(self):
        import shutil
        node = shutil.which("node")
        if not node:
            self.skipTest("Requires Node")
        self.run_stage("baseline")
        for name, flags in (("bad.cjs", ""), ("bad.mjs", ""), ("bad.cjs", "--test"),
                            ("bad.mjs", "--test --test-reporter=tap")):
            with self.subTest(file=name, flags=flags):
                (self.root / name).write_text("let = ;\n")
                self.command = f'"{node}" {flags} {name}'
                row = self.run_stage("tdd-red", expectedFailure="SyntaxError:")
                self.assertNotEqual(row["exitCode"], 0)
                self.assertEqual(row["failure"], "build")
        (self.root / "ok.cjs").write_text(
            "console.log('SyntaxError: sample input'); require('node:assert').fail('expected two')")
        self.command = f'"{node}" --test ok.cjs'
        self.assertEqual(self.run_stage("tdd-red", expectedFailure="expected two")["failure"], "expected")

    def test_custom_output_is_not_a_clean_static_check(self):
        lint = self.root / "lint.py"
        opts = dict(staticCommand=f'"{sys.executable}" lint.py', staticMode="new-only", runStatic=True)
        lint.write_text("print('All checks passed!')")
        self.assertEqual(self.run_stage("baseline", **opts)["staticStatus"], "baseline")
        for output in ["main.go", "/work/main.go", "a.cs(3,5): warning CS0219: unused",
                       "All checks passed!\nextra.go", "All checks passed!\nFound 1 error.",
                       "a.py:3:1: W1 existing\nunknown custom output"]:
            with self.subTest(output=output):
                lint.write_text(f"print({output!r})")
                row = self.run_stage("after", **opts)
                self.assertEqual(row["staticStatus"], "unparsed")
                self.assertIsNone(row["newWarnings"])
        for output in ["", "All checks passed!", "Checked 2 files in 3ms. No fixes applied.",
                       "Your code has been rated at 10.00/10", "Success: no issues found in 2 source files"]:
            lint.write_text(f"print({output!r})")
            self.assertEqual(self.run_stage("after", **opts)["staticStatus"], "clean")
        lint.write_text("print('main.go')")
        self.assertEqual(self.run_stage("baseline", **opts)["staticStatus"], "unparsed")
        lint.write_text("")
        self.assertEqual(self.run_stage("after", **opts)["staticStatus"], "no-baseline")

    def test_skip_exception_without_constructor_call(self):
        self.run_stage("baseline")
        path = self.root / "test_skip.py"
        path.write_text("import unittest\nclass Suite(unittest.TestCase):\n"
                        "    def test_case(self): raise unittest.SkipTest\n")
        self.command = f'"{sys.executable}" -m unittest test_skip'
        row = self.run_stage("tdd-green")
        self.assertEqual(row["exitCode"], 0)
        self.assertTrue(row["addedSkip"])

    def test_ruff_hidden_fixes_and_biome_info_keep_real_diagnostics(self):
        lint = self.root / "lint.py"
        opts = dict(staticCommand=f'"{sys.executable}" lint.py', staticMode="new-only", runStatic=True)
        for issue, summary, code in (
            ("a.py:2:5: F841 Local variable `x` is assigned to but never used",
             "Found 1 error.\nNo fixes available (1 hidden fix can be enabled with the `--unsafe-fixes` option).", 1),
            ("a.py:1:3: F841 unused variable",
             "Found 1 error.\nNo fixes available (1 hidden fix can be enabled with the --unsafe-fixes option).", 1),
            ("a.js:1:3 lint/style/useConst ━━━\n  ℹ Prefer const.", "Found 1 info.", 0),
        ):
            with self.subTest(summary=summary):
                def check(stage, output):
                    lint.write_text(f"import sys\nsys.stdout.buffer.write({output.encode()!r})\nraise SystemExit({code})",
                                    encoding="ascii")
                    return self.run_stage(stage, **opts)

                original = issue + "\n" + summary
                self.assertEqual(check("baseline", original)["staticStatus"], "baseline")
                same = check("same", original.replace(":1:3", ":8:3").replace(":2:5", ":8:5"))
                self.assertEqual((same["staticStatus"], same["newWarnings"]), ("clean", 0))
                plural = summary.replace("1 hidden fix ", "2 hidden fixes ").replace("1 error.", "2 errors.")
                plural = plural.replace("1 info.", "2 infos.")
                extra = check("extra", issue + "\n" + issue.replace("a.", "b.") + "\n" + plural)
                self.assertEqual((extra["staticStatus"], extra["newWarnings"]), ("new", 1))
                self.assertIn(check("unknown", original + "\nmain.go")["staticStatus"], {"unparsed", "error"})
                self.assertIn(check("summary", summary)["staticStatus"], {"unparsed", "error"})
                if "F841" in issue:
                    self.assertEqual(check("noise", original + " main.go")["staticStatus"], "error")

    def test_only_exact_rerun_lines_can_support_individual_regressions(self):
        self.run_stage("baseline")
        request = dict(expectedFailure="expected 2", failureLines=["expected 2", "AssertionError: expected 2",
                                                                 "AssertionError: missing", ""])
        row = self.run_stage("fix-red-1", **request)
        self.assertEqual(row["matchedFailures"], ["AssertionError: expected 2"])
        colored = "\x1b[31mAssertionError: expected 2\x1b[0m"
        (self.root / "check.py").write_text(f"print({colored!r})\nexit(1)")
        row = self.run_stage("fix-red-1", **request)
        self.assertEqual(row["matchedFailures"], ["AssertionError: expected 2"])
        (self.root / "check.py").write_text("print('AssertionError: expected 2')\n")
        passed = self.run_stage("fix-red-2", **request)
        self.assertFalse(passed.get("matchedFailures"))
        (self.root / "check.py").write_text(
            "print('AssertionError: expected 2')\nprint('ModuleNotFoundError: missing')\nexit(1)")
        broken = self.run_stage("fix-red-3", **request)
        self.assertEqual(broken["failure"], "build")
        self.assertFalse(broken.get("matchedFailures"))
