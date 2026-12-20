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
  approver's window has the user. Role windows are opened by the user, or inside herdr by the approver with
  panes.py, which starts nothing but the project's roles. The other roles do not run herdr's commands at all:
  text sent into the approver's pane is recorded as typed by the user.
- In auto mode a call the user approved (permissions.md says 승인) is let through once: no dialog comes back
  there for permission-relay to answer.
A session's subagents follow the session's role. Any error while checking a tool call blocks it. Works the same
in a project without git: the git rules simply never apply.

The rules stop mistakes, not a role that tries to get around them. shell.py reads shell commands the way they are
usually written; what it cannot see passes (its shortcuts are listed there).

SessionStart: remember each role session's id; start the ledger (with a baseline commit in a git project).
PreToolUse: block a forbidden call with exit 2.
  The owner of doc/roles changes role files only in a turn the user started or answered, in the main conversation.
  The recruit skill's role-sim and role-grader may not read doc/roles (hooks.json sends only those reads here).
Stop: the owner of doc/roles must leave the role files valid; the .claude/agents launch files follow them.
Self-check: python -I tests/test_role_guard.py (and test_shell.py) from the repo root.
"""
import json
import re
import sys
from pathlib import Path

import transcript
from approvals import request_id, set_row, state_of
from roles import (CONFIG, PERMISSIONS, PROJECT_ROLES, approver, area_root, check, edit_target, in_area, label,
                   launch_files, load, mcp_allowed, plain_path, project_root, remember_session, session_role,
                   sync_agents)
from shell import (SHELL_TOOLS, TEMP_ALIASES, calls, git_calls, git_out, git_run, in_dir, marks_for, may_write,
                   shell_effects)

# the core writes a vault only through these subcommands; inspect/lint/doctor/retrieve stay open
CORE_WRITE = re.compile(r"\b(apply|recover|checkpoint|migrate|enqueue|claim|complete|fail|prune|adopt|init)\b|\bmode\s+set\b")
VAULT_SCRIPTS = re.compile(r"setup-[\w-]+\.sh|allocate-address\.sh|wiki-lock\.sh")
CLAUDE_MANAGE = {"plugin", "plugins", "mcp", "config", "doctor", "update", "install", "auth", "agents", "--version",
                 "-v", "--help", "-h"}

HERDR = {"hc", "herdr-core", "herdr-app"}  # they start programs in other terminals, and type into them
HERDR_LOOKS = {"ls", "get", "read", "wait", "templates", "schema", "status", "commands", "shot"}  # these only report
# the program, not a folder named after it (~/.claude) or a longer name (claude-code)
LEDGER = Path("doc") / "planning" / "ledger.md"
HEX = re.compile(r"\b[0-9a-f]{7,40}\b")
BASELINE = re.compile(r"기준 커밋:\s*([0-9a-f]{7,40})")
LEDGER_TEMPLATE = """# 작업 장부
{baseline}
| 날짜 | 작업 | 담당 | 명세 경로 | 상태 | 커밋 | 비고 |
|---|---|---|---|---|---|---|
"""
BASELINE_LINE = "\n기준 커밋: {head} (my-agent 설치 시점. 이 커밋과 그 이전 커밋은 push 검사에서 뺀다. 지우지 말 것)\n"


def ensure_ledger(project: Path) -> None:
    """First session: start the ledger. In a git project it records today's HEAD as the baseline, so commits made
    before my-agent was installed never block a push."""
    ledger = project / LEDGER
    if ledger.exists() or project == Path.home().resolve():  # from here on it is the Creator's file
        return
    head = git_out(project, "rev-parse", "--verify", "-q", "--short=9", "HEAD") if (project / ".git").exists() else None
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(LEDGER_TEMPLATE.format(baseline=BASELINE_LINE.format(head=head) if head else ""), "utf-8")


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


def shell_calls(data: dict, project: Path) -> tuple:
    if data.get("tool_name") not in SHELL_TOOLS:
        return ()
    raw = str((data.get("tool_input") or {}).get("command", ""))
    return calls(raw, Path(data.get("cwd") or project).resolve(), data.get("tool_name") == "PowerShell")


def starts_claude(data: dict, project: Path) -> bool:
    """Does this shell call start a Claude session itself? (Through herdr: see herdr_acts.)"""
    return any(c.prog == "claude" and (not c.args or c.args[0].lower() not in CLAUDE_MANAGE)
               for c in shell_calls(data, project))


def herdr_acts(data: dict, project: Path) -> bool:
    """Does this shell call use herdr for more than looking? What herdr starts, types or writes (run, send, keys,
    exec, file write, ...) happens outside these hooks, and text typed into a pane is recorded as the user's."""
    for c in shell_calls(data, project):
        if c.prog in HERDR:
            sub = next((a.lower() for a in c.args if not a.startswith("-")), "")
            if sub not in HERDR_LOOKS and (sub or not c.args):  # flags alone (--help, -V) only print
                return True
    return False


def opens_panes(data: dict, project: Path) -> bool:
    """Does this shell call run panes.py, which opens role windows?"""
    return any(a.replace("\\", "/").lower().endswith("scripts/panes.py") for c in shell_calls(data, project) for a in c.args)


def use_approval(data: dict, project: Path, key: str) -> None:
    """Auto mode: let this call through if the user approved exactly it, once, as permission-relay does where a
    dialog is due."""
    # shortcut: a call that still prompts after this allow (a critical-path rm, an ask rule) uses the approval up
    # without running; the user runs those by hand
    path = project / PERMISSIONS
    rid = request_id(key, str(data.get("tool_name") or ""), data.get("tool_input") or {}, str(data.get("cwd") or ""))
    rows = path.read_text("utf-8", errors="replace").splitlines() if path.is_file() else []
    if state_of(rows, rid) == "승인":
        set_row(path, rows, rid, "사용됨")
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                                 "permissionDecisionReason": f"권한 요청 {rid}: 사용자 승인"}},
                         ensure_ascii=False))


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
    # Claude Code marks another window's message twice (isMeta, origin.kind "peer"): either mark is enough, so a
    # version that drops one does not turn other windows into the user. Older entries carry no origin
    origin = first.get("origin")
    typed = not isinstance(origin, dict) or origin.get("kind") == "human"
    if typed and not first.get("isMeta") and not notice(first):
        return True
    return transcript.answered(entries[starts[-1] + 1:], "AskUserQuestion")


def sync_quietly(project: Path) -> None:
    try:
        sync_agents(project)
    except (OSError, UnicodeError) as e:  # a launch file left stale must not break the session
        print(f"my-agent: .claude/agents 갱신 실패: {e}", file=sys.stderr)


def unread(data: dict, project: Path) -> str:
    """What to add to a refusal when the shell call may only look like a write there: the hook could not read it."""
    effects = shell_effects(data, project)
    if not effects or not (None in effects[0] or effects[2]):
        return ""
    return (" 이 명령이 어디에 쓰는지 훅이 읽지 못해 막았을 수 있습니다: 쓰는 경로에 변수나 $(...)가 있거나, 스크립트 코드·"
            "find -exec처럼 읽지 못하는 쓰기가 있으면, 명령에 이름이 나온 폴더에 쓰는 것으로 봅니다. 쓰는 경로를 그대로 적고, "
            "읽는 명령과 쓰는 명령을 따로 실행하세요. `for f in <경로>; do ... \"$f\"; done`의 `$f`는 읽습니다.")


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
    opener = roles[boss]["title"] if boss else "사용자"
    if me and starts_claude(data, project):
        return block("역할 창에서는 Claude 세션을 새로 띄울 수 없습니다(새 세션은 이 역할의 규칙 밖에서 돕니다). "
                     f"역할 창은 {opener}가 띄웁니다. 다른 창이 필요하면 {opener}에게 요청하세요."
                     if key != boss else
                     "Claude 세션을 직접 띄울 수 없습니다(새 세션은 역할 규칙 밖에서 돕니다). 역할 창은 경계 안내의 "
                     "`역할 창:` 줄에 적힌 방법으로 띄우세요.")
    # a subagent of the approver is no more the user than a role window is: neither touches herdr at all
    if me and (key != boss or data.get("agent_id")) and (
            opens_panes(data, project) or any(c.prog in HERDR for c in shell_calls(data, project))):
        return block(f"역할 창은 herdr 명령(hc, herdr-app)과 창 띄우기를 쓰지 않습니다. 창은 {opener}가 띄웁니다. "
                     f"다른 창이 필요하면 {opener}에게 요청하세요." if key != boss else
                     "서브에이전트는 herdr 명령(hc, herdr-app)과 창 띄우기를 쓰지 않습니다. 필요한 것은 결과에 적어 부른 "
                     "창에 돌려주세요.")
    if me and herdr_acts(data, project):
        return block("herdr로는 보기만 할 수 있습니다(hc ls·get·read·wait, herdr-app ls·status). herdr가 띄우거나 입력하거나 "
                     "쓰는 것은 역할 규칙 밖에서 돌고, pane에 넣은 글자는 사용자 입력으로 기록됩니다. 역할 창은 경계 안내의 "
                     "`역할 창:` 줄에 적힌 방법으로 띄우세요.")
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
                     f"바꿀 내용은 {owner}에게 요청하세요." + unread(data, project))
    target = edit_target(data, project)
    # plan mode saves its plan there. shortcut: a custom plansDirectory setting is not followed; add it to writes
    plan_file = target is not None and in_dir(target, CONFIG / "plans")
    if me and me["writes"] is not None and not plan_file and writes_outside(data, project, me["writes"]):
        where = f"{', '.join(map(label, me['writes']))}에만 쓸 수 있습니다" if me["writes"] else "파일을 쓰지 않는 역할입니다"
        return block(f"{me['title']}는 {where}. 그 밖의 파일 수정과 다른 역할 파일이 섞인 커밋은 담당 역할에게 맡기세요."
                     + unread(data, project))
    if me and boss and key != boss and data.get("permission_mode") == "auto":
        use_approval(data, project, key)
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
