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
    r"^\s*(?:no tests (?:ran|(?:were )?found|collected)|Ran 0 tests|# tests 0|ℹ tests 0|"
    r"collected 0 items|\[=+\]\s+Running 0 tests?|Summary:\s+0 tests?)\b", re.I | re.M)
GO_EMPTY = re.compile(r"^\?\s+\S+\s+\[no test files\]\s*$", re.M)
ENVIRONMENT = re.compile(
    r"^(?:'[^']+' (?:is not recognized as (?:an )?internal|.*내부 또는 외부 명령)|"
    r"(?:[^:\n]+:\s*)+(?:command not found|not found|permission denied|cannot execute binary file)\s*$|"
    r"PermissionError: \[Errno 13\]|(?:/[^:]+/)?(?:ba)?sh: .*: (?:not found|Permission denied)$)", re.I | re.M)
BUILD = re.compile(
    r"^(?:E\s+)?(?:ModuleNotFoundError|ImportError|SyntaxError|IndentationError):|"
    r"^(?:Error(?: \[ERR_MODULE_NOT_FOUND\])?: Cannot find (?:module|package) |"
    r".+:\d+(?::\d+)?: (?:fatal )?error:|error\[E\d+\]:|error: could not compile|"
    r".*\berror (?:TS|CS|C)\d+:|(?:fatal )?error: cannot find symbol|"
    r"Failed to compile\b|BUILD FAILED\b|compilation (?:failed|error)\b|.*errors? during collection\b)", re.I | re.M)
SKIP = re.compile(
    r"(?:@(?:unittest\.)?(?:expectedFailure|skip(?:If|Unless)?|Disabled|Ignore)\b|"
    r"\bpytest\.mark\.(?:skip(?:if)?|xfail)\b|\b(?:it|test|describe|suite)(?:\.each)?\.(?:skip|only|todo)\b|"
    r"\b(?:t|b|tb)\.Skip(?:Now|f)?\s*\(|\b(?:self\.skipTest|pytest\.(?:skip|xfail)|this\.skip)\s*\(|"
    r"(?<![\w.])(?:skip|xfail|xdescribe|xit|xtest|GTEST_SKIP)\s*\(|\bDISABLED_\w+)")
ASSERTION = re.compile(r"\b(assert\w*|expect|require|CHECK\w*|ASSERT\w*|EXPECT\w*)\b")


def registers_tests(patch):
    # A shared CMake file is exempt only for an additive test registration diff.
    changes = [line for line in patch.splitlines() if line.startswith(("+", "-"))
               and not line.startswith(("+++", "---")) and line[1:].strip()]
    if not changes or any(line.startswith("-") for line in changes):
        return False
    additions = "\n".join(line[1:].split("#", 1)[0] for line in changes)
    return bool(re.fullmatch(
        r"(?:\s*(?:ament_add_gtest|ament_add_gmock|catkin_add_gtest|add_test|gtest_discover_tests|"
        r"gtest_add_tests)\s*\([^()]*\))+\s*", additions, re.I))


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


SUMMARY = re.compile(
    r"^(?:Found \d+ (?:errors?|warnings?)\b|All checks passed|✖|\d+ problems?|\[\*\]\s+\d+ fixable\b|"
    r"Checked \d+ files? in\b|Success: no issues found\b|No fixes applied\.)")


PYLINT = re.compile(r"^(.+?):\d+:\d+: ([EWRC]\d{4}: .*)$", re.M)


def diagnostics(output):
    # Keep file, rule, message and multiplicity. Moving a line isn't a new warning.
    pylint = PYLINT.findall(output)
    if pylint:
        return collections.Counter(f"{path}: {issue}" for path, issue in pylint)
    source = ""
    lines = []
    biome = []
    header = None
    for line in output.splitlines():
        line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
        # Biome emits a location and rule, then a message followed by a code frame.
        match = re.match(r"^(.+?):\d+:\d+\s+((?:lint|assist|parse|format)(?:/\S+)*)\b", line)
        if match:
            header = " ".join(match.groups())
            biome.append(header)
            continue
        if header and re.match(r"^[×!ℹi]\s+", line):
            biome[-1] += " " + line
            header = None
            continue
        if not line or SUMMARY.match(line) or re.match(r"^\d+ errors? and \d+ warnings? potentially fixable", line):
            continue
        if re.match(r"^(\w:)?[/\\].*\.\w+$", line):
            source = line
            continue
        if re.match(r"^\d+:\d+\s", line):
            line = source + " " + " ".join(line.split()[1:])
        lines.append(re.sub(r":\d+(:\d+)?:", ":", line))
    return collections.Counter(biome or lines)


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
    if code:
        if code in (126, 127, 9009) or ENVIRONMENT.search(output):
            return "environment"
        if BUILD.search(output):
            return "build"
    if EMPTY.search(output) or (GO_EMPTY.search(output) and not re.search(r"^(?:ok|FAIL)\s+", output, re.M)):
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
    if (code not in (0, 1) and not pylint) or (code and (ENVIRONMENT.search(output) or not warnings)):
        return dict(result, staticStatus="error")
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
        git("add", "-u", "--", ".")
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
    added_skip = any(SKIP.search(re.split(r"//|#|/\*", s)[0]) for s in additions)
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
    return dict(directory=str(directory), tree=tree, stage=stage, changedFiles=paths, testFiles=tests,
                removedAssertion=removed, addedSkip=added_skip, deletedTest=bool(deleted),
                deletedTestFiles=deleted, registrationFiles=registrations,
                exitCode=code, failure=failure, elapsedMs=round((time.monotonic() - start) * 1000), **static)


if __name__ == "__main__":
    print(json.dumps(collect(json.loads(sys.stdin.buffer.read()))))
