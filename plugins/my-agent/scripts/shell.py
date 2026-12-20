"""How role-guard.py reads a shell command: the files it writes and the git calls it makes.

Commands are read the way they are usually written: quotes, comments, heredocs, cd, `sh -c`, the files common
commands change, and git commands that throw work away. shortcut: disguised forms ($'git' push, eval, echo ... | sh,
git aliases, Start-Process) and programs that write files themselves (scripts, make, npm) pass; a role that must be
held tightly needs a sandbox.
Self-check: python -I tests/test_shell.py from the repo root.
"""
import functools
import itertools
import os
import re
import subprocess
from pathlib import Path
from typing import NamedTuple

from roles import TEMP

SHELL_TOOLS = ("Bash", "PowerShell", "Monitor")
SEP = re.compile(r"[;&|()\n`]|(?<![^\s;&|()`])[{}](?![^\s;&|()`])")  # sh braces only as words (xargs, find use {})
PS_SEP = re.compile(r"[;&|()\n`{}]")  # PowerShell: every script block runs code
KEYWORDS = {"!", "if", "then", "elif", "else", "while", "until", "do"}  # sh words a command may follow
REDIRECT_OP = re.compile(r"(?<![-=>@])@?>>?@?")  # in the blanked text, & and | inside >&, &>, >| show as @
IN_OP = re.compile(r"<<<|<<-?|<@?")
FOR = re.compile(r"\s*(?:(?:do|then|else)\s+)*for\s+(\w+)\s+in\s+(.*)", re.S)  # sh: for f in a b*
# after these the variable holds something else
REBINDS = re.compile(r"(?<![\w$])(?:read|mapfile|readarray|getopts|unset|let|printf)(?![\w-])")
# find -exec with one of these only reads
READS = "cat|grep|egrep|fgrep|rg|head|tail|wc|ls|file|stat|du|echo|basename|dirname|md5sum|sha256sum|diff|cmp"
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
    r"|new-item|move-item|copy-item)(?=[ \t]+[^\s;&|)`])|\s-delete\b|-(?:exec|ok)(?:dir)?[ \t]+(?!(?:" + READS + r")[ \t])"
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
GIT_TREE = {"switch", "merge", "rebase", "pull", "cherry-pick", "revert", "am", "apply"}  # rewrite the work tree
GIT_WRITES = GIT_TREE | {"add", "rm", "mv", "restore", "checkout", "reset", "clean", "stash", "commit"}
COMMIT_LONG_VALUE = {"--message", "--file", "--reuse-message", "--reedit-message", "--author", "--date", "--template",
                     "--fixup", "--squash", "--cleanup", "--trailer", "--pathspec-from-file"}


def git_run(repo: Path, *args) -> subprocess.CompletedProcess:
    # paths as written (git quotes non-ASCII names otherwise); a git that hangs raises, which blocks the call
    return subprocess.run(["git", "-c", "core.quotePath=false", "-C", str(repo), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=30, stdin=subprocess.DEVNULL)


@functools.lru_cache(maxsize=None)  # one hook call asks git the same things from several checks
def git_out(repo: Path, *args) -> str | None:
    out = git_run(repo, *args)
    return out.stdout.strip() if out.returncode == 0 else None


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


def var_ref(name: str) -> str:
    return rf"\$(?:{name}(?!\w)|\{{{name}\}})"  # $f, ${f}; not $foo, ${f%.md}


def expand(word: str, env: dict[str, str]) -> str:
    """A dequoted word with the loop variables it names filled in: $f, ${f}, $(basename "$f")."""
    for name, value in env.items():
        leaf = re.split(r"[/\\]", value.rstrip("/\\"))[-1]
        word = re.sub(rf"\$\(basename\s+{var_ref(name)}(?:\s+[\w.]+)?\)", lambda m: leaf, word)
        word = re.sub(var_ref(name), lambda m: value, word)
    return word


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
    start, saved, loops = 0, [], {}  # loops: the values a sh `for` variable takes, while this can tell them
    for m in [*(PS_SEP if ps else SEP).finditer(blank), None]:
        end = m.start() if m else len(code)
        for at, sub in subs:  # out="$(git push 2>&1)" pushes; it runs before its command, in the same folder
            if start <= at < end:
                yield from segments(sub, here, ps)
        if blank[start:end].strip():
            part, bpart = code[start:end], blank[start:end]
            loop = None if ps else FOR.fullmatch(bpart)
            if loop:
                words = [part[w.start():w.end()] for w in re.compile(r"\S+").finditer(bpart, loop.start(2))]
                loops.pop(loop.group(1), None)
                if words and not any("$" in w or "`" in w for w in words):
                    loops[loop.group(1)] = [dequote(w, ps) for w in words]
            for name in list(loops):  # f=x, read f: no longer the loop's value
                if re.search(rf"(?<![\w${{]){name}\+?=", bpart) or REBINDS.search(bpart) and re.search(
                        rf"(?<![\w${{]){name}(?!\w)", bpart):
                    del loops[name]
            used = [name for name in loops if re.search(var_ref(name), part)]
            turns = list(itertools.product(*(loops[name] for name in used)))
            # shortcut: over 50 turns the variables stay unread, so what they name is refused as unknown
            for turn in turns if len(turns) <= 50 else [()]:
                after = yield from one_command(part, bpart, here, ps, bodies, dict(zip(used, turn)))
            here = after
        start, sep = (m.end(), m.group()) if m else (end, "")
        if sep == "(":
            saved.append(here)
        elif sep == ")" and saved:
            here = saved.pop()  # shortcut: PowerShell keeps a folder changed inside (...); rare in practice


def one_command(part: str, bpart: str, here: Path | None, ps: bool, bodies: dict, env: dict | None = None):
    """The Calls of one simple command; returns the folder the next command runs in. env: the value each loop
    variable has in this turn of its loop."""
    redirects, raw, bare, filled = [], part, bpart, False

    def value(a: int, b: int) -> str:
        nonlocal filled
        word = dequote(part[a:b], ps)
        if not env or "'" in part[a:b]:  # '$f' is the text $f
            return word
        full = expand(word, env)
        filled = filled or full != word
        return full

    def cut(a: int, b: int) -> None:
        nonlocal raw, bare
        raw, bare = raw[:a] + " " * (b - a) + raw[b:], bare[:a] + " " * (b - a) + bare[b:]

    for r in reversed(list(REDIRECT_OP.finditer(bpart))):
        t = WORD.match(bpart, r.end())
        target = value(t.start(1), t.end(1)) if t else ""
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
    args = [value(w.start(), w.end()) for w in re.finditer(r"\S+", bare)]  # words left in bare are uncut in part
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
        if filled:
            return None  # a different folder each turn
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
