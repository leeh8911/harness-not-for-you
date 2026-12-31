#!/usr/bin/env python3
"""P0 Risky-Ops Guard: blocks or requires explicit user approval for destructive, history-rewriting, network-switching, or remote-service-mutating shell commands.

Recursive-force deletes run without approval unless they match a small denylist: privilege escalation, a root, home,
system or temp-root directory, a whole-directory or bare-wildcard wipe, `.git`, a provider drive, or a bare variable."""

from __future__ import annotations

import argparse
import posixpath
import re
import sys

from common import ctx_scripts, emit_allow, emit_block, extract_command, extract_tool_info, read_payload

GIT_GLOBAL_OPTS = r"(?:\s+(?:-[Cc]\s+\S+|--git-dir(?:=|\s+)\S+|--work-tree(?:=|\s+)\S+))*"

READONLY_SEARCH_PREFIX = re.compile(r"^\s*(?:grep|egrep|fgrep|rg|Select-String|findstr)\b", re.IGNORECASE)

RISKY_COMMAND_RULES: list[tuple[str, re.Pattern[str]]] = [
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


# --- Recursive-force delete denylist ---------------------------------------------------------------------------------

DELETE_LABEL = "Destructive recursive delete (rm -rf)"
DELETE_VERBS = {"rm", "remove-item", "ri", "rmdir", "rd", "del", "erase"}
# Commands that run their arguments, so a delete verb or a quoted script among them is executed.
RUNNERS = {
    "sudo", "doas", "su", "env", "command", "builtin", "nohup", "nice", "time", "timeout", "stdbuf", "xargs", "find",
    "bash", "sh", "zsh", "dash", "eval", "ssh", "wsl", "docker", "kubectl", "cmd", "pwsh", "powershell",
    "iex", "invoke-expression", "invoke-command", "icm", "foreach-object", "%",
}
# Any of these in a script means heredoc or multi-line text may be executed.
EXECUTORS = (RUNNERS - {"command", "builtin", "time", "find", "%", "foreach-object"}) | {
    "source", ".", "python", "python3", "py", "node", "perl", "ruby",
}
DATA_COMMANDS = {"cat", "tee", "echo", "printf", "write-output", "write-host", "set-content", "add-content", "out-file"}
FILE_WRITERS = {"tee", "set-content", "add-content", "out-file"}
DOCUMENT_TARGETS = re.compile(r"(?i)(?:\.(?:md|txt|rst|log)|^/dev/null|^\$null|^nul|^&\d)$")
SHELL_KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "!", "{", "}"}
HEREDOC = re.compile(r"<<-?[ \t]*\\?(['\"]?)([^\s;&|<>()'\"]+)\1")


def _lex(text: str, i: int, segments: list, closer: str = "") -> int:
    """Append (words, literal_bodies) for each command from `text[i:]`; return the position after `closer`."""
    words: list[str] = []
    bodies: list[str] = []
    pending: list[tuple[str, bool, list[str]]] = []  # heredoc delimiter, expands, bodies of the owning command
    word = ""

    def end_word() -> None:
        nonlocal word
        if word:
            words.append(word)
        word = ""

    def end_command() -> None:
        nonlocal words, bodies
        end_word()
        if words or bodies or pending:
            segments.append((words, bodies))
        words, bodies = [], []

    while i < len(text):
        ch, nxt = text[i], text[i + 1 : i + 2]
        if ch == closer:
            i += 1
            break
        if ch == "@" and nxt in ("'", '"') and text[i + 2 : i + 3] in ("\n", "\r"):  # PowerShell here-string
            end = text.find("\n" + nxt + "@", i + 2)
            end = len(text) if end < 0 else end
            bodies.append(text[i + 2 : end])
            if nxt == '"':
                _lex_substitutions(bodies[-1], segments)
            i = end + 3
        elif ch in "'\"":
            ansi = word.endswith("$")
            j, chunk = i + 1, ""
            while j < len(text) and text[j] != ch:
                if ch == '"' and text.startswith("$(", j):
                    end = _lex(text, j + 2, segments, ")")
                    chunk, j = chunk + text[j:end], end
                    continue
                # `"a\"b"` continues past the quote; PowerShell's `"C:\"` ends at it.
                if text[j] == "\\" and (ansi or (ch == '"' and text[j + 1 : j + 2] in ('"', "\\") and '"' in text[j + 2 :])):
                    j += 1
                chunk, j = chunk + text[j : j + 1], j + 1
            if j >= len(text):  # unterminated: an ordinary character
                word, i = word + ch, i + 1
                continue
            word += chunk
            if "\n" in chunk and "$(" not in chunk:
                bodies.append(chunk)
            i = j + 1
        elif ch == "\\" and nxt:
            if nxt == " " and not re.match(r"(?i)(?:-\w+:)?(?:[a-z]:|%|\$env:|\.\\)", word):
                word, i = word + " ", i + 2
            elif nxt in "'\"\\;()`":
                word, i = word + ch + nxt, i + 2
            else:
                word, i = word + ch, i + 1
        elif text.startswith("$(", i) or (ch == "`" and "`" in text[i + 1 :].split("\n", 1)[0]):
            end = _lex(text, i + 2, segments, ")") if ch == "$" else _lex(text, i + 1, segments, "`")
            word, i = word + text[i:end], end
        elif text.startswith("<#", i):  # PowerShell block comment
            end = text.find("#>", i + 2)
            i = len(text) if end < 0 else end + 2
        elif ch == "#" and not word:
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
        elif text.startswith("<<", i) and not text.startswith("<<<", i) and HEREDOC.match(text, i):
            opened = HEREDOC.match(text, i)
            end_word()
            expands = not opened.group(1) and "\\" not in opened.group(0)
            pending.append((opened.group(2), expands, bodies))
            i = opened.end()
        elif ch == "\n":
            i += 1
            for delimiter, expands, owner in pending:
                end = re.compile(rf"^\t*{re.escape(delimiter)}\r?$", re.MULTILINE).search(text, i)
                if end:  # an unterminated heredoc is read as commands (fail closed)
                    owner.append(text[i : end.start()])
                    if expands:
                        _lex_substitutions(owner[-1], segments)
                    i = end.end() + 1
            end_command()
            pending.clear()
        elif text.startswith("(x86)", i):
            word, i = word + "(x86)", i + 5
        elif ch == "(":
            word = word.removesuffix("@")
            end_word()
            if any(_name(w) in DELETE_VERBS for w in words):
                i = _lex_group_argument(text, i + 1, words, segments)
            else:
                end_command()
                i += 1
        elif ch in ";|)" or (ch == "&" and nxt != ">" and text[i - 1 : i] not in (">", "<")):
            end_command()
            i += 1
        elif ch in "<>":
            if word.isdigit() or word == "&":
                word = ""
            end_word()
            words.append(ch)
            i += 2 if nxt == ch or (ch == ">" and nxt == "|") else 1
        elif ch.isspace() or (ch == "," and word.count("{") <= word.count("}")):
            end_word()
            i += 1
        else:
            word, i = word + ch, i + 1
    end_command()
    return i


def _lex_group_argument(text: str, i: int, words: list[str], segments: list) -> int:
    """PowerShell `(...)` / `@(...)` argument of a delete: every word inside is a target."""
    inner: list = []
    end = _lex(text, i, inner, ")")
    segments.extend(inner)
    words.extend(word for group, _ in inner for word in group)
    if re.match(r"\s*(?:\[|[A-Za-z]+-[A-Za-z]+(?![\w.\\/-]))", text[i:]):  # computed by a cmdlet or method: unknown
        words.append("*")
    return end


def _lex_substitutions(body: str, segments: list) -> None:
    """Commands an unquoted heredoc or `@"` here-string runs while expanding its text."""
    for match in re.finditer(r"(?<!\\)(?:\$\(|`)", body):
        _lex(body, match.end(), segments, ")" if match.group() == "$(" else "`")


def _name(word: str) -> str:
    base = word.lstrip("\\{").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


def _command(words: list[str]) -> list[str]:
    """Words from the command name on, past assignments and shell keywords."""
    redirected = False
    for index, word in enumerate(words):
        if redirected or word in (">", "<"):  # leading redirection: `>out rm ...`
            redirected = not redirected
        elif word.lower() not in SHELL_KEYWORDS and not re.match(r"^(?:[A-Za-z_]\w*\+?=|\$[\w:]+=?|=$)", word):
            return words[index:]
    return []


def _is_inert(words: list[str], segments: list) -> bool:
    """Whether literal text given to `words` is only data: nothing runs it, and it is written to documents only."""
    command = _command(words)
    name = _name(command[0]) if command else ""
    if name == "git":
        data = any(w in ("commit", "tag", "notes") for w in command)
    elif name in ("gh", "glab"):  # other subcommands (codespace ssh, aliases) can run the text
        data = command[1:2] in (["pr"], ["mr"], ["issue"], ["release"])
    else:
        data = not name or name in DATA_COMMANDS
    if not data:
        return False
    for other, _ in segments:
        command = _command(other)
        if command and _name(command[0]) in EXECUTORS:
            return False
        files = [other[k + 1] for k, w in enumerate(other[:-1]) if w == ">"]
        if command and _name(command[0]) in FILE_WRITERS:
            files += [w for w in command[1:] if not w.startswith("-") and w not in (">", "<")][:1]
        if not all(DOCUMENT_TARGETS.search(f) for f in files):
            return False
    return True


HOME_PREFIX = re.compile(r"(?i)^(?:~|\$HOME(?!\w)|\$\{HOME\}|%USERPROFILE%|\$env:USERPROFILE(?!\w)|\$\{env:USERPROFILE\})")
TEMP_PREFIX = re.compile(r"(?i)^(?:%(?:TEMP|TMP)%|\$env:(?:TEMP|TMP)(?!\w)|\$\{env:(?:TEMP|TMP)\})")
WINDOWS_VARIABLE = re.compile(r"(?i)^(?:%|\$env:|\$\{env:)(?:SystemRoot|WINDIR|ProgramFiles|ProgramData)")
VARIABLE = re.compile(r"\$\([^()]*(?:\([^()]*\))?[^()]*\)|\$\{[^}]*\}|\$env:\w+|\$\w+|\$[@*#?$!-]|%[^%/]+%|`[^`]*`")
WILDCARDS = {"*", ".*", "**", "*.*"}
SYSTEM_DIRS = {"etc", "usr", "bin", "sbin", "lib", "lib64", "boot", "sys", "proc", "dev", "root", "opt"}
WINDOWS_SYSTEM_DIRS = {"windows", "program files", "program files (x86)", "programdata"}


def _is_git_component(part: str) -> bool:
    name = part.rstrip(". ").lower()  # Windows ignores trailing dots/spaces; GIT~1 is the 8.3 alias
    return name == ".git" or re.fullmatch(r"git~\d+", name) is not None


def _is_denied_path(target: str) -> bool:
    path = re.sub(r"/{2,}", "/", target.replace("\\", "/"))
    if not path:
        return False
    # HKCU:, Env:, Registry:: (only as the prefix of the target)
    if re.match(r"[A-Za-z]{2,}[\w.]*:|(?:Microsoft\.PowerShell\.\w+/)?[A-Za-z][\w.-]*::", path):
        return True
    if WINDOWS_VARIABLE.match(path) or any(_is_git_component(p) for p in path.split("/")):
        return True
    path = TEMP_PREFIX.sub("<temp>", HOME_PREFIX.sub("<home>", path)).rstrip("/") or "/"
    if path.rsplit("/", 1)[-1] in WILDCARDS:
        return True
    path = posixpath.normpath(path)
    if path in ("/", ".", "<home>", "<temp>") or re.fullmatch(r"\.\.(?:/\.\.)*|<home>[^/]+", path):
        return True
    rest = VARIABLE.sub("", path)
    if rest != path and rest.strip("/") in WILDCARDS | {"", ".", ".."}:  # an empty variable widens the target
        return True
    drive = re.match(r"(?i)(?:/mnt/[a-z]|/[a-z]|[a-z]:)(?=/|$)", path)
    if drive:
        parts = [p.rstrip(". ").lower() for p in path[drive.end() :].split("/") if p]
        if not parts or parts[0] in WINDOWS_SYSTEM_DIRS:
            return True
        return parts[0] == "users" and (len(parts) <= 2 or parts[2:] == ["appdata", "local", "temp"])
    if not path.startswith("/"):
        return False
    parts = path[1:].split("/")
    if parts[0] in SYSTEM_DIRS:
        return True
    if parts[0] == "var":
        return not (parts[1:2] == ["tmp"] and len(parts) > 2)
    return (parts[0] in ("home", "Users") and len(parts) <= 2) or parts == ["tmp"]


def _expand_braces(target: str) -> list[str]:
    match = re.search(r"(?<!\$)\{([^{}]*,[^{}]*)\}", target)
    if not match:
        return [target]
    head, tail = target[: match.start()], target[match.end() :]
    return [t for option in match.group(1).split(",") for t in _expand_braces(head + option + tail)]


def _is_denied_target(target: str) -> bool:
    for candidate in _expand_braces(target):
        if _is_denied_path(candidate):
            return True
        # A POSIX shell drops unquoted backslashes (`\.git`, `\/etc`).
        windows = re.match(r"(?i)[a-z]:|%|\$env:", candidate)
        if "\\" in candidate and not windows and _is_denied_path(candidate.replace("\\", "")):
            return True
    return False


PS_PARAMETERS = (
    "recurse", "force", "path", "literalpath", "confirm", "whatif", "debug", "filter", "include", "exclude", "erroraction", "errorvariable", "ea", "warningaction", "warningvariable",
    "informationaction", "informationvariable", "progressaction", "pipelinevariable", "outvariable", "verbose",
)


def _is_denied_delete(verb: str, args: list[str], sudo: bool) -> bool:
    """`args` follow the delete verb."""
    recursive = force = end_of_flags = skip = False
    targets: list[str] = []
    for word in args:
        if skip:
            skip = False
        elif word in (">", "<"):
            skip = True
        elif end_of_flags or not word.startswith("-"):
            targets.append(word)
        elif word == "--":
            end_of_flags = True
        else:
            name, colon, value = word.lstrip("-").partition(":")
            name = name.lower()
            if value and name and ("path".startswith(name) or "literalpath".startswith(name) or name in ("lp", "pspath")):
                targets.append(value)
            short = word if re.fullmatch(r"-[rRfvdiI]+", word) else ""
            # `rm -rfx`: any letter cluster, unless it spells a PowerShell parameter (`rm` is also its alias).
            if verb == "rm" and re.fullmatch(r"-[A-Za-z]+", word) and not any(p.startswith(name) for p in PS_PARAMETERS):
                short = word
            recursive = recursive or "r" in short.lower() or name == "recursive" or (name != "" and "recurse".startswith(name))
            force = force or "f" in short or (name != "" and "force".startswith(name))
            skip = not colon and name in ("erroraction", "ea", "include", "exclude", "filter")  # value is the next word
    return recursive and force and (sudo or any(_is_denied_target(t) for t in targets))


def _has_denied_delete(script: str, sudo: bool = False) -> bool:
    script = re.sub(r"(?<=\s)[\\`]\r?\n", " ", re.sub(r",[ \t]*\r?\n", ",", script))  # line continuations
    segments: list = []
    _lex(script, 0, segments)
    for words, bodies in segments:
        if bodies and not _is_inert(words, segments):  # judge executed text whole and line by line
            for body in bodies:
                lines = body.splitlines()
                if any(_has_denied_delete(t, sudo) for t in ([body, *lines] if len(lines) > 1 else lines)):
                    return True
        command = _command(words)
        if not command:
            continue
        name, elevated = _name(command[0]), sudo
        if name in RUNNERS:
            elevated = sudo or name in ("sudo", "doas") or "sudo" in command
            if any(_has_denied_delete(a, elevated) for a in command[1:] if re.search(r"\s", a) and "\n" not in a):
                return True
            verb = next((k for k in range(1, len(command)) if _name(command[k]) in DELETE_VERBS), None)
            if verb is None:
                continue
            command, name = command[verb:], _name(command[verb])
        if name in DELETE_VERBS and _is_denied_delete(name, command[1:], elevated):
            return True
    return False


def check_command(cmd: str) -> str | None:
    """Label of the first risky operation in `cmd`."""
    if not cmd:
        return None
    for line in cmd.splitlines():
        for seg in _split_shell_segments(line):
            stripped = seg.strip()
            if READONLY_SEARCH_PREFIX.match(stripped) and not any(m in stripped for m in ("$(", "`", "<(", ">(")):
                continue
            for label, pattern in RISKY_COMMAND_RULES:
                if pattern.search(stripped):
                    return label
    return DELETE_LABEL if _has_denied_delete(cmd) else None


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
    hit = check_command(cmd)
    for script in ctx_scripts(tool_name, tool_args):  # ctx_execute code / ctx_batch commands run in a shell too
        hit = hit or check_command(script)
    if hit:
        reason = (
            f"[risky-ops-guard] High-risk operation detected: {hit}. "
            "Explain the rationale and impact clearly and obtain explicit user approval before running."
        )
        return emit_block(args.agent, args.event, reason, ask_user=True)

    return emit_allow(args.agent, args.event)


if __name__ == "__main__":
    sys.exit(main())
