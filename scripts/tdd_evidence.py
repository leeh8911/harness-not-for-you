"""Collect phase evidence from a Git worktree. Read one JSON request on stdin."""
import collections
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


TEST = re.compile(r"(^|/)(__tests__|tests?|specs?)/|(^|/)(test[_.-]|conftest\.)|[._-](test|spec)s?\.|Tests?\.")
EMPTY = re.compile(
    r"^(?:no tests (?:ran|(?:were )?found|collected)|Ran 0 tests|# tests 0|ℹ tests 0|"
    r"collected 0 items|Summary:\s+0 tests?)\b", re.I)
GTEST = re.compile(r"^\[=+\]\s+Running (\d+) tests?\b")
GO_RESULT = re.compile(r"^(?:\?|ok|FAIL)\s+\S+\s+")
WINDOWS_COMMAND = re.compile(
    r"^'[^']+'(?:\s+is not recognized as an internal or external command|은\(는\) 내부 또는 외부 명령)", re.I)
SHELL = re.compile(r"^(?:/\S*/)?(?:sh|bash|dash|zsh|ksh):", re.I)
BUILD = re.compile(
    r"^(?:FAIL\s+\S+\s+\[build failed\]|(?:\[ERROR\]\s+)?compilation (?:failed|error)\b|"
    r"(?:Error(?: \[ERR_MODULE_NOT_FOUND\])?: )?Cannot find (?:module|package)\b|"
    r".+:\d+(?::\d+)?: (?:fatal )?error:|error\[E\d+\]:|error: could not compile|"
    r".*\berror (?:TS|CS|C)\d+:|(?:fatal )?error: cannot find symbol|"
    r"Failed to compile\b|BUILD FAILED\b|.*errors? during collection\b)", re.I)
SOURCE_LOCATION = re.compile(r'^(?:File ".+", line \d+|.+\.[cm]?[jt]sx?:\d+|Traceback \(most recent call last\):)')
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def environment_error(line):
    if WINDOWS_COMMAND.match(line) or line.startswith("PermissionError: [Errno 13]"):
        return True
    # A shell error has a known emitter and a terminal diagnostic. Do not try
    # every possible split of a colon-delimited log record.
    return bool(SHELL.match(line)) and line.rpartition(":")[2].strip().lower() in {
        "not found", "command not found", "permission denied", "cannot execute binary file",
    }


def execution_failure(output):
    location = False
    caret = False
    for raw in output.splitlines():
        # Node separates the caret and SyntaxError with a blank line. Its TAP
        # reporter also prefixes each diagnostic line with a comment marker.
        line = raw.strip().removeprefix("# ").strip()
        if not line and caret:
            continue
        caret = location and line.startswith("^")
        if environment_error(line):
            return "environment"
        if BUILD.match(line):
            return "build"
        if SOURCE_LOCATION.match(line):
            location = True
        if re.match(r"^(?:E\s+)?(?:ModuleNotFoundError|ImportError):", line):
            return "build"
        # A printed syntax error can be a parser fixture. Real interpreter
        # diagnostics include a file location or the test runner's error prefix.
        if re.match(r"^E\s+(?:SyntaxError|IndentationError):", line) or (
                location and line.startswith(("SyntaxError:", "IndentationError:"))):
            return "build"
        if not line or line.startswith("AssertionError"):
            location = False
    return None


def empty_suite(output):
    empty = False
    for raw in output.splitlines():
        line = raw.strip()
        gtest = GTEST.match(line)
        if gtest:
            if gtest[1] != "0":
                return False
            empty = True
        elif GO_RESULT.match(line):
            if not line.endswith(("[no test files]", "[no tests to run]")):
                return False
            empty = True
        elif EMPTY.match(line):
            empty = True
    return empty


SKIP = re.compile(
    r"\braise\s+(?:unittest\.)?SkipTest\b|"
    r"@(?:unittest\.)?(?:expectedFailure|skip(?:If|Unless)?|Disabled|Ignore)\b|"
    r"\bpytest\.mark\.(?:skip(?:if)?|xfail)\b|\b(?:t|b|tb)\.Skip(?:Now|f)?\s*\(|"
    r"\b(?:(?:self|cls)\.skipTest|(?:unittest\.)?SkipTest|pytest\.(?:skip|xfail)|this\.skip)\s*\(|"
    r"(?<![\w.])(?:skip|xfail|xdescribe|xit|xtest|GTEST_SKIP)\s*\(|\bDISABLED_\w+")
TEST_API = re.compile(r"(?<![\w.])(?:it|test|describe|suite|t|ctx)\b")
METHOD = re.compile(r"\s*\.\s*(\w+)")


def adds_skip(line):
    code = re.split(r"//|#|/\*", line, 1)[0]
    if SKIP.search(code):
        return True
    # Follow a test API's method chain, including arguments to parameterized
    # tests. A method with the same name on an unrelated object is not a skip.
    for receiver in TEST_API.finditer(code):
        pos = receiver.end()
        while method := METHOD.match(code, pos):
            if method[1] in {"skip", "skipIf", "skipUnless", "only", "todo"}:
                return True
            pos = method.end()
            if method[1] == "each" and code.startswith("(", pos):
                depth = 1
                pos += 1
                while depth and pos < len(code):
                    depth += (code[pos] == "(") - (code[pos] == ")")
                    pos += 1
    return False


ASSERTION = re.compile(r"\b(assert\w*|expect|require|CHECK\w*|ASSERT\w*|EXPECT\w*)\b")


CMAKE_COMMAND = re.compile(r"(\w+)\s*\(([^()]*)\)", re.S)


def registers_tests(patch):
    """Allow additive registrations and dependencies local to new test targets."""
    additions = []
    for line in patch.splitlines():
        if line.startswith(("+++", "---")):
            continue
        if line.startswith("-") and line[1:].strip():
            return False
        if line.startswith("+"):
            additions.append(line[1:].split("#", 1)[0])
    text = "\n".join(additions).strip()
    targets, executables, registered, dependencies = set(), set(), set(), set()
    guards = []
    pos = 0
    while pos < len(text):
        match = CMAKE_COMMAND.match(text, pos)
        if not match:
            return False
        name, args = match[1].lower(), match[2].split()
        pos = match.end()
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if name == "endif":
            if not guards or (args and args != guards[-1]):
                return False
            guards.pop()
            continue
        if not args:
            return False
        target = args[0]
        if name == "if":
            if len(args) == 2 and target == "TARGET":
                dependencies.add(args[1])
            elif args != ["BUILD_TESTING"]:
                return False
            guards.append(args)
        elif name in {"ament_add_gtest", "ament_add_gmock", "catkin_add_gtest"}:
            targets.add(target)
        elif name == "add_executable":
            executables.add(target)
        elif name in {"target_link_libraries", "ament_target_dependencies"}:
            dependencies.add(target)
        elif name in {"gtest_discover_tests", "gtest_add_tests"}:
            registered.add(args[1] if target == "TARGET" and len(args) > 1 else target)
        elif name == "add_test":
            # Both add_test(name executable ...) and add_test(NAME name COMMAND executable ...).
            index = 3 if target == "NAME" and args[2:3] == ["COMMAND"] else 1
            if len(args) <= index:
                return False
            registered.add(args[index].removeprefix("$<TARGET_FILE:").removesuffix(">"))
        else:
            return False
    return (not guards and bool(targets or registered) and executables <= registered
            and dependencies <= (targets | executables))


def detect(root):
    package = root / "package.json"
    if package.exists():
        scripts = json.loads(package.read_text(encoding="utf-8")).get("scripts", {})
        if "lint" in scripts and re.match(r"^(eslint|biome (lint|check))\b", scripts["lint"]):
            if not re.search(r"--(fix|write|apply)\b|[;&|\x60<>]", scripts["lint"]):
                return "npm run --silent lint"
    project = root / "pyproject.toml"
    if (any((root / f).exists() for f in ("ruff.toml", ".ruff.toml")) or
            project.exists() and "[tool.ruff" in project.read_text(encoding="utf-8")):
        return "ruff check --output-format concise ."
    return ""


LOCATION = re.compile(r"^(.+?):\d+(?::\d+)?:\s+(.+)$")
PYLINT = re.compile(r"^.+:\d+:\d+: [EWRC]\d{4}:", re.M)
BIOME = re.compile(r"^(.+?)\s+((?:lint|assist|parse|format)(?:/\S+)?)(?:\s+FIXABLE)?(?:\s+━+)?$")
STYLISH = re.compile(r"^\d+:\d+\s+((?:warning|error)\s+.+)$", re.I)


CLEAN_SUMMARY = re.compile(
    r"All checks passed!|Success: no issues found in \d+ source files?|"
    r"Checked \d+ files? in [\d.]+(?:µs|μs|us|ms|s)\. No fixes applied\.|"
    r"Your code has been rated at [\d.]+/10.*")
DIAGNOSTIC_DETAIL = re.compile(
    r"No fixes available \(\d+ hidden fix(?:es)? can be enabled with the (?:`--unsafe-fixes`|--unsafe-fixes) option\)\.$|"
    r"Found \d+ infos?\.$|Found \d+ (?:errors?|warnings?)\b|(?:\[\*\] )?\d+ (?:fixable|unsafe fix)|"
    r"\*+ Module |✖ \d+ problems?|(?:\d+ errors? and )?\d+ warnings? potentially fixable|"
    r"(?:check|lint|format) ━+")


def diagnostics(output):
    # Project only diagnostics. Summaries, ratings, fixes and source frames
    # have no diagnostic location or rule and must not affect the multiset.
    source = ""
    messages = []
    header = None
    biome = False
    source_pending = False
    summary = False
    detail = False
    for raw in ANSI.sub("", output).splitlines():
        line = raw.strip()
        if not line:
            continue
        if header and re.match(r"^[×!ℹi]\s+", line):
            messages[-1] += " " + line
            header = None
            continue
        header = BIOME.fullmatch(line)
        if header:
            biome = True
            file = re.sub(r":\d+:\d+$", "", header[1])
            messages.append(f"{file} {header[2]}")
        elif match := LOCATION.match(line):
            messages.append(f"{match[1]}: {match[2]}")
        elif match := STYLISH.match(line):
            source_pending = False
            messages.append(source + " " + " ".join(match[1].split()))
        elif re.match(r"^(\w:)?[/\\].*\.\w+$", line):
            if source_pending:
                return None
            source, source_pending = line, True
        elif re.match(r"^(?:warning|error|fatal error)(?:\[[^\]]+\])?: ", line, re.I):
            messages.append(line)
        elif CLEAN_SUMMARY.fullmatch(line):
            summary = True
        elif DIAGNOSTIC_DETAIL.match(line):
            detail = True
        elif re.fullmatch("-+", line) or (biome and raw[0].isspace()):
            continue
        else:
            return None
    if source_pending or (not messages and (detail or (output.strip() and not summary))):
        return None
    return collections.Counter(messages)


def execute(command, root, log):
    print(f"Running {command}", file=sys.stderr, flush=True)
    with log.open("wb") as f:
        code = subprocess.run(command, cwd=root, shell=True, stdin=subprocess.DEVNULL,
                              stdout=f, stderr=subprocess.STDOUT).returncode
    data = log.read_bytes()
    try:
        return code, data.decode("utf-8")
    except UnicodeDecodeError:
        return code, data.decode("oem" if os.name == "nt" else "utf-8", errors="replace")


def test_failure(code, output, expected, baseline):
    output = ANSI.sub("", output)
    expected = ANSI.sub("", expected)
    if code:
        if code in (126, 127, 9009):
            return "environment"
        failure = execution_failure(output)
        if failure:
            return failure
    if empty_suite(output):
        return "empty"
    if not code:
        return None
    if baseline:
        return "preexisting"
    return "expected" if expected and expected in output and code > 0 else "unexpected"


def lint(root, directory, request, baseline):
    mode = request.get("staticMode", "report")
    result = {"staticMode": mode, "staticStatus": "not-run", "staticExit": None, "newWarnings": None}
    if mode == "off":
        return dict(result, staticStatus="off")
    if request.get("heavyCheck"):
        return dict(result, staticStatus="ci")
    if baseline:
        command = request.get("staticCommand") or detect(root)
        (directory / "command").write_text(command, encoding="utf-8")
    else:
        command = (directory / "command").read_text(encoding="utf-8")
    if not command:
        return result
    code, output = execute(command, root, directory / (request["stage"] + ".static.log"))
    result["staticExit"] = code
    warnings = diagnostics(output)
    # Pylint uses bit flags for error, warning, refactor and convention diagnostics.
    pylint = code > 0 and not (code & ~30) and PYLINT.search(output)
    failed = code and (not warnings or any(environment_error(s.strip()) for s in output.splitlines()))
    if failed or (code not in (0, 1) and not pylint):
        return dict(result, staticStatus="error")
    if warnings is None:
        return dict(result, staticStatus="unparsed")
    base = directory / "warnings.json"
    if baseline:
        base.write_text(json.dumps(warnings), encoding="utf-8")
        return dict(result, staticStatus="baseline")
    if not base.exists():
        return dict(result, staticStatus="no-baseline")
    new = warnings - collections.Counter(json.loads(base.read_text(encoding="utf-8")))
    (directory / (request["stage"] + ".new.log")).write_text("\n".join(new.elements()), encoding="utf-8")
    return dict(result, newWarnings=sum(new.values()), staticStatus="new" if new else "clean")


def collect(request):
    start = time.monotonic()
    stage = request["stage"]
    if not re.fullmatch(r"[a-z0-9-]+", stage):
        raise ValueError("Invalid stage")
    root = Path(request["worktreePath"])
    if not root.is_absolute():
        raise ValueError("Expected absolute worktree path")
    root = root.resolve(strict=True)
    baseline = stage == "baseline"
    directory = Path(tempfile.mkdtemp(prefix="tdd-")) if baseline else Path(request["directory"])
    env = os.environ.copy()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, env=env).decode("utf-8", "replace")

    if Path(git("rev-parse", "--show-toplevel").strip()).resolve() != root:
        raise ValueError("Expected Git root")
    identity = directory / "root"
    if baseline:
        identity.write_text(str(root), encoding="utf-8")
        (directory / "objects").mkdir()
    elif identity.read_text(encoding="utf-8") != str(root):
        raise ValueError("Worktree changed")

    # Neither the user's index nor the repository object store receives snapshots.
    objects = git("rev-parse", "--path-format=absolute", "--git-path", "objects").strip()
    env.update(GIT_INDEX_FILE=str(directory / "index"), GIT_OBJECT_DIRECTORY=str(directory / "objects"),
               GIT_ALTERNATE_OBJECT_DIRECTORIES=objects)

    def snapshot():
        unborn = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "HEAD"],
                                cwd=root, env=env, stdout=subprocess.DEVNULL).returncode == 1
        git("read-tree", "--empty" if unborn else "HEAD")
        # Exclude generated bytecode, while still observing changes to tracked files.
        git("add", "-A", "--", ".", ":(exclude,glob)**/__pycache__/*.pyc")
        git("add", "-u")
        return git("write-tree").strip()

    tree = snapshot()
    previous = tree if baseline else request["tree"]
    diff = ("diff", "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv")
    paths = git(*diff, "--name-only", "-z", previous, tree).split("\0")[:-1]
    known = set(request.get("testFiles", []))
    registrations = [p for p in paths if Path(p).name == "CMakeLists.txt" and
                     registers_tests(git(*diff, "-U0", previous, tree, "--", p))]
    tests = [p for p in paths if p not in registrations and (TEST.search(p) or p in known)]
    patch = directory / (stage + ".diff")
    patch.write_text(git(*diff, previous, tree), encoding="utf-8")
    test_diff = git(*diff, "-U0", previous, tree, "--", *tests) if tests else ""
    lines = test_diff.splitlines()
    additions = (s[1:].strip() for s in lines if s.startswith("+") and not s.startswith("+++"))
    added_skip = any(adds_skip(s) for s in additions)
    removed = any(s.startswith("-") and ASSERTION.search(s) for s in lines)
    deleted = [p for p in tests if not os.path.lexists(root / p)]
    command = request["testCommand"]
    if not command.strip():
        raise ValueError("Missing test command")
    code, output = execute(command, root, directory / (stage + ".log"))
    failure = test_failure(code, output, request.get("expectedFailure", "").strip(), baseline)
    static = lint(root, directory, request, baseline) if baseline or request.get("runStatic") else {}
    if snapshot() != tree:
        failure = "mutated"
    # Only exact lines from our own expected RED can substantiate individual repairs.
    matches = {}
    if stage.startswith("fix-red-") and failure == "expected" and request.get("failureLines"):
        lines = {line.strip() for line in ANSI.sub("", output).splitlines() if line.strip()}
        requested = (ANSI.sub("", line).strip() for line in request["failureLines"])
        matches["matchedFailures"] = [line for line in requested if line in lines]
    return dict(directory=str(directory), tree=tree, stage=stage, changedFiles=paths, testFiles=tests,
                removedAssertion=removed, addedSkip=added_skip, deletedTest=bool(deleted),
                deletedTestFiles=deleted, registrationFiles=registrations,
                exitCode=code, failure=failure, elapsedMs=round((time.monotonic() - start) * 1000), **matches, **static)


if __name__ == "__main__":
    print(json.dumps(collect(json.loads(sys.stdin.buffer.read()))))
