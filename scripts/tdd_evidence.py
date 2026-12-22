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
INFRA = re.compile(
    r"ModuleNotFoundError|ImportError|SyntaxError|TypeError: Cannot find module|Cannot find module |"
    r"command not found|is not recognized as|no tests (ran|found|collected)|Ran 0 tests|"
    r"compilation (failed|error)|error (TS\d+|CS\d+|C\d+):|fatal error:|error: cannot find symbol|"
    r"^.+:\d+(?::\d+)?: error:|^error\[E\d+\]:|^error: could not compile|^# tests 0\b|"
    r"error during collection|failed to compile|build failed|permission denied", re.I | re.M)
SKIP = re.compile(r"(?i)(?:[.@]\s*(?:skip\w*|xfail|Disabled|Ignore|todo|only)\b|\b(?:skip\w*|xfail|xdescribe|xit)\s*\()")
ASSERTION = re.compile(r"\b(assert\w*|expect|require|CHECK\w*|ASSERT\w*|EXPECT\w*)\b")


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


def diagnostics(output):
    # Keep file, rule, message and multiplicity. Moving a line isn't a new warning.
    source = ""
    lines = []
    for line in output.splitlines():
        line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
        if not line or re.match(r"^(Found \d+ errors?|All checks passed|✖|[0-9]+ problems?)", line):
            continue
        if re.match(r"^(\w:)?[/\\].*\.\w+$", line):
            source = line
            continue
        if re.match(r"^\d+:\d+\s", line):
            line = source + " " + re.sub(r"^\d+:\d+\s+", "", line)
        lines.append(re.sub(r":\d+(:\d+)?:", ":", line))
    return collections.Counter(lines)


def execute(command, root, log):
    print(f"Running {command}", file=sys.stderr, flush=True)
    with log.open("wb") as f:
        code = subprocess.run(command, cwd=root, shell=True, stdin=subprocess.DEVNULL,
                              stdout=f, stderr=subprocess.STDOUT).returncode
    return code, log.read_text(encoding="utf-8", errors="replace")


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
    if code not in (0, 1) or INFRA.search(output) or (code and not output.strip()):
        return dict(result, staticStatus="error")
    warnings = diagnostics(output)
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
        git("read-tree", "HEAD")
        git("add", "-A", "--", ".")
        return git("write-tree").strip()

    tree = snapshot()
    previous = tree if baseline else request["tree"]
    paths = git("diff", "--no-renames", "--name-only", "-z", previous, tree).split("\0")[:-1]
    known = set(request.get("testFiles", []))
    tests = [p for p in paths if TEST.search(p) or p in known]
    patch = directory / (stage + ".diff")
    patch.write_text(git("diff", "--no-renames", previous, tree), encoding="utf-8")
    test_diff = git("diff", "--no-renames", "-U0", previous, tree, "--", *tests) if tests else ""
    lines = test_diff.splitlines()
    added_skip = any(s.startswith("+") and not s.startswith("+++") and SKIP.search(s) for s in lines)
    removed = any(s.startswith("-") and ASSERTION.search(s) for s in lines)
    deleted = "deleted file mode " in test_diff
    code, failure = None, None
    if not baseline:
        command = request["testCommand"]
        if not command.strip():
            raise ValueError("Missing test command")
        code, output = execute(command, root, directory / (stage + ".log"))
        expected = request.get("expectedFailure", "").strip()
        if INFRA.search(output) or code in (126, 127, 9009):
            failure = "environment"
        elif code:
            failure = "expected" if expected and expected in output and code > 0 else "unexpected"
    static = lint(root, directory, request, baseline) if baseline or request.get("runStatic") else {}
    if snapshot() != tree:
        failure = "mutated"
    return dict(directory=str(directory), tree=tree, stage=stage, changedFiles=paths, testFiles=tests,
                removedAssertion=removed, addedSkip=added_skip, deletedTest=deleted,
                exitCode=code, failure=failure, elapsedMs=round((time.monotonic() - start) * 1000), **static)


if __name__ == "__main__":
    print(json.dumps(collect(json.load(sys.stdin))))
