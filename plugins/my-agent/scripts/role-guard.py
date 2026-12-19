"""Rules between roles, read from the role files (see roles.py). Reading is blocked only for the recruit skill's
testers, under doc/roles.

- A role that `owns` a folder is the only one that writes there (Creator: the wiki and doc/planning). Deleting,
  moving or copying over a folder that holds one counts as writing it.
- A role with `writes` writes nowhere else, and commits only files inside it.
- The approver (Creator) changes doc/planning/permissions.md and runs `git push` only in a turn the user started or
  answered, in its main conversation.
- Only roles with `push: true` run `git push`, and only commits the ledger (doc/planning/ledger.md) lists as
  보고됨 or 배포됨, or that touch nothing but the pusher's own folders.
- A role uses only the MCP servers its `mcp` lists (none when left out): MCP tools change things outside the
  files the other rules watch (GitHub, databases), so they are held by name.
- A role window does not start another Claude session and does not ask the user (AskUserQuestion): only the
  approver's window has the user.
A session's subagents follow the session's role. Any error while checking a tool call blocks it. Works the same
in a project without git: the git rules simply never apply.

The rules stop mistakes, not a role that tries to get around them. Shell commands are read the way they are
usually written: quotes, comments, heredocs, cd, `sh -c`, the files common commands change, and git commands that
throw work away. shortcut: disguised forms ($'git' push, eval, echo ... | sh, git aliases, Start-Process) and
programs that write files themselves (scripts, make, npm) pass; a role that must be held tightly needs a sandbox.

SessionStart: remember each role session's id; start the ledger (with a baseline commit in a git project).
PreToolUse: block a forbidden call with exit 2.
  The owner of doc/roles changes role files only in a turn the user started or answered, in the main conversation.
  The recruit skill's role-sim and role-grader may not read doc/roles (hooks.json sends only those reads here).
Stop: the owner of doc/roles must leave the role files valid; the .claude/agents launch files follow them.
Self-check: python -I tests/test_role_guard.py (and test_shell.py) from the repo root.
"""
import functools
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import transcript
from roles import (CONFIG, PERMISSIONS, PROJECT_ROLES, TEMP, approver, area_root, check, edit_target, in_area, label,
                   launch_files, load, mcp_allowed, plain_path, project_root, remember_session, session_role,
                   sync_agents)

SHELL_TOOLS = ("Bash", "PowerShell", "Monitor")
SEP = re.compile(r"[;&|()\n`]|(?<![^\s;&|()`])[{}](?![^\s;&|()`])")  # sh braces only as words (xargs, find use {})
PS_SEP = re.compile(r"[;&|()\n`{}]")  # PowerShell: every script block runs code
KEYWORDS = {"!", "if", "then", "elif", "else", "while", "until", "do"}  # sh words a command may follow
REDIRECT_OP = re.compile(r"(?<![-=>@])@?>>?@?")  # in the blanked text, & and | inside >&, &>, >| show as @
IN_OP = re.compile(r"<<<|<<-?|<@?")
WORD = re.compile(r"[ \t]*([^\s<>]+)")
HEREDOC = re.compile(r"<<(-?)[ \t]*((?:[^\s;|&()<>'\"\\]|\\.|'[^'\n]*'|\"[^\"\n]*\")+)")
NULL_SINKS = {"/dev/null", "nul", "$null", "-"}

SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "pwsh", "powershell", "cmd"}
PREFIXES = {"wsl", "env", "sudo", "nohup", "time", "command", "builtin", "exec", "nice", "timeout", "xargs"}
PREFIX_VALUES = {"wsl": {"-d", "--distribution", "-u", "--user", "--cd"}, "sudo": {"-u", "-g", "-D", "--chdir"},
                 "env": {"-u", "-C", "--chdir"}, "exec": {"-a"}, "timeout": {"-s", "-k"}, "nice": {"-n"},
                 "xargs": {"-I", "-n", "-P", "-L", "-d", "-a"}}  # options that take a value
CHDIR = {"env": {"-C", "--chdir"}, "wsl": {"--cd"}, "sudo": {"-D", "--chdir"}}  # run that one command elsewhere
CD = {"cd", "pushd", "popd", "set-location", "sl", "chdir"}
# their arguments are text to print or look up, never a command: `grep -rn rm .`, `which rm`
TEXT_ONLY = {"echo", "printf", "grep", "egrep", "fgrep", "rg", "ag", "ack", "write-host", "write-output",
             "select-string", "sls", "which", "where", "type", "man", "help", "get-command", "gcm", "get-help"}
INTERPRETERS = {"python", "py", "pypy", "node", "deno", "bun", "perl", "ruby", "php"}
WEB = {"curl", "wget", "invoke-webrequest", "iwr", "invoke-restmethod", "irm"}
DELETES = {"rm", "rmdir", "unlink", "del", "erase", "rd", "ri", "remove-item"}
COPY = {"cp", "copy", "copy-item", "cpi", "install", "rsync", "ln", "scp"}  # only the destination changes
MOVE = {"mv", "move", "move-item", "mi"}
RENAME = {"rename-item", "rni", "ren"}
# commands whose arguments name the files they change
FILE_VERBS = DELETES | COPY | MOVE | RENAME | WEB | {
    "touch", "mkdir", "md", "truncate", "tee", "chmod", "chown", "ni", "new-item", "clear-content", "clc",
    "set-content", "sc", "add-content", "ac", "out-file", "tee-object", "dd", "sed"}
SWEEPING = DELETES | {"chmod", "chown"} | (COPY - {"ln"})  # with a recursive option: everything under a folder
FIRST_ONLY = {"set-content", "sc", "add-content", "ac", "out-file", "new-item", "ni"}  # [-Path] then -Value
PS_STYLE = {"remove-item", "ri", "new-item", "ni", "clear-content", "clc", "move-item", "mi", "rename-item", "rni",
            "set-content", "sc", "add-content", "ac", "out-file", "tee-object", "copy-item", "cpi",
            "invoke-webrequest", "iwr", "invoke-restmethod", "irm"}
GNU_VALUES = {"cp": {"-t", "--target-directory", "-S"}, "mv": {"-t", "--target-directory", "-S"},
              "ln": {"-t", "--target-directory"}, "install": {"-t", "--target-directory", "-m", "-o", "-g"},
              "mkdir": {"-m"}, "touch": {"-d", "-r", "-t"}, "sed": {"-e", "-f", "--expression", "--file"},
              "curl": {"-o", "--output", "--output-dir", "-d", "-H", "-X", "-u", "-A", "-w", "--data", "--header"},
              "wget": {"-O", "--output-document", "-P", "-o"}, "rsync": {"-e"}}
PS_PATHS = {"-path", "-literalpath", "-lp", "-filepath", "-destination", "-outfile"}
PS_VALUES = {"-value", "-encoding", "-itemtype", "-type", "-inputobject", "-filter", "-include", "-exclude",
             "-name", "-newname", "-uri", "-method", "-body", "-headers", "-variable"}
PS_OPTS = PS_PATHS | PS_VALUES
# writing words in code this does not parse (interpreters, find); shortcut: a program that writes files itself
# (a script, make, npm) is not seen
LOOSE_WRITE = re.compile(
    r"(^|[\s;&|(`])(rm|rmdir|mv|cp|mkdir|touch|tee|truncate|del|remove-item|set-content|add-content|out-file"
    r"|new-item|move-item|copy-item)(?=[ \t]+[^\s;&|)`])|\s-delete\b|-exec\b"
    r"|write_text|write_bytes|(?<!stdout)(?<!stderr)\.write\(|os\.(remove|unlink|rename|replace|mkdir|makedirs|rmdir)"
    r"|shutil\.(?!which)|\.unlink\(|\.rm\("
    r"|open\([^)]*,\s*(?:mode\s*=\s*)?['\"](?:[wax]|r\+)|\.open\(\s*(?:mode\s*=\s*)?['\"](?:[wax]|r\+)"
    r"|writefile|appendfile|createwritestream|unlinksync|rmsync|mkdirsync|renamesync|copyfile"
    r"|\[(?:system\.)?io\.(?:file|directory)\]::(?:write|append|delete|move|copy|create|replace)"
)
VARS = {"$pwd": ".", "${pwd}": ".", "$home": "~", "${home}": "~", "$env:userprofile": "~", "%userprofile%": "~",
        "$tmp": str(TEMP), "${tmp}": str(TEMP), "$temp": str(TEMP), "${temp}": str(TEMP), "$tmpdir": str(TEMP),
        "${tmpdir}": str(TEMP), "%temp%": str(TEMP), "%tmp%": str(TEMP), "$env:temp": str(TEMP),
        "$env:tmp": str(TEMP), "${env:temp}": str(TEMP), "${env:tmp}": str(TEMP), "/tmp": str(TEMP)}
TEMP_ALIASES = tuple(k for k, v in VARS.items() if v == str(TEMP))
# the core writes a vault only through these subcommands; inspect/lint/doctor/retrieve stay open
CORE_WRITE = re.compile(r"\b(apply|recover|checkpoint|migrate|enqueue|claim|complete|fail|prune|adopt|init)\b|\bmode\s+set\b")
VAULT_SCRIPTS = re.compile(r"setup-[\w-]+\.sh|allocate-address\.sh|wiki-lock\.sh")
GIT_TREE = {"switch", "merge", "rebase", "pull", "cherry-pick", "revert", "am", "apply"}  # rewrite the work tree
GIT_WRITES = GIT_TREE | {"add", "rm", "mv", "restore", "checkout", "reset", "clean", "stash", "commit"}
COMMIT_LONG_VALUE = {"--message", "--file", "--reuse-message", "--reedit-message", "--author", "--date", "--template",
                     "--fixup", "--squash", "--cleanup", "--trailer", "--pathspec-from-file"}
CLAUDE_MANAGE = {"plugin", "plugins", "mcp", "config", "doctor", "update", "install", "auth", "agents", "--version",
                 "-v", "--help", "-h"}

LEDGER = Path("doc") / "planning" / "ledger.md"
HEX = re.compile(r"\b[0-9a-f]{7,40}\b")
BASELINE = re.compile(r"기준 커밋:\s*([0-9a-f]{7,40})")
LEDGER_TEMPLATE = """# 작업 장부
{baseline}
| 날짜 | 작업 | 담당 | 명세 경로 | 상태 | 커밋 | 비고 |
|---|---|---|---|---|---|---|
"""
BASELINE_LINE = "\n기준 커밋: {head} (my-agent 설치 시점. 이 커밋과 그 이전 커밋은 push 검사에서 뺀다. 지우지 말 것)\n"


def git_run(repo: Path, *args) -> subprocess.CompletedProcess:
    # paths as written (git quotes non-ASCII names otherwise); a git that hangs raises, which blocks the call
    return subprocess.run(["git", "-c", "core.quotePath=false", "-C", str(repo), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=30, stdin=subprocess.DEVNULL)


@functools.lru_cache(maxsize=None)  # one hook call asks git the same things from several checks
def git_out(repo: Path, *args) -> str | None:
    out = git_run(repo, *args)
    return out.stdout.strip() if out.returncode == 0 else None


def ensure_ledger(project: Path) -> None:
    """First session: start the ledger. In a git project it records today's HEAD as the baseline, so commits made
    before my-agent was installed never block a push."""
    ledger = project / LEDGER
    if ledger.exists() or project == Path.home().resolve():  # from here on it is the Creator's file
        return
    head = git_out(project, "rev-parse", "--verify", "-q", "--short=9", "HEAD") if (project / ".git").exists() else None
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(LEDGER_TEMPLATE.format(baseline=BASELINE_LINE.format(head=head) if head else ""), "utf-8")


# ---- reading a shell command -------------------------------------------------------------------------------

class Call(NamedTuple):
    prog: str
    args: list[str]
    here: Path | None  # the folder it runs in; None after a cd to somewhere this cannot tell
    redirects: list[str]  # where > and >> send output
    text: str  # as written, plus the heredoc an interpreter reads
    bare: str  # where to look for writing words: an interpreter's whole code, else the command outside quotes
    fed: bool  # gets its arguments from stdin (xargs): which files it touches is unknown


def read_bodies(cmd: str, i: int, pending: list) -> tuple[int, list[tuple[str, str]]]:
    """The heredoc bodies starting at i, one per pending (marker, dash): (index after them, [(marker, body)])."""
    found, n = [], len(cmd)
    for marker, dash in pending:
        lines = []
        while i < n:
            end = cmd.find("\n", i)
            end = n if end < 0 else end
            line, i = cmd[i:end], end + 1
            if (line.lstrip("\t") if dash else line) == marker:
                break
            lines.append(line)
        found.append((marker, "\n".join(lines)))
    return min(i, n), found


def heredoc_at(cmd: str, i: int):
    """(marker, dash, end of the <<word) of a heredoc at i whose end line exists, else None."""
    if cmd.startswith("<<<", i) or i and cmd[i - 1] == "<":
        return None
    m, eol = HEREDOC.match(cmd, i), cmd.find("\n", i)
    if not m or eol < 0:
        return None
    marker, dash = dequote(m.group(2), False), bool(m.group(1))
    if not any((line.lstrip("\t") if dash else line) == marker for line in cmd[eol + 1:].split("\n")):
        return None
    return marker, dash, m.end()


def close_quote(cmd: str, i: int, ps: bool, subs: list | None = None) -> tuple[int, bool]:
    """(index just past the quote closing the one at i, whether it closes). A $(...) inside double quotes (and in sh
    a `...`) is skipped whole: git commit -m "$(cat <<'EOF' ... don't ... EOF)". Its code runs too: subs gets it."""
    q, j, n, esc = cmd[i], i + 1, len(cmd), ("`" if ps else "\\")
    while j < n:
        if q == '"' and cmd[j] == esc:
            j += 2
        elif q == '"' and cmd.startswith("$(", j):
            end = close_paren(cmd, j + 2, ps)
            if subs is not None:
                subs.append(cmd[j + 2:end - 1])
            j = end
        elif q == '"' and not ps and cmd[j] == "`":
            end = cmd.find("`", j + 1)
            end = n if end < 0 else end
            if subs is not None:
                subs.append(cmd[j + 1:end])
            j = end + 1
        elif cmd[j] == q and ps and cmd[j + 1:j + 2] == q:  # '' and "" inside PowerShell quotes
            j += 2
        elif cmd[j] == q:
            return j + 1, True
        else:
            j += 1
    return n, False


def close_paren(cmd: str, j: int, ps: bool) -> int:
    """Index just past the ) closing a $( opened before j; quotes, comments and heredocs inside are skipped."""
    depth, n, esc, pending = 1, len(cmd), ("`" if ps else "\\"), []
    while j < n:
        c = cmd[j]
        if c == "\n" and pending:
            j, pending = read_bodies(cmd, j + 1, pending)[0], []
        elif c == esc:
            j += 2
        elif c in "'\"":
            j = close_quote(cmd, j, ps)[0]
        elif c == "#" and cmd[j - 1] in " \t\n;&|(":
            end = cmd.find("\n", j)
            j = n if end < 0 else end
        elif not ps and cmd.startswith("<<", j) and heredoc_at(cmd, j):
            marker, dash, j = heredoc_at(cmd, j)
            pending.append((marker, dash))
        else:
            depth += (c == "(") - (c == ")")
            j += 1
            if not depth:
                return j
    return n


def scan(cmd: str, ps: bool = False) -> tuple[str, str, dict[str, list[str]], list[str]]:
    """Reads a command once, left to right. Returns the command without comments and heredoc bodies; the same with
    quoted text and escaped characters replaced by _, so only real separators, redirects and word breaks are left
    (both the same length); the heredoc bodies by end marker. ps: PowerShell (backtick escapes, '' and "" inside
    quotes, @'...'@); otherwise POSIX sh. Last, (where it sits in the result, code) of each $(...) inside double
    quotes."""
    cmd = cmd.replace("\r\n", "\n")
    esc = "`" if ps else "\\"
    code, blank, bodies, pending, i, n, subs = [], [], {}, [], 0, len(cmd), []

    at = 0

    def put(written: str, shown: str) -> None:
        nonlocal at
        code.append(written)
        blank.append(shown)
        at += len(shown)

    while i < n:
        c, last = cmd[i], blank[-1][-1] if blank else "\n"
        if c == "\n" and pending:  # heredoc bodies follow the line that opened them
            put(c, c)
            i, found = read_bodies(cmd, i + 1, pending)
            for marker, body in found:
                bodies.setdefault(marker, []).append(body)
            pending = []
        elif c == esc and i + 1 < n:
            put(cmd[i:i + 2], "__")
            i += 2
        elif ps and cmd.startswith(("@'", '@"'), i) and re.match(r"[ \t]*\n", cmd[i + 2:]):
            close = cmd.find("\n" + cmd[i + 1] + "@", i)
            end, j = (n if close < 0 else close + 3), i + 2
            while cmd[i + 1] == '"' and j < end:  # @"..."@ runs the $(...) inside it; @'...'@ does not
                if cmd[j] == "`":
                    j += 2
                elif cmd.startswith("$(", j):
                    k = min(close_paren(cmd, j + 2, ps), end)
                    subs.append((at, cmd[j + 2:k - 1]))
                    j = k
                else:
                    j += 1
            put(cmd[i:end], cmd[i:i + 2] + "_" * (end - i - 2))
            i = end
        elif c in "'\"":
            found = []
            end, closed = close_quote(cmd, i, ps, found)
            subs += [(at, sub) for sub in found]
            put(cmd[i:end], c + "_" * (end - i - 2) + c if closed else c + "_" * (end - i - 1))
            i = end
        elif c == "#" and last in " \t\n;&|()`{}":
            end = cmd.find("\n", i)
            i = n if end < 0 else end
        elif cmd.startswith("${", i) and cmd.find("}", i + 2) >= 0:  # ${var}, ${env:TEMP}: part of one word
            end = cmd.find("}", i + 2) + 1
            put(cmd[i:end], "$" + "_" * (end - i - 1))
            i = end
        elif not ps and cmd.startswith("<<", i) and heredoc_at(cmd, i):
            marker, dash, end = heredoc_at(cmd, i)
            pending.append((marker, dash))
            put(cmd[i:end], re.sub(r"['\"\\]", "_", cmd[i:end]))
            i = end
        elif c == "&" and (last in "<>" or cmd.startswith(">", i + 1)) or c == "|" and last == ">":
            put(c, "@")  # part of a redirect (2>&1, &>file, >|file), not a separator
            i += 1
        else:
            put(c, c)
            i += 1
    return "".join(code), "".join(blank), bodies, subs


def dequote(word: str, ps: bool) -> str:
    """A word's value: quotes dropped and escapes applied."""
    esc, out, i, n = ("`" if ps else "\\"), [], 0, len(word)
    while i < n:
        c = word[i]
        if c == esc and i + 1 < n:
            out.append(word[i + 1])
            i += 2
        elif c in "'\"":
            j = i + 1
            while j < n and word[j] != c:
                j += c == '"' and word[j] == esc and j + 1 < n
                out.append(word[j])
                j += 1
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def resolve(spelled: str, here: Path | None) -> Path | None:
    """A path as a command spells it (C:/x, /c/x, /mnt/c/x, ~/x, $PWD/x, $TEMP/x, relative) as an absolute Path;
    None when it depends on something this cannot tell (another variable, an unknown folder)."""
    s = re.sub(r"^//[?.]/", "", spelled.replace("\\", "/"))
    low = s.lower()
    for var, value in VARS.items():
        if low == var or low.startswith(var + "/"):
            s = value + s[len(var):]
            break
    if "$" in s or re.search(r"%\w+%", s):
        return None
    if s == "~" or s.startswith("~/"):
        s = str(Path.home()) + s[1:]
    m = re.match(r"^/(?:mnt/)?([a-zA-Z])(/.*|$)", s)
    if os.name == "nt" and m:
        s = f"{m.group(1)}:{m.group(2) or '/'}"
    if here is None and not Path(s).is_absolute():
        return None
    try:
        return ((here or Path.cwd()) / s).resolve()
    except (OSError, ValueError):
        return None


def prog_name(word: str) -> str:
    return re.sub(r"\.(exe|cmd|bat|ps1)$", "", re.split(r"[\\/]", word)[-1].lower())


def is_interpreter(prog: str) -> bool:
    return re.sub(r"[\d.]+$", "", prog) in INTERPRETERS  # python3, python3.12


def shell_code(prog: str, args: list[str]) -> str | None:
    """The code a shell runs from -c, /c or -Command; None for a script file or stdin (not read)."""
    for k, a in enumerate(args):
        low = a.lower()
        if prog == "cmd":
            if low[:2] in ("/c", "/k"):
                return " ".join([a[2:], *args[k + 1:]]).strip()
        elif prog in ("powershell", "pwsh"):
            if low in ("-c", "-command"):
                return " ".join(args[k + 1:])
        elif re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", a):  # -c, -lc, -ec
            return args[k + 1] if k + 1 < len(args) else ""
    return None


def segments(cmd: str, here: Path | None, ps: bool = False):
    """Yields a Call for each simple command, also inside sh -c "...". A cd moves `here` for the commands after it;
    inside (...) it stays inside."""
    code, blank, bodies, subs = scan(cmd, ps)
    start, saved = 0, []
    for m in [*(PS_SEP if ps else SEP).finditer(blank), None]:
        end = m.start() if m else len(code)
        for at, sub in subs:  # out="$(git push 2>&1)" pushes; it runs before its command, in the same folder
            if start <= at < end:
                yield from segments(sub, here, ps)
        if blank[start:end].strip():
            here = yield from one_command(code[start:end], blank[start:end], here, ps, bodies)
        start, sep = (m.end(), m.group()) if m else (end, "")
        if sep == "(":
            saved.append(here)
        elif sep == ")" and saved:
            here = saved.pop()  # shortcut: PowerShell keeps a folder changed inside (...); rare in practice


def one_command(part: str, bpart: str, here: Path | None, ps: bool, bodies: dict):
    """The Calls of one simple command; returns the folder the next command runs in."""
    redirects, raw, bare = [], part, bpart

    def cut(a: int, b: int) -> None:
        nonlocal raw, bare
        raw, bare = raw[:a] + " " * (b - a) + raw[b:], bare[:a] + " " * (b - a) + bare[b:]

    for r in reversed(list(REDIRECT_OP.finditer(bpart))):
        t = WORD.match(bpart, r.end())
        target = dequote(part[t.start(1):t.end(1)], ps) if t else ""
        cut(r.start(), t.end() if t else r.end())
        if part[r.end() - 1] == "&" and (not target or target.isdigit() or target == "-"):
            continue  # 2>&1, >&-: another stream, no file
        if target and target.lower() not in NULL_SINKS:
            redirects.insert(0, target)
    markers = []
    for r in reversed(list(IN_OP.finditer(bare))):
        t = WORD.match(bare, r.end())
        if r.group().startswith("<<") and r.group() != "<<<" and t:
            markers.append(dequote(raw[t.start(1):t.end(1)], ps))
        cut(r.start(), t.end() if t else r.end())
    heredoc = "\n".join(b for marker in markers for b in bodies.get(marker, []))
    args = [dequote(raw[w.start():w.end()], ps) for w in re.finditer(r"\S+", bare)]
    fed, run_in = False, here
    while args:
        first = prog_name(args[0])
        if args[0] in KEYWORDS or "=" in args[0] and not args[0].startswith("-"):
            args = args[1:]  # FOO=1 git push, then rm x
        elif first in PREFIXES:
            fed, takes, args = fed or first == "xargs", PREFIX_VALUES.get(first, set()), args[1:]
            while args and (args[0].startswith("-") or re.fullmatch(r"[\w.]+=.*|\d+(\.\d+)?[smhd]?", args[0])):
                a, skip, opt, value = args[0], 1, None, ""
                if a.startswith("--"):  # --chdir=dir, --cd dir
                    opt, eq, value = a.partition("=")
                    if opt in takes and not eq:
                        value, skip = (args[1] if len(args) > 1 else ""), 2
                elif a.startswith("-"):  # -u x, -Cdir, -iC dir: the first letter that takes a value ends the group
                    j = next((j for j, ch in enumerate(a[1:], 1) if "-" + ch in takes), None)
                    if j:
                        opt, value = "-" + a[j], a[j + 1:]
                        if not value:
                            value, skip = (args[1] if len(args) > 1 else ""), 2
                if opt in CHDIR.get(first, ()):
                    run_in = resolve(value, run_in)
                args = args[skip:]
        else:
            break
    prog = prog_name(args[0]) if args else ""
    if redirects and (prog in CD or run_in != here):  # opened before the folder changes
        yield Call(prog if prog in CD else ":", [], here, redirects, "", "", fed)
        redirects = []
    if prog in CD:
        dest = next((a for a in args[1:] if a == "-" or not a.startswith("-")), None)
        if prog == "popd" or dest == "-" or prog == "pushd" and (dest is None or dest[:1] == "+"):
            return None  # back to a folder this does not track
        return resolve(dest or "~", here)
    code = shell_code(prog, args[1:]) if prog in SHELLS else None
    if code:
        yield from segments(code, run_in, prog in ("powershell", "pwsh"))
    if args or redirects:
        interpreter = is_interpreter(prog)
        body = "\n".join([part, heredoc]) if interpreter else part
        yield Call(prog, args[1:], run_in, redirects, body, body if interpreter else bpart, fed)
    return here


@functools.lru_cache(maxsize=None)
def calls(raw: str, cwd: Path | None, ps: bool) -> tuple[Call, ...]:
    """Every Call a shell command makes. Read once per hook call."""
    return tuple(segments(raw, cwd, ps))


class Git(NamedTuple):
    sub: str
    args: list[str]
    repo: Path | None


def git_parts(call: Call) -> Git | None:
    if call.prog != "git":
        return None
    repo, args, i = call.here, call.args, 0
    while i < len(args) and args[i].startswith("-"):  # global options: -C dir, -c key=value
        if args[i] == "-C" and i + 1 < len(args):
            repo = resolve(args[i + 1], repo)
        elif args[i].startswith("-C"):  # -C.. written together
            repo = resolve(args[i][2:], repo)
        i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
    return Git(args[i].lower() if i < len(args) else "", args[i + 1:], repo)


def git_calls(raw: str, cwd: Path, ps: bool = False) -> list[Git]:
    return [g for g in map(git_parts, calls(raw, cwd, ps)) if g]


def positionals(args: list[str], values: set[str] = frozenset()) -> list[str]:
    """Arguments that are not options (nor the value of an option in `values`); all of them after `--`."""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            return out + args[i:]
        if a in values:
            i += 1
        elif not a.startswith("-"):
            out.append(a)
    return out


def git_writes(call: Call) -> tuple[list[Path | None], list[Path]]:
    """(files or folders a git call changes in the work tree or puts into a commit; those of them it may throw
    away local changes under)."""
    sub, args, repo = git_parts(call)
    if sub not in GIT_WRITES:
        return [], []
    if repo is None:
        return [None], []
    top_s = git_out(repo, "rev-parse", "--show-toplevel")
    if not top_s:
        return [], []  # not a repository: git fails and changes nothing
    top, flags = Path(top_s).resolve(), set(args)
    if sub == "commit":
        return commit_files(args, repo, top), []
    if sub == "apply" and {"--check", "--stat", "--numstat", "--summary"} & flags and "--apply" not in flags:
        return [], []  # only reports on the patch
    if sub in GIT_TREE:
        return [top], [top] if {"-f", "--force", "--discard-changes"} & flags else []
    if sub == "reset":
        return ([top], [top]) if {"--hard", "--merge", "--keep"} & flags else ([], [])  # else only the index
    if sub == "clean":
        if "--dry-run" in flags or any(re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", a) for a in args):
            return [], []
        paths = [resolve(p, repo) for p in positionals(args, {"-e", "--exclude"})] or [top]
        return paths, paths
    if sub == "stash":
        verb = next((a for a in args if not a.startswith("-")), "push")
        if verb in ("list", "show", "drop", "clear", "create", "store"):
            return [], []
        return ([top], []) if verb in ("pop", "apply", "branch") else ([top], [top])  # stashing takes changes away
    pos = positionals(args, {"-s", "--source", "-b", "-B", "--orphan"})
    if sub == "checkout":
        if "--" in args:
            paths = [resolve(p, repo) for p in args[args.index("--") + 1:]] or [top]
            return paths, paths
        if not {"-b", "-B", "--orphan"} & flags:  # checkout <path>, checkout <commit> <path>: overwrites them
            paths = [p for p in (resolve(x, repo) for x in pos) if p and p.exists()]
            if paths:
                return paths, paths
        return [top], [top] if {"-f", "--force"} & flags else []  # a branch switch keeps local changes
    paths = [top if p.startswith(":") else resolve(p, repo) for p in pos] or [top]
    keeps = sub == "add" or "--cached" in flags or sub == "restore" and {"--staged", "-S"} & flags \
        and not {"--worktree", "-W"} & flags
    return paths, [] if keeps else paths


def commit_files(args: list[str], repo: Path, top: Path) -> list[Path]:
    """The files a commit records: what is staged (by any role: the staging area is shared); with -a also every
    changed file; with paths only those paths (--include: staged and those paths)."""
    names = lambda *a: [n for n in (git_out(repo, "diff", "--name-only", "-z", *a) or "").split("\0") if n]
    every = include = from_file = False
    specs, i = [], 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            specs += args[i:]
            break
        if not a.startswith("-"):
            specs.append(a)
        elif a.startswith("--"):
            every |= a == "--all"
            include |= a == "--include"
            from_file |= a.startswith("--pathspec-from-file")
            i += a in COMMIT_LONG_VALUE
        else:
            for j, ch in enumerate(a[1:], 1):  # -am"msg", -m x, -c HEAD
                every |= ch == "a"
                include |= ch == "i"
                if ch in "mFCct":
                    i += j == len(a) - 1
                    break
    if from_file:
        return [top]
    staged = names("--cached")
    if every:
        found = staged + names()
    elif specs:
        head = git_out(repo, "rev-parse", "--verify", "-q", "HEAD")
        found = (staged if include else []) + (names("HEAD", "--", *specs) if head else
                                               names("--cached", "--", *specs) + names("--", *specs))
    else:
        found = staged
    return [(top / n).resolve() for n in found]


def file_args(prog: str, args: list[str], ps: bool) -> list[str]:
    """The files a FILE_VERBS command changes, as spelled. ps: PowerShell parameters (-Path x, -Dest x)."""
    if prog == "dd":
        return [a[3:] for a in args if a.startswith("of=")]
    takes = GNU_VALUES.get(prog, set())
    pos, named, flags, i = [], {}, set(), 0
    while i < len(args):
        a = args[i]
        i += 1
        if ps and a.startswith("-") and len(a) > 1:
            low = a.lower()  # PowerShell takes any unambiguous start of a parameter name: -Dest
            hits = [o for o in PS_OPTS if o.startswith(low)]
            full = low if low in PS_OPTS else hits[0] if len(hits) == 1 else None
            if full:
                named.setdefault(full, []).append(args[i] if i < len(args) else "")
                i += 1
            continue  # a switch: -Recurse, -Force
        if a == "--":
            pos += args[i:]
            break
        if a.startswith("--"):
            opt, eq, value = a.partition("=")
            if opt in takes:
                if not eq:
                    value, i = (args[i] if i < len(args) else ""), i + 1
                named.setdefault(opt, []).append(value)
            flags.add(opt)
        elif a.startswith("-") and len(a) > 1:
            for j, ch in enumerate(a[1:], 1):  # -sSLo file, -tdir
                if prog == "sed" and ch == "i":  # -i.before: the rest is a backup suffix
                    flags.add("-i")
                    break
                if "-" + ch in takes:
                    value = a[j + 1:] or (args[i] if i < len(args) else "")
                    i += not a[j + 1:]
                    named.setdefault("-" + ch, []).append(value)
                    break
                flags.add("-" + ch)
        else:
            pos.append(a)
    get = lambda *keys: [v for k in keys for v in named.get(k, []) if v]
    if prog in WEB:  # what is downloaded to
        out = get("-o", "--output", "-O", "--output-document", "-outfile")
        if prog == "wget" and not out or prog == "curl" and "-O" in flags:
            out += get("-P", "--output-dir") or ["."]  # into the folder it runs in
        return out
    if prog == "sed":
        return pos[0 if get("-e", "--expression", "-f", "--file") else 1:] if {"-i", "--in-place"} & flags else []
    dest, sources = get("-t", "--target-directory", "-destination"), get("-path", "-literalpath", "-lp")
    if prog in ("chmod", "chown"):
        return pos[1:]
    if prog in COPY:
        return dest or pos[-1:]
    if prog in MOVE:
        return sources + pos + dest
    if prog in FIRST_ONLY:
        return sources + get("-filepath") or pos[:1]
    return sources + get("-filepath") + dest + pos


def recursive(call: Call) -> bool:
    for a in call.args:
        low = a.lower()
        if low in ("--recursive", "--archive", "/s") or call.prog in PS_STYLE and "-recurse".startswith(low) \
                and len(low) > 1:
            return True
        if call.prog not in PS_STYLE and re.fullmatch(r"-[a-zA-Z]+", a) and (
                "R" in a or call.prog not in ("chmod", "chown") and "r" in a
                or call.prog in ("cp", "rsync") and "a" in a[1:]):
            return True
    return False


def sweeps(call: Call, spelled: list[str]) -> list[str]:
    """What a call may take everything under away from: the folders or globs a move or rename takes, and what a
    recursive delete, chmod or copy names."""
    if call.prog in MOVE | RENAME:
        sources = spelled[:-1] if call.prog in MOVE else spelled[:1]
        return [s for s in sources if re.search(r"[*?\[]", s) or (resolve(s, call.here) or Path("\0")).is_dir()]
    return spelled if call.prog in SWEEPING and recursive(call) else []


def glob_base(spelled: str) -> str:
    """The folder a glob lists (doc/* -> doc, * -> .)."""
    parts = re.split(r"[/\\]", spelled)
    kept = parts[:next((k for k, p in enumerate(parts) if re.search(r"[*?\[]", p)), len(parts))]
    return "/".join(kept) if kept else "."


def shell_effects(data: dict, project: Path):
    """For a shell call: (paths it writes, None for one it names in a way this cannot resolve; those of them it may
    wipe everything under; (text, folder) of commands that write in a way not parsed here; the whole command
    without comments, lowercased). None when the call is no shell call."""
    if data.get("tool_name") not in SHELL_TOOLS:
        return None
    raw = str((data.get("tool_input") or {}).get("command", ""))
    return effects_of(raw, Path(data.get("cwd") or project).resolve(), data.get("tool_name") == "PowerShell")


@functools.lru_cache(maxsize=None)
def effects_of(raw: str, cwd: Path, ps: bool):
    paths, wide, loose = [], [], []
    code, _, bodies, _ = scan(raw, ps)
    whole = "\n".join([code, *(b for found in bodies.values() for b in found)]).replace("\\", "/").lower()
    for call in calls(raw, cwd, ps):
        paths += [resolve(t, call.here) for t in call.redirects]
        if call.prog == "git":
            found, wiped = git_writes(call)
            paths, wide = paths + found, wide + [w for w in wiped if w is not None]
        elif call.prog in FILE_VERBS and not call.fed:
            spelled = [s for s in file_args(call.prog, call.args, call.prog in PS_STYLE) if s.lower() not in NULL_SINKS]
            paths += [resolve(a, call.here) for a in spelled]
            wide += [w for w in (resolve(glob_base(a), call.here) for a in sweeps(call, spelled)) if w is not None]
        elif call.prog in FILE_VERBS:
            loose.append((whole, call.here))  # the files come from elsewhere in the command (find doc | xargs rm)
        elif call.prog not in TEXT_ONLY and LOOSE_WRITE.search(call.bare.lower()):
            loose.append((call.text.replace("\\", "/").lower(), call.here))
    return paths, wide, loose, whole


def marks_for(root: Path, bases: list[Path | None]) -> set[str]:
    """Ways a command may spell this folder: C:/x, /c/x (Git Bash), /mnt/c/x (WSL), ~/x, and relative to each
    folder the command may run in."""
    p = root.as_posix().lower()
    marks = {p}
    if len(p) > 2 and p[1] == ":":
        marks |= {f"/{p[0]}{p[2:]}", f"/mnt/{p[0]}{p[2:]}"}
    home = Path.home().resolve()
    for base in [b for b in bases if b] + [home]:
        try:
            rel = Path(os.path.relpath(root, base)).as_posix().lower()
        except ValueError:  # another drive
            continue
        marks.add("~/" + rel if base == home and not rel.startswith("..") else rel)
    return marks - {"", ".", "~/."}


def in_dir(target: Path, root: Path) -> bool:
    return target == root or root in target.parents


def may_write(effects, root: Path, project: Path, cwd: Path, also: str = "") -> bool:
    """Could this shell call write under root? `also`: a name that counts as naming root (after an unknown cd)."""
    paths, wide, loose, text_all = effects
    if any(p is not None and in_dir(p, root) for p in paths) or any(w in root.parents for w in wide):
        return True
    named = lambda t, bases, bare: any(m in t for m in marks_for(root, bases) | ({also} if also and bare else set()))
    if None in paths and named(text_all, [project, cwd], True):
        return True
    return any(here and in_dir(here, root) or named(t, [project, here], here is None) for t, here in loose)


# ---- the rules ---------------------------------------------------------------------------------------------

def blocked_area(data: dict, project: Path, roles: dict, me: str | None) -> tuple[str, str] | None:
    """(area, owner) of another role's folder this call would write to, else None."""
    owners: dict[str, tuple[str, str]] = {}
    for key, role in roles.items():
        for area in role["owns"]:
            owners.setdefault(area, (key, role["title"]))  # plugin roles load first and win a clash
    others = {area: title for area, (key, title) in owners.items() if key != me}
    target = edit_target(data, project)
    if target:
        return next(((a, t) for a, t in others.items() if in_area(target, a, project)), None)
    effects = shell_effects(data, project)
    if effects is None:
        return None
    text_all = effects[3]
    if "wiki" in others and ("claude-obsidian.py" in text_all and CORE_WRITE.search(text_all)
                             or VAULT_SCRIPTS.search(text_all)):
        return "wiki", others["wiki"]
    cwd = Path(data.get("cwd") or project).resolve()
    return next(((a, t) for a, t in others.items() if may_write(effects, area_root(a, project), project, cwd)), None)


def writes_outside(data: dict, project: Path, areas: list[str]) -> bool:
    """Does this call write anywhere but the given areas?"""
    target = edit_target(data, project)
    if target:
        return not any(in_area(target, a, project) for a in areas)
    effects = shell_effects(data, project)
    if effects is None:
        return False
    paths, _, loose, _ = effects
    if any(p is None or not any(in_area(p, a, project) for a in areas) for p in paths):
        return True
    for written, here in loose:
        # shortcut: an unparsed writer passes when it runs inside, or names, an allowed folder
        allowed = {m for a in areas for m in marks_for(area_root(a, project), [project, here])}
        allowed |= set(TEMP_ALIASES) if "temp" in areas else set()
        if not (here and any(in_area(here, a, project) for a in areas) or any(m in written for m in allowed)):
            return True
    return False


def writes_to(data: dict, project: Path, root: Path) -> bool:
    target = edit_target(data, project)
    if target:
        return in_dir(target, root)
    effects = shell_effects(data, project)
    cwd = Path(data.get("cwd") or project).resolve()
    # a file's own name counts as naming it after an unknown cd; a folder's name ("roles") is too common a word
    return effects is not None and may_write(effects, root, project, cwd, root.name.lower() if root.suffix else "")


def push_sources(args: list[str]) -> list[str]:
    """What a push sends: the source side of each refspec (HEAD when none is given), plus tags."""
    if {"-d", "--delete"} & set(args):
        return []  # deletes remote refs: sends no commits
    tags = ["--tags"] if {"--tags", "--mirror", "--follow-tags"} & set(args) else []
    positional = [a.lstrip("+") for a in args if not a.startswith("-")]
    if {"--all", "--mirror", "--branches"} & set(args) or ":" in positional[1:]:
        return ["--branches", *tags]  # `:` pushes every branch the remote also has
    # shortcut: option values such as `-o <x>` are read as positionals; push those forms from your own terminal
    sources = [s.split(":")[0] for s in positional[1:]] or ["HEAD"]
    return [s for s in sources if s] + tags  # an empty source deletes a remote branch: nothing to check


def ledger_known(rows: list[str]) -> set[str]:
    """Commit hashes of rows whose 상태 is 보고됨 or 배포됨, read from the 상태 and 커밋 columns of the table."""
    known, cols = set(), None
    for row in rows:
        if not row.lstrip().startswith("|"):
            continue
        cells = [c.strip().strip("`*").strip() for c in re.split(r"(?<!\\)\|", row.strip().strip("|"))]
        if "상태" in cells and "커밋" in cells:
            cols = cells.index("상태"), cells.index("커밋")
        elif cols and len(cells) > max(cols) and cells[cols[0]] in ("보고됨", "배포됨"):
            known |= set(HEX.findall(cells[cols[1]].lower()))
    return known


def unreported_commits(raw: str, project: Path, cwd: Path, own: list[str], ps: bool) -> list[str]:
    """Commits a push would send that the ledger does not list as 보고됨/배포됨 and that touch more than the
    pusher's own folders."""
    try:
        rows = (project / LEDGER).read_text("utf-8", errors="replace").splitlines()
    except OSError:
        rows = []
    known = ledger_known(rows)
    baselines = [m.group(1) for row in rows for m in [BASELINE.search(row.lower())] if m]
    missing = []
    for g in git_calls(raw, cwd, ps):
        if g.sub != "push":
            continue
        if g.repo is None:
            missing.append("(확인할 수 없는 push: 알 수 없는 폴더)")
            continue
        top = Path(git_out(g.repo, "rev-parse", "--show-toplevel") or g.repo)
        # a baseline git no longer knows (history rewritten) is dropped rather than failing every push
        skip = [b for b in baselines if git_out(g.repo, "rev-parse", "--verify", "-q", f"{b}^{{commit}}")]
        for src in push_sources(g.args):
            log = git_run(g.repo, "log", "--format=%x01%H %s", "--name-only", src, "--not", "--remotes", *skip)
            if log.returncode:
                missing.append(f"({src} 확인 실패: {log.stderr.strip()[:120]})")
                continue
            for entry in log.stdout.split("\x01")[1:]:
                head, *files = [line for line in entry.splitlines() if line.strip()]
                sha, _, subject = head.partition(" ")
                if any(sha.startswith(h) for h in known):
                    continue
                # only the pusher's own folders (the Creator's ledger, specs, wiki): nothing to report.
                # A merge lists no files here, so it is never skipped.
                if files and all(any(in_area((top / f).resolve(), a, project) for a in own) for f in files):
                    continue
                missing.append(f"{sha[:9]} {subject}")
    return missing


def starts_claude(data: dict, project: Path) -> bool:
    if data.get("tool_name") not in SHELL_TOOLS:
        return False
    raw = str((data.get("tool_input") or {}).get("command", ""))
    found = calls(raw, Path(data.get("cwd") or project).resolve(), data.get("tool_name") == "PowerShell")
    return any(c.prog == "claude" and (not c.args or c.args[0].lower() not in CLAUDE_MANAGE) for c in found)


def user_turn(data: dict, tasks: bool = False) -> bool:
    """Did the user start this turn, or answer a question in it? A message from another window (recorded as meta)
    or a background task's notice does not count. tasks: a notice continues the turn before it (the recruit
    skill's subagents report back that way), so the turn that started the task decides."""
    try:
        entries = transcript.load(data["transcript_path"])
    except (KeyError, OSError, TypeError):
        return False
    starts = [i for i, e in enumerate(entries) if transcript.is_turn_start(e)]
    notice = lambda e: not e.get("isMeta") and transcript.text_of(e).lstrip().startswith("<task-notification")
    while tasks and len(starts) > 1 and notice(entries[starts[-1]]):
        starts.pop()
    if not starts:
        return False
    first = entries[starts[-1]]
    if not first.get("isMeta") and not notice(first):
        return True
    return transcript.answered(entries[starts[-1] + 1:], "AskUserQuestion")


def sync_quietly(project: Path) -> None:
    try:
        sync_agents(project)
    except (OSError, UnicodeError) as e:  # a launch file left stale must not break the session
        print(f"my-agent: .claude/agents 갱신 실패: {e}", file=sys.stderr)


def block(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


def guard(data: dict) -> int:
    project = project_root(data)
    if data.get("tool_name") == "Read":  # hooks.json runs this only for reads under doc/roles
        target = (Path(data.get("cwd") or project) / plain_path(str((data.get("tool_input") or {}).get("file_path") or ""))).resolve()
        tester = str(data.get("agent_type") or "").split(":")[-1] in ("role-sim", "role-grader")
        if tester and in_dir(target, (project / PROJECT_ROLES).resolve()):
            return block("평가 중인 역할은 doc/roles를 읽지 않습니다(평가 케이스와 채점 기준이 있습니다). 필요한 것은 프롬프트에 있습니다.")
        return 0
    roles = load(project)
    event = data.get("hook_event_name")
    if event == "SessionStart":
        key = str(data.get("agent_type") or "")
        if key in roles:
            remember_session(str(data.get("session_id") or ""), key)
        ensure_ledger(project)
        sync_quietly(project)
        return 0
    key = session_role(data, roles)
    me = roles.get(key)
    owns_roles = bool(me) and PROJECT_ROLES.as_posix() in me["owns"]
    if owns_roles and (event == "Stop" or data.get("tool_name") in SHELL_TOOLS):
        sync_quietly(project)  # launch files exist before the role files are committed, and when the turn ends
    if event == "Stop":
        # role files change only in the user's turn, so only then is the owner asked to fix them
        errors = check(project) if owns_roles and user_turn(data, tasks=True) else []
        if errors and data.get("stop_hook_active"):  # asked once already: let the turn end, but say so
            print(json.dumps({"systemMessage": "역할 파일에 문제가 남아 있습니다:\n  " + "\n  ".join(errors)},
                             ensure_ascii=False))
            return 0
        return block("역할 파일에 문제가 있습니다. 고친 뒤 끝내세요:\n  " + "\n  ".join(errors)) if errors else 0
    boss = approver(roles)
    tool = str(data.get("tool_name") or "")
    if tool.startswith("mcp__"):
        if me and not mcp_allowed(me, tool):
            ask = roles[boss]["title"] if boss and boss != key else "사용자"
            return block(f"{me['title']}는 이 MCP 도구({tool})를 쓸 수 없습니다. 쓸 수 있는 MCP: "
                         f"{', '.join(me['mcp']) or '없음'}. 필요하면 {ask}에게 역할 파일 mcp에 추가를 요청하세요.")
        return 0
    if data.get("tool_name") == "AskUserQuestion":
        if key and boss and key != boss:
            return block(f"이 창은 사용자에게 묻지 않습니다(사용자는 {roles[boss]['title']} 창만 봅니다). 질문은 "
                         f"{roles[boss]['title']}에게 SendMessage로 보내고 답을 기다리세요.")
        return 0
    if me and starts_claude(data, project):
        return block("역할 창에서는 Claude 세션을 새로 띄울 수 없습니다(새 세션은 이 역할의 규칙 밖에서 돕니다). "
                     "다른 창이 필요하면 Creator에게 요청하세요.")
    ps = data.get("tool_name") == "PowerShell"
    raw = str((data.get("tool_input") or {}).get("command", "")) if data.get("tool_name") in SHELL_TOOLS else ""
    cwd = Path(data.get("cwd") or project).resolve()
    # the approver acts for the user only when the user is there; its subagents never do
    approving = bool(key) and key == boss
    for_user = lambda: not approving or not data.get("agent_id") and user_turn(data)
    if any(g.sub == "push" for g in git_calls(raw, cwd, ps)):
        if not (me and me["push"]):
            pushers = ", ".join(r["title"] for r in roles.values() if r["push"]) or "아무 역할도"
            return block(f"push는 {pushers}만 할 수 있습니다. push가 필요하면 {pushers}에게 요청하세요.")
        if not for_user():
            return block("push는 사용자가 시작했거나 질문에 답한 턴의 메인 대화에서만 합니다. 다른 창의 메시지는 "
                         "승인이 아닙니다. 커밋 목록을 사용자에게 보여 주고 답을 받은 뒤 push하세요.")
        missing = unreported_commits(raw, project, cwd, me["owns"], ps)
        if missing:
            return block("장부(doc/planning/ledger.md)에 보고됨·배포됨으로 없는 커밋이 있어 push를 막았습니다:\n  "
                         + "\n  ".join(missing[:20]) + "\n사용자에게 이 목록을 보여 주고, 확인받은 커밋마다 장부에 "
                         "행을 추가하세요: 상태 칸 `보고됨`, 커밋 칸에 해시, 비고 '사용자 확인'. 그 뒤 다시 push하세요.")
    # other roles are kept out of doc/planning below
    if approving and writes_to(data, project, (project / PERMISSIONS).resolve()) and not for_user():
        return block("권한 요청의 상태는 사용자가 시작했거나 질문에 답한 턴에서, 메인 대화에서만 바꿀 수 있습니다. "
                     "다른 창의 메시지는 승인이 아닙니다. 사용자에게 묻고 답을 받은 뒤 바꾸세요.")
    # role files set what every window may do: changed only when the user is there, as with permissions.md
    role_files = ((project / PROJECT_ROLES).resolve(), (project / ".claude" / "agents").resolve())
    if (owns_roles and any(writes_to(data, project, d) for d in role_files)
            and (data.get("agent_id") or not user_turn(data, tasks=True))):
        return block("역할 파일(doc/roles, .claude/agents)은 사용자가 시작했거나 질문에 답한 턴에서, 메인 대화에서만 바꿀 수 "
                     "있습니다. 다른 창의 메시지는 승인이 아닙니다. 사용자에게 묻고 답을 받은 뒤 바꾸세요.")
    if not owns_roles and any(writes_to(data, project, f) for f in launch_files(project)):
        owner = next((r["title"] for r in roles.values() if PROJECT_ROLES.as_posix() in r["owns"]), "역할 담당")
        return block(f"역할 실행 파일(.claude/agents)은 훅이 doc/roles에서 만듭니다. 역할을 바꾸려면 {owner}에게 요청하세요.")
    owned = blocked_area(data, project, roles, key)
    if owned:
        area, owner = owned
        return block(f"{label(area)} 쓰기·수정·삭제는 {owner}만 할 수 있습니다. 읽기는 Read/Grep/Glob로 하고, "
                     f"바꿀 내용은 {owner}에게 요청하세요.")
    target = edit_target(data, project)
    # plan mode saves its plan there. shortcut: a custom plansDirectory setting is not followed; add it to writes
    plan_file = target is not None and in_dir(target, CONFIG / "plans")
    if me and me["writes"] is not None and not plan_file and writes_outside(data, project, me["writes"]):
        where = f"{', '.join(map(label, me['writes']))}에만 쓸 수 있습니다" if me["writes"] else "파일을 쓰지 않는 역할입니다"
        return block(f"{me['title']}는 {where}. 그 밖의 파일 수정과 다른 역할 파일이 섞인 커밋은 담당 역할에게 맡기세요.")
    return 0


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")  # Windows defaults to the ANSI code page
    sys.stderr.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")  # the Stop warning is JSON with Korean text
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return block("my-agent 훅이 입력을 읽지 못해 막았습니다.")
    try:
        return guard(data)
    except Exception as e:  # an error must not switch the rules off: block tool calls, let the rest go
        print(f"my-agent 훅 오류({type(e).__name__}: {e})", file=sys.stderr)
        return 2 if data.get("hook_event_name") == "PreToolUse" else 0


if __name__ == "__main__":
    sys.exit(main())
