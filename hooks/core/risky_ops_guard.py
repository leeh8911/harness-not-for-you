#!/usr/bin/env python3
"""P0 Risky-Ops Guard: blocks or requires explicit user approval for destructive, history-rewriting, network-switching, or remote-service-mutating shell commands.

Recursive deletes are the one exception: they run without approval when every target is provably an ordinary path
strictly inside the Git repository of the initial working directory, or a child of an OS temp directory, written as a
top-level local command without sudo. Anything unprovable still asks."""

from __future__ import annotations

import argparse
import ntpath
import os
import posixpath
import re
import sys
import tempfile
from typing import NamedTuple

from common import ctx_scripts, emit_allow, emit_block, extract_command, extract_cwd, extract_tool_info, read_payload

GIT_GLOBAL_OPTS = r"(?:\s+(?:-[Cc]\s+\S+|--git-dir(?:=|\s+)\S+|--work-tree(?:=|\s+)\S+))*"

READONLY_SEARCH_PREFIX = re.compile(r"^\s*(?:grep|egrep|fgrep|rg|Select-String|findstr)\b", re.IGNORECASE)

RISKY_COMMAND_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("Destructive recursive delete (rm -rf)", re.compile(r"(?i)(?:^|[;&|]\s*|\b(?:bash|sh|zsh|dash)\b[^\n;]*\s-[a-z]*c\s+['\"])(?:sudo\s+)?rm\s+(?:-[a-z]*r[a-z]*f[a-z]*|-[a-z]*f[a-z]*r[a-z]*|-r\s+-f|-f\s+-r|--recursive\s+--force|--force\s+--recursive)\b")),
    ("Windows destructive delete (Remove-Item -Recurse -Force)", re.compile(r"(?i)\b(?:Remove-Item|ri|del|rd)\b[^\n;]*-(?:Recurse|r)\b[^\n;]*-(?:Force|fo)\b")),
    ("Workspace clean build wipe (build/install/log)", re.compile(r"(?i)(?:^|[;&|]\s*|\b(?:bash|sh|zsh|dash)\b[^\n;]*\s-[a-z]*c\s+['\"])(?:sudo\s+)?(?:rm\s+(?:-[a-z]*r[a-z]*|--recursive)|Remove-Item\b[^\n;]*-Recurse)\s+[^\n;]*\b(?:build|install|log)\b")),
    ("Git hard reset", re.compile(rf"(?i)\bgit{GIT_GLOBAL_OPTS}\s+reset\s+--hard\b")),
    ("Git force push", re.compile(rf"(?i)\bgit{GIT_GLOBAL_OPTS}\s+push\b[^\n;]*(?:--force\b|--force-with-lease\b|\s-f\b)")),
    ("Git remote branch delete", re.compile(rf"(?i)\bgit{GIT_GLOBAL_OPTS}\s+push\b[^\n;]*--delete\b")),
    ("Git direct push to main/master", re.compile(rf"(?i)\bgit{GIT_GLOBAL_OPTS}\s+push\b(?:\s+\S+)*\s+(?:main|master)(?:\s|$|[;&|])")),
    ("Git clean -fd", re.compile(rf"(?i)\bgit{GIT_GLOBAL_OPTS}\s+clean\s+-[a-z]*(?:f[a-z]*d|d[a-z]*f)[a-z]*\b")),
    ("Forge PR/MR/issue close or auto-merge", re.compile(r"(?i)\b(?:gh\s+(?:pr|issue)\s+close|glab\s+(?:mr|issue)\s+close|gh\s+pr\s+merge[^\n;]*--auto\b|glab\s+mr\s+merge[^\n;]*--auto-merge\b)")),
    ("Network interface/route mutation", re.compile(r"(?i)\b(?:nmcli\s+(?:con|connection|dev|device)\s+(?:up|down|mod|modify|add|delete)|netplan\s+apply|ip\s+(?:route|addr|link)\s+(?:add|del|change|replace|set))\b")),
    ("Systemd service mutation", re.compile(r"(?i)\b(?:sudo\s+)?systemctl\s+(?:start|stop|restart|reload|enable|disable|mask|daemon-reload)\b")),
    ("Database drop/truncate", re.compile(r"(?i)\b(?:DROP\s+(?:DATABASE|TABLE|SCHEMA)|TRUNCATE\s+TABLE)\b")),
]


def _split_shell_segments(line: str) -> list[str]:
    """Split a single shell line on unquoted command separators (&&, ||, ;, |, &)."""
    segments: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                i += 1
                buf.append(line[i])
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(line[i + 1])
            i += 2
            continue
        if line[i : i + 2] in ("&&", "||"):
            segments.append("".join(buf))
            buf.clear()
            i += 2
            continue
        if ch == ";":
            segments.append("".join(buf))
            buf.clear()
            i += 1
            continue
        if ch == "|":
            segments.append("".join(buf))
            buf.clear()
            i += 1
            continue
        if ch == "&":
            # Keep fd redirections like 2>&1, >&2, &>, <&0 inside the same segment.
            prev_ch = line[i - 1] if i > 0 else ""
            next_ch = line[i + 1] if i + 1 < n else ""
            if prev_ch in (">", "<") or next_ch == ">":
                buf.append(ch)
                i += 1
                continue
            segments.append("".join(buf))
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    if buf:
        segments.append("".join(buf))
    return segments


# --- Recursive delete exemption -------------------------------------------------------------------------------------

RECURSIVE_DELETE_LABEL = "Destructive recursive delete (rm -rf)"
DELETE_LABELS = {
    RECURSIVE_DELETE_LABEL,
    "Windows destructive delete (Remove-Item -Recurse -Force)",
    "Workspace clean build wipe (build/install/log)",
}
DELETE_COMMAND = re.compile(r"(?i)^(?:sudo\s+)?(rm|Remove-Item|ri|rmdir|rd|del|erase)(?=\s|$)(.*)$", re.DOTALL)
CD_COMMAND = re.compile(
    r"(?i)^(?:(?:[({!]|then\b|do\b|else\b|if\b|while\b|command\b|builtin\b"
    r"|[A-Za-z_]\w*\+?=(?:\"[^\"]*\"|'[^']*'|[^\s\"'])*(?=\s))\s*)*"
    r"(?:cd|chdir|pushd|sl|Set-Location|Push-Location)(?=\s|$)(.*)$",
    re.DOTALL,
)
DIRECTORY_VERB = re.compile(r"(?i)(?<![\w./-])(?:cd|chdir|pushd|popd|sl|Set-Location|Push-Location|Pop-Location)(?![\w/-])")
TEMP_REASSIGNED = re.compile(
    r"(?i)\$\{?env:(?:TEMP|TMP)\}?\s*[-+*/]?=(?!=)"  # $env:TEMP = ...
    r"|(?<![\w$.:%-])(?:TEMP|TMP)\+?="  # TEMP=, export TMP=, set TEMP=
    r"|(?<![$\w{])Env:"  # Set-Item Env:TEMP, Set-Location Env:
    r"|SetEnvironmentVariable\s*\(\s*['\"](?:TEMP|TMP)['\"]"
    r"|(?<![\w.-])(?:setx|unset|read|for|printf\s+-v)\s[^\n;&|]*(?<![\w$%:{\\/.-])(?:TEMP|TMP)(?![\w%\\/.])"
)
HARMLESS_SUFFIX = re.compile(
    r"(?i)(?<=\s)(?:(?:\d|&)?>>?\s*(?:/dev/null|\$null|NUL)|\d>&\d|-(?:ErrorAction|EA)\s+\w+|-Confirm:\$false)(?=\s|$)"
)
TEMP_VARIABLE = re.compile(r"(?i)^(?:%(TEMP|TMP)%|\$env:(TEMP|TMP))(?=[\\/])")
UNPROVABLE_CHARS = re.compile(r"[$`*?\[\]{}()<>#\r\n\x00]")


def _tokenize(text: str) -> list[tuple[str, bool]] | None:
    """Split arguments into (value, has_unquoted_backslash). None when quoting cannot be read reliably."""
    tokens: list[tuple[str, bool]] = []
    buf: list[str] = []
    quote: str | None = None
    started = escaped = False
    for i, ch in enumerate(text):
        nxt = text[i + 1 : i + 2]
        if quote:
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
        elif ch == "#" and i and text[i - 1].isspace():
            break  # inline comment
        elif ch in ("'", '"'):
            quote, started = ch, True
        elif ch.isspace() or ch == ",":  # PowerShell passes comma-separated path lists
            if started:
                tokens.append(("".join(buf), escaped))
            buf, started, escaped = [], False, False
        else:
            if ch == "\\":
                if not nxt or nxt.isspace() or nxt in "'\"\\":
                    return None
                escaped = True
            buf.append(ch)
            started = True
    if quote:
        return None
    if started:
        tokens.append(("".join(buf), escaped))
    return tokens


def _is_git_component(part: str) -> bool:
    name = part.rstrip(". ").lower()  # Windows ignores trailing dots/spaces; GIT~1 is the 8.3 alias
    return name == ".git" or re.fullmatch(r"git~\d+", name) is not None


def _native_path(path: str) -> str | None:
    """Map a shell path to one the host filesystem understands; None when the mapping is unknown."""
    if os.name != "nt":
        return None if re.match(r"^[A-Za-z]:", path) else path
    drive = re.match(r"^/([A-Za-z])(/.*|$)", path)  # Git Bash /c/...
    if drive:
        return f"{drive.group(1)}:{drive.group(2) or '/'}"
    if path.startswith(("/", "\\")):
        return None
    if re.match(r"^[A-Za-z]:(?![\\/])", path):
        return None
    return path


def _strictly_inside(child: str, root: str) -> bool:
    child, root = os.path.normcase(child), os.path.normcase(root)
    try:
        return child != root and os.path.commonpath([child, root]) == root
    except ValueError:
        return False


def _git_root(directory: str) -> str | None:
    """Repository containing `directory`. A repository rooted at home or a filesystem root does not count."""
    native = _native_path(directory) if directory else None
    if not native or not os.path.isabs(native) or not os.path.isdir(native):
        return None
    current = os.path.realpath(native)
    home = os.path.normcase(os.path.realpath(os.path.expanduser("~")))
    while True:
        parent = os.path.dirname(current)
        if os.path.exists(os.path.join(current, ".git")):
            return None if parent == current or os.path.normcase(current) == home else current
        if parent == current:
            return None
        current = parent


class Workspace(NamedTuple):
    """What a delete target is judged against. `root` never moves, even when the command changes directory."""

    root: str | None  # repository of the initial working directory
    cwd: str | None  # initial working directory (realpath)
    candidates: list[str] | None  # directories later commands may run in; None once that is unknown
    temp_reassigned: bool = False  # the command changes TEMP/TMP, so this process cannot expand them
    posix_rm: bool = False  # the delete is written as a POSIX `rm`, where Git Bash maps /tmp to %TEMP%


def _workspace(cwd: str | None, temp_reassigned: bool = False) -> Workspace:
    native = _native_path(cwd) if cwd else None
    if not native or not os.path.isabs(native) or not os.path.isdir(native):
        return Workspace(None, None, None, temp_reassigned)
    real = os.path.realpath(native)
    return Workspace(_git_root(cwd), real, [real], temp_reassigned)


def _expands_or_leaves_filesystem(path: str) -> bool:
    """`%VAR%` references and provider paths (HKCU:, Env:, Registry::) are not local relative paths."""
    return re.search(r"%[^%]*%", path) is not None or ":" in re.sub(r"^[A-Za-z]:(?=[\\/])", "", path)


def _covers(target: str, directory: str) -> bool:
    return os.path.normcase(target) == os.path.normcase(directory) or _strictly_inside(directory, target)


def _protected(ws: Workspace) -> list[str]:
    """Directories that must survive: deleting one of them, or an ancestor, is never exempt."""
    return [d for d in (ws.root, ws.cwd, *(ws.candidates or [])) if d]


def _temp_child(path: str, ws: Workspace) -> bool | None:
    """True/False for a path under an OS temp directory (safe or not); None when it is not a temp path."""
    marker = re.match(r"<(TEMP|TMP)>", path)
    if marker:
        root, rest = os.environ.get(marker.group(1), ""), path[marker.end() :]
        if ws.temp_reassigned or not os.path.isabs(root):
            return False
    else:
        match = re.match(r"^(/tmp|/var/tmp|(?i:(?:[A-Z]:|/[A-Z])/Users/[^/]+/AppData/Local/Temp))(?:/(.*))?$", path)
        if not match:
            return None
        root, rest = match.group(1), match.group(2) or ""
    parts = [p for p in rest.split("/") if p]
    if not parts or any(p in (".", "..") or _is_git_component(p) for p in parts):
        return False
    if marker:
        native_root = root
    elif os.name == "nt" and root == "/tmp":  # Git Bash mounts /tmp on %TEMP%; other shells do not
        native_root = os.environ.get("TEMP") if ws.posix_rm else None
    else:
        native_root = _native_path(root)
    if not native_root:
        return False  # containment cannot be verified on this OS
    resolved = os.path.realpath(os.path.join(native_root, *parts))
    if not _strictly_inside(resolved, os.path.realpath(native_root)):
        return False
    return not any(_covers(resolved, d) for d in _protected(ws))


def _safe_target(token: str, escaped: bool, ws: Workspace) -> bool:
    variable = TEMP_VARIABLE.match(token)
    checked = token
    if variable:
        checked = token[variable.end() :]
        token = f"<{(variable.group(1) or variable.group(2)).upper()}>{checked}"
    if not checked or UNPROVABLE_CHARS.search(checked) or _expands_or_leaves_filesystem(checked):
        return False
    if token.startswith(("~", "-", "\\\\", "//")):
        return False
    path = token.replace("\\", "/")
    parts = path.rstrip("/").split("/")
    if parts[-1] in ("", ".", "..") or any(_is_git_component(p) for p in parts):
        return False
    if escaped:  # a POSIX shell drops unquoted backslashes; that reading must not turn into something dangerous
        bare = token.replace("\\", "")
        if bare.startswith("/") and not path.startswith("/"):
            return False
        if any(p in (".", "..") or _is_git_component(p) for p in bare.split("/")):
            return False
    temp = _temp_child(path, ws)
    if temp is not None:
        return temp
    native = _native_path(path)
    if native is None or ws.root is None or not ws.candidates:
        return False
    for cwd in ws.candidates:
        if not _covers(ws.root, cwd):  # the command may have left the repository
            return False
        joined = os.path.join(cwd, native)
        for resolved in (os.path.normpath(joined), os.path.realpath(joined)):
            if not _strictly_inside(resolved, ws.root) or any(_covers(resolved, d) for d in _protected(ws)):
                return False
            if any(_is_git_component(p) for p in os.path.relpath(resolved, ws.root).split(os.sep)):
                return False
    return True


def _delete_flags(args: list[tuple[str, bool]]) -> tuple[bool, bool, bool, list[tuple[str, bool]]]:
    """(recursive, force, only_known_flags, targets) for rm / Remove-Item style arguments."""
    recursive = force = end_of_flags = False
    known = True
    targets: list[tuple[str, bool]] = []
    for value, escaped in args:
        name = value[1:].lower()
        if end_of_flags or not value.startswith("-"):
            targets.append((value, escaped))
        elif value == "--":
            end_of_flags = True
        elif name and "recurse".startswith(name):
            recursive = True
        elif len(name) > 1 and "force".startswith(name):
            force = True
        elif value in ("--recursive", "--force"):
            recursive, force = recursive or value == "--recursive", force or value == "--force"
        elif re.fullmatch(r"-[rRfvdiI]+", value):
            recursive, force = recursive or "r" in name, force or "f" in name
        elif name not in ("path", "literalpath", "verbose", "-verbose", "-one-file-system"):
            known = False
    return recursive, force, known, targets


def _is_recursive_force(segment: str) -> bool:
    """Flag spellings the regex rules miss, such as `rm -v -rf` or `Remove-Item -Force -Recurse`."""
    match = DELETE_COMMAND.match(segment)
    if not match:
        return False
    rest = HARMLESS_SUFFIX.sub(" ", match.group(2))
    tokens = _tokenize(rest)
    if tokens is None:
        tokens = [(word, False) for word in rest.split()]
    recursive, force, _, _ = _delete_flags(tokens)
    return recursive and force


def _is_safe_delete(segment: str, ws: Workspace | None) -> bool:
    match = DELETE_COMMAND.match(segment)
    if ws is None or not match or segment.lower().startswith("sudo") or segment.endswith(","):
        return False
    tokens = _tokenize(HARMLESS_SUFFIX.sub(" ", match.group(2)))
    if tokens is None:
        return False
    _, _, known, targets = _delete_flags(tokens)
    unix_flags = all(v.startswith("--") or re.fullmatch(r"-[rRfvdiI]+", v) for v, _ in tokens if v.startswith("-"))
    ws = ws._replace(posix_rm=match.group(1) == "rm" and unix_flags)
    return known and bool(targets) and all(_safe_target(value, escaped, ws) for value, escaped in targets)


def _follow_cd(segment: str, ws: Workspace) -> Workspace:
    """Every directory later commands may run in. A `cd` can fail, so earlier candidates are kept."""
    match = CD_COMMAND.match(segment)
    if ws.candidates is None:
        return ws
    unknown = ws._replace(candidates=None)
    if not match:  # popd, `cd..`, eval "cd x", sudo cd ...: a directory change that cannot be followed
        mentioned = DIRECTORY_VERB.search(segment) and not DELETE_COMMAND.match(segment) and not _is_data_command(segment)
        return unknown if mentioned else ws
    tokens = _tokenize(HARMLESS_SUFFIX.sub(" ", match.group(1)))
    values = [v for v, _ in tokens or [] if v.lower() not in ("--", "-path", "-literalpath", "/d")]
    if len(values) != 1:
        return unknown
    value = values[0].rstrip(")}")
    if value.startswith(("-", "~")) or UNPROVABLE_CHARS.search(value) or _expands_or_leaves_filesystem(value):
        return unknown
    target = _native_path(value.replace("\\", "/"))
    if target is None or len(ws.candidates) > 8:
        return unknown
    moved = [os.path.realpath(os.path.join(c, target)) for c in ws.candidates]
    if not os.path.isdir(moved[0]):
        return unknown
    return ws._replace(candidates=ws.candidates + [m for m in moved if m not in ws.candidates])


# --- Heredocs and multi-line literals --------------------------------------------------------------------------------
# Only top-level local commands may be exempt. Text inside a heredoc or a multi-line literal is either provably inert
# (ignored by the delete rules) or judged with no exemption, because it may run remotely or later.

DATA_COMMANDS = {"cat", "tee", "echo", "printf", "write-output", "write-host"}
FILE_WRITERS = {"tee", "set-content", "add-content", "out-file"}
DOCUMENT_SUFFIXES = (".md", ".txt", ".rst", ".log")
REMOTE_EXECUTION = re.compile(r"(?i)(?<![\w.-])(?:Invoke-Command|icm|Enter-PSSession)(?![\w.-])")
TEXT_MAY_EXECUTE = re.compile(
    r"(?i)\|\s*(?:\S*/)?(?:(?:ba|z|da|k)?sh|ssh|wsl|pwsh|powershell|iex|xargs|python3?|py|node|perl|ruby|docker|kubectl|sudo)(?![\w.-])"
    r"|(?<![\w.-])(?:eval|iex|Invoke-Expression|source)(?![\w.-])"
    r"|(?<![\w.-])exec\s+\d?>"
    r"|(?:[)}]|(?<![\w.-])(?:done|fi|esac))\s*\d?(?:>|\|(?!\|))"  # a whole group redirected or piped
)
HEREDOC_OPEN = re.compile(r"<<(-?)[ \t]*(\\?)(['\"]?)([A-Za-z_][\w.-]*)\3(?=[\s;&|<>()]|$)")
REDIRECT = re.compile(r"\d?&?>>?\|?\s*(&\d|\"[^\"]*\"|'[^']*'|[^\s;&|()<>\"']+)")


def _command_name(command: str) -> str:
    words = command.split()
    while words and re.match(r"^[A-Za-z_]\w*=", words[0]):
        words = words[1:]
    return words[0].rsplit("/", 1)[-1].lower() if words else ""


def _is_data_command(command: str) -> bool:
    name = _command_name(command)
    if name == "git":
        return re.search(r"git(?:\s+-[Cc]\s+\S+)*\s+(?:commit|tag|notes)(?=\s|$)", command) is not None
    if name in ("gh", "glab"):  # other subcommands (codespace ssh, aliases) can run the text
        return re.search(r"(?:gh|glab)\s+(?:pr|mr|issue|release)(?=\s|$)", command) is not None
    return name in DATA_COMMANDS


def _variable_only_used_as_data(name: str, script: str, span: tuple[int, int]) -> bool:
    rest = script[: span[0]] + script[span[1] :]
    reference = re.compile(rf"\$(?:\{{)?{re.escape(name)}(?!\w)(?!\s*=(?!=))")
    for line in rest.splitlines():
        for segment in _split_shell_segments(line):
            if reference.search(segment) and (">" in segment or not _is_data_command(segment.strip())):
                return False
    return True


def _is_inert(script: str, owners: list[str], trailer: str, follows: bool, span: tuple[int, int], *, here: bool = False) -> bool:
    """`owners` are the commands receiving the text, outermost first; `trailer` is the rest of the closing line."""
    for depth, owner in enumerate(owners):
        owner = owner.strip()
        assigned = re.fullmatch(r"(?:([A-Za-z_]\w*)=|\$(\w+)\s*=)", owner)
        if assigned:
            if not _variable_only_used_as_data(assigned.group(1) or assigned.group(2), script, span):
                return False
        elif not (_is_data_command(owner) or (here and not owner and depth == len(owners) - 1 == 0)):
            return False
        if "`" in owner:
            return False
    files = [t.strip("'\"") for t in REDIRECT.findall(" ".join(owners) + " " + trailer)]
    parts = re.split(r"(&&|\|\||;|\||&(?!\d))", REDIRECT.sub(" ", trailer))
    consumers = [parts[k + 1].strip(" )\"'\r") for k in range(1, len(parts) - 1, 2) if parts[k] == "|"]
    for command in [*owners, *consumers]:
        name = _command_name(command)
        if name in FILE_WRITERS:
            words = REDIRECT.sub(" ", command).split()
            files += [w.strip("'\"") for w in words[1:] if not w.startswith(("-", "<"))]
    if any(c and not (_is_data_command(c) or _command_name(c) in FILE_WRITERS) for c in consumers):
        return False
    files = [f for f in files if not f.startswith("&") and f.lower() not in ("/dev/null", "$null", "nul")]
    if not files:
        return True
    # A written file can be run later, so only a document that nothing follows is inert.
    chained = any(parts[k] != "|" and parts[k + 1].strip() for k in range(1, len(parts) - 1, 2))
    return not follows and not chained and all(f.lower().endswith(DOCUMENT_SUFFIXES) for f in files)


def _scan_regions(script: str) -> list[tuple[int, int, bool]] | None:
    """(start, end, inert) for heredoc bodies and multi-line literals; None when the quoting cannot be followed."""
    regions: list[tuple[int, int, bool]] = []
    pending: list[tuple[str, bool, bool, list[str], str]] = []  # delimiter, dash, quoted, owners, rest of line
    stack: list[list] = [["code", 0, 0, 0]]  # [kind, segment start or quote start, paren depth, opening position]
    i, n = 0, len(script)

    def owners_at(position: int) -> list[str]:
        found = []
        for depth, frame in enumerate(stack):
            if frame[0] == "code":
                end = stack[depth + 1][3] if depth + 1 < len(stack) else position
                found.append(script[frame[1] : end])
        return found

    def literal(start: int, end: int, double: bool) -> None:
        body = script[start + 1 : end]
        if "\n" not in body:
            return
        newline = script.find("\n", end)
        newline = n if newline < 0 else newline
        span = (start + 1, end + 1)
        substitutes = double and ("$(" in body or "`" in body or '\\"' in body)
        inert = not substitutes and _is_inert(
            script, owners_at(start), script[end + 1 : newline], bool(script[newline:].strip()), span
        )
        regions.append((*span, inert))

    while i < n:
        ch, frame = script[i], stack[-1]
        if frame[0] in ("sq", "ansi"):
            if ch == "\\" and frame[0] == "ansi":  # $'...' honours backslash escapes
                i += 2
                continue
            if ch == "'":
                stack.pop()
                literal(frame[1], i, False)
            i += 1
            continue
        if ch == "\\":
            i += 2
            continue
        if ch == "$" and script[i + 1 : i + 2] == "(":
            stack.append(["code", i + 2, 1, i])
            i += 2
            continue
        if frame[0] == "dq":
            if ch == '"':
                stack.pop()
                literal(frame[1], i, True)
            i += 1
            continue
        if ch == "@" and script[i + 1 : i + 2] in ("'", '"') and script[i + 2 : i + 4].lstrip("\r").startswith("\n"):
            quote = script[i + 1]
            end = script.find("\n" + quote + "@", i + 2)
            if end < 0:
                return None
            body = script[i + 2 : end]
            newline = script.find("\n", end + 3)
            newline = n if newline < 0 else newline
            span = (i + 2, end + 3)
            substitutes = quote == '"' and ("$(" in body or "`" in body)
            inert = not substitutes and _is_inert(
                script, owners_at(i), script[end + 3 : newline], bool(script[newline:].strip()), span, here=True
            )
            regions.append((*span, inert))
            i = end + 3
            continue
        if ch in ("'", '"'):
            kind = "dq" if ch == '"' else "ansi" if i and script[i - 1] == "$" else "sq"
            stack.append([kind, i, 0, i])
        elif ch == "#" and (i == 0 or script[i - 1] in " \t\n;&|("):
            end = script.find("\n", i)
            i = n if end < 0 else end
            continue
        elif script.startswith(("<(", ">("), i):
            return None  # process substitution: the text may be executed
        elif script.startswith("<<<", i):
            i += 3
            continue
        elif script.startswith("<<", i):
            opened = HEREDOC_OPEN.match(script, i)
            if not opened:
                return None
            end = script.find("\n", opened.end())
            dash, slash, quote, delimiter = opened.groups()
            rest = script[opened.end() : n if end < 0 else end]
            pending.append((delimiter, bool(dash), bool(slash or quote), owners_at(i), rest))
            i = opened.end()
            continue
        elif ch == "\n":
            i += 1
            for delimiter, dash, quoted, owners, rest in pending:
                start = i
                while True:
                    if i >= n:
                        return None  # unterminated
                    end = script.find("\n", i)
                    end = n if end < 0 else end
                    line = script[i:end].rstrip("\r")
                    stop, i = i, end + 1
                    if (line.lstrip("\t") if dash else line) == delimiter:
                        break
                body, span = script[start:stop], (start, min(i, n))
                substitutes = not quoted and ("$(" in body or "`" in body)
                inert = not substitutes and _is_inert(script, owners, rest, bool(script[span[1] :].strip()), span)
                regions.append((*span, inert))
            pending = []
            frame[1] = i
            continue
        elif ch in ";&|":
            frame[1] = i + 1
        elif ch == "(":
            frame[2] += 1
            frame[1] = i + 1
        elif ch == ")":
            frame[2] -= 1
            if frame[2] == 0 and len(stack) > 1:
                stack.pop()
        i += 1
    return None if len(stack) != 1 or pending else regions


def _delete_pieces(script: str) -> list[tuple[str, bool]]:
    """(text, may_be_exempt) pieces the delete rules read."""
    if REMOTE_EXECUTION.search(script):
        return [(line, False) for line in script.splitlines()]
    regions = _scan_regions(script) if "\n" in script else []
    if regions is None:
        return [(line, False) for line in script.splitlines()]
    visible, last = [], 0
    for start, end, inert in sorted(regions):
        if inert and start >= last:
            visible.append(script[last:start])
            last = end
    may_execute = TEXT_MAY_EXECUTE.search("".join(visible) + script[last:]) is not None
    breaks = {0, len(script)} | {m.end() for m in re.finditer("\n", script)}
    for start, end, _ in regions:
        breaks |= {start, end}
    edges = sorted(breaks)
    pieces: list[tuple[str, bool]] = []
    for start, end in zip(edges, edges[1:]):
        inside = [inert and not may_execute for s, e, inert in regions if s <= start < e]
        if any(inside):
            continue
        before = script[: script.rfind("\n", 0, start) + 1].rstrip()
        continued = before.endswith(("\\", "`"))  # may belong to the previous line's (remote) command
        pieces.append((script[start:end].rstrip("\r\n"), not inside and not continued))
    return pieces


def _check_segment(segment: str, ws: Workspace | None = None, *, deletes: bool = True, others: bool = True) -> str | None:
    stripped = segment.strip()
    if not stripped:
        return None
    if (
        READONLY_SEARCH_PREFIX.match(stripped)
        and "$(" not in stripped
        and "`" not in stripped
        and "<(" not in stripped
        and ">(" not in stripped
    ):
        return None
    for label, pattern in RISKY_COMMAND_RULES:
        is_delete = label in DELETE_LABELS
        if (deletes if is_delete else others) and pattern.search(stripped):
            if is_delete and _is_safe_delete(stripped, ws):
                continue
            return label
    if deletes and _is_recursive_force(stripped) and not _is_safe_delete(stripped, ws):
        return RECURSIVE_DELETE_LABEL
    return None


def check_command(cmd: str, cwd: str | None = None) -> str | None:
    """Label of the first risky operation in `cmd`. Without `cwd` no workspace delete is exempt."""
    if not cmd:
        return None
    # Only the delete rules skip inert text; every other rule still reads the whole command.
    for line in cmd.splitlines():
        for seg in _split_shell_segments(line):
            hit = _check_segment(seg, deletes=False)
            if hit:
                return hit
    ws = _workspace(cwd, TEMP_REASSIGNED.search(cmd) is not None)
    if re.search(r"CDPATH\+?=[^\s;&|]", cmd) and DIRECTORY_VERB.search(cmd):
        ws = ws._replace(candidates=None)  # a non-empty CDPATH can send `cd sub` anywhere
    for text, may_be_exempt in _delete_pieces(cmd):
        for seg in _split_shell_segments(text):
            hit = _check_segment(seg, ws if may_be_exempt else None, others=False)
            if hit:
                return hit
            ws = _follow_cd(seg.strip(), ws)
    return None


def _execution_cwd(payload: dict, tool_args: dict) -> str:
    """Directory the command will run in: a per-call working directory argument wins over the session cwd."""
    base = extract_cwd(payload)
    for key in ("workdir", "Cwd", "cwd", "working_directory", "directory", "dir_path"):
        value = tool_args.get(key)
        if isinstance(value, str) and value.strip():
            value = value.strip()
            absolute = posixpath.isabs(value) or ntpath.isabs(value)
            return value if absolute else os.path.join(base, value)
    return base


def main() -> int:
    parser = argparse.ArgumentParser(description="Require explicit approval for risky shell operations.")
    parser.add_argument("--agent", choices=["claude", "codex", "gemini", "antigravity"], default="claude")
    parser.add_argument("--event", default="PreToolUse")
    args = parser.parse_args()

    payload = read_payload()
    if "_raw" in payload:
        return emit_block(args.agent, args.event, "risky-ops-guard: malformed hook payload (fail-closed).")

    tool_name, tool_args, _ = extract_tool_info(payload)
    cmd = extract_command(tool_args)
    cwd = _execution_cwd(payload, tool_args)
    hit = check_command(cmd, cwd)
    for script in ctx_scripts(tool_name, tool_args):  # ctx_execute code / ctx_batch commands run in a shell too
        hit = hit or check_command(script, cwd)
    if hit:
        reason = (
            f"[risky-ops-guard] High-risk operation detected: {hit}. "
            "Explain the rationale and impact clearly and obtain explicit user approval before running."
        )
        return emit_block(args.agent, args.event, reason, ask_user=True)

    return emit_allow(args.agent, args.event)


if __name__ == "__main__":
    sys.exit(main())
