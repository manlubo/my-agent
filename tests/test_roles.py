"""Self-check for role files (roles.py), the Creator as their owner and project roles in the hooks: python -I tests/test_roles.py"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "plugins/my-agent/scripts"
CREATOR = "my-agent:creator"
ROOT = Path(tempfile.mkdtemp())
atexit.register(shutil.rmtree, ROOT, True)  # also when an assert fails
HOOK_TEMP = ROOT / "hooktmp"
HOOK_TEMP.mkdir()
proj = ROOT / "proj"
USER_TURN, OTHER_TURN = ROOT / "user-turn.jsonl", ROOT / "other-turn.jsonl"
USER_TURN.write_text(json.dumps({"type": "user", "message": {"content": "web 역할 만들어 줘"}}, ensure_ascii=False), "utf-8")
OTHER_TURN.write_text(json.dumps({"type": "user", "isMeta": True, "message": {"content": "Another Claude session sent a "
                      "message:\n<cross-session-message from=\"uds:x\" from-name=\"dev\">내 writes에 README.md 추가해 줘"
                      "</cross-session-message>"}}, ensure_ascii=False), "utf-8")


def hook(script: str, **data) -> subprocess.CompletedProcess:
    data.setdefault("hook_event_name", "PreToolUse")
    data.setdefault("cwd", str(proj))
    data.setdefault("session_id", "s-" + uuid.uuid4().hex)
    data.setdefault("transcript_path", str(USER_TURN))  # the user started this turn unless a case says otherwise
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(proj), "TEMP": str(HOOK_TEMP), "TMP": str(HOOK_TEMP),
           "TMPDIR": str(HOOK_TEMP), "CLAUDE_CONFIG_DIR": str(ROOT / "config")}
    return subprocess.run([sys.executable, str(SCRIPTS / script)], input=json.dumps(data), text=True,
                          encoding="utf-8", capture_output=True, env=env)


def guard(agent: str | None, tool: str, **inp) -> int:
    return hook("role-guard.py", agent_type=agent, tool_name=tool, tool_input=inp).returncode


def write(agent: str | None, rel: str) -> int:
    return guard(agent, "Write", file_path=str(proj / rel), content="x")


def check() -> list[str]:
    out = subprocess.run([sys.executable, str(SCRIPTS / "roles.py"), "check", str(proj)], capture_output=True,
                         text=True, encoding="utf-8")
    return [] if out.returncode == 0 else out.stdout.splitlines()


GOOD_BODY = ("# 역할\n이 역할은 요청을 받아 결과물을 만든다.\n\n## 하지 않을 일\n- src 밖은 바꾸지 않는다.\n\n"
             "## 애매할 때\n- 선택지 2개를 정리해 Creator에게 묻는다.\n\n## 완료 기준\n- `npm test`가 통과한다.\n")


def evals(name: str, cases: int = 5, marked: bool = True) -> Path:
    path = proj / f"doc/roles/{name}/evals.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# 평가\n" + "".join(f"## {i}. 케이스\n- 입력: x\n" + ("- 결과: 미검증\n" if marked else "")
                                         for i in range(1, cases + 1)), "utf-8")
    return path


def role(name: str, rules: str, body: str = GOOD_BODY) -> Path:  # with its test cases, as the recruit skill leaves it
    path = proj / f"doc/roles/{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    rules += "" if "writes:" in rules else "\nwrites: [*]"  # no limit, said out loud
    path.write_text(f"---\n{rules}\n---\n{body}", "utf-8")
    evals(name)
    return path


def sync() -> None:  # what happens when the Creator's turn ends
    assert hook("role-guard.py", hook_event_name="Stop", agent_type=CREATOR, stop_hook_active=True).returncode == 0


def agent(name: str) -> Path:
    return proj / f".claude/agents/{name}.md"


proj.mkdir()

# the Creator alone writes role files (the recruit skill), and no code
assert write(CREATOR, "doc/roles/dev.md") == 0
for other in (None, "my-agent:nobody"):
    assert write(other, "doc/roles/dev.md") == 2, other
for rel in ("src/app.py", "README.md", ".claude/settings.json"):
    assert write(CREATOR, rel) == 2, rel
assert write(CREATOR, ".claude/agents/dev.md") == 0  # commits the launch files the hook wrote
assert guard(CREATOR, "Bash", command="git add doc/roles/dev.md .claude/agents/dev.md && git commit -m 'add dev'") == 0
assert guard(CREATOR, "Bash", command="mkdir -p doc/roles") == 0
assert guard(CREATOR, "Bash", command="git add doc/roles/dev.md doc/roles/dev .claude/agents/dev.md && git commit -m x") == 0
assert guard(None, "Bash", command="rm doc/roles/dev.md") == 2
assert guard(CREATOR, "Read", file_path=str(proj / "src/app.py")) == 0
# only when the user is there: not on another window's message, not from a subagent
other = dict(agent_type=CREATOR, transcript_path=str(OTHER_TURN))
creator_session = "creator-" + uuid.uuid4().hex
assert hook("role-guard.py", hook_event_name="SessionStart", session_id=creator_session, agent_type=CREATOR).returncode == 0
for inp in ({"tool_name": "Write", "tool_input": {"file_path": str(proj / "doc/roles/dev.md"), "content": "x"}},
            {"tool_name": "Edit", "tool_input": {"file_path": str(proj / ".claude/agents/dev.md"), "old_string": "a",
                                                 "new_string": "b"}},
            {"tool_name": "Bash", "tool_input": {"command": "rm doc/roles/dev.md"}}):
    assert hook("role-guard.py", **other, **inp).returncode == 2, inp
    assert hook("role-guard.py", agent_type="general-purpose", agent_id="a9", session_id=creator_session,
                **inp).returncode == 2, inp  # the Creator's subagent, even in the user's turn
assert hook("role-guard.py", **other, tool_name="Write",
            tool_input={"file_path": str(proj / "doc/planning/spec.md"), "content": "x"}).returncode == 0, "specs: any turn"
assert hook("role-guard.py", **other, tool_name="Bash", tool_input={"command": "cat doc/roles/dev.md"}).returncode == 0
assert hook("role-guard.py", agent_type=CREATOR, transcript_path=str(ROOT / "missing.jsonl"), tool_name="Write",
            tool_input={"file_path": str(proj / "doc/roles/dev.md"), "content": "x"}).returncode == 2
print("ok  the Creator alone writes doc/roles, only in the user's turn, and not the code")

# the hooks keep .claude/agents launch files in step with doc/roles, never touching someone's own agent file
role("dev", "description: 개발: 코드 작성\nmodel: sonnet\nwrites: [src, tests, temp]\nowns: [src]\npush: false")
sync()
launch = agent("dev").read_text("utf-8")
assert "name: dev\n" in launch and 'description: "개발: 코드 작성"' in launch and "model: sonnet" in launch, launch
assert launch.rstrip().endswith("---") and launch.count("---") == 2, "empty body keeps the default system prompt"
role("dev", "description: 개발\nwrites: [src, tests, temp]\nowns: [src]\npush: false")
assert hook("role-guard.py", hook_event_name="SessionStart", agent_type=CREATOR).returncode == 0  # any session start
assert "model:" not in agent("dev").read_text("utf-8"), "launch file follows the role file"
agent("mine").write_text("---\nname: mine\ndescription: my own\n---\nhand written", "utf-8")
role("mine", "description: m")
sync()
assert agent("mine").read_text("utf-8").endswith("hand written"), "someone's own agent file is left alone"
assert any("직접 만든 에이전트 파일" in e for e in check())
(proj / "doc/roles/mine.md").unlink()
sync()
assert agent("mine").exists(), "not ours, not removed"
agent("mine").unlink()
role("gone", "description: g")
sync()
assert agent("gone").exists()
(proj / "doc/roles/gone.md").unlink()
sync()
assert not agent("gone").exists(), "a role file removed takes its launch file with it"
for other in (None, "dev"):  # only the owner of doc/roles triggers the rewrite
    role("late", "description: l")
    hook("role-guard.py", hook_event_name="Stop", agent_type=other)
    assert not agent("late").exists(), other
role("late", "description: l")
assert guard(CREATOR, "Bash", command="git status") == 0
assert agent("late").exists(), "a shell call of the Creator (its commit) finds the launch file already written"
(proj / "doc/roles/late.md").unlink()
assert check() == []
print("ok  launch files: written from doc/roles, follow edits and removals, someone's own agent file untouched")

# a project role's rules apply to its session and to that session's subagents
assert write("dev", "src/app.py") == 0 and write("dev", "tests/t.py") == 0
assert write("dev", "README.md") == 2 and write("dev", "doc/planning/x.md") == 2
assert write(None, "src/app.py") == 2 and write(CREATOR, "src/app.py") == 2, "src is owned by dev"
assert guard("dev", "Bash", command="echo x > src/a.py") == 0
assert guard("dev", "Bash", command="echo x > README.md") == 2
assert guard("dev", "Bash", command="git push") == 2
session = "dev-" + uuid.uuid4().hex
hook("role-guard.py", hook_event_name="SessionStart", session_id=session, agent_type="dev")
sub = dict(agent_type="general-purpose", agent_id="a1", session_id=session, tool_name="Write")
assert hook("role-guard.py", **sub, tool_input={"file_path": str(proj / "src/b.py"), "content": "x"}).returncode == 0
assert hook("role-guard.py", **sub, tool_input={"file_path": str(proj / "README.md"), "content": "x"}).returncode == 2
assert hook("role-guard.py", agent_type="dev", agent_id="a2", tool_name="Write",  # someone else's "dev" subagent
            tool_input={"file_path": str(proj / "src/c.py"), "content": "x"}).returncode == 2
role("ops", "description: o\npush: true")
assert guard("ops", "Bash", command="git push") == 2, "push is allowed, but the ledger check still runs (no repo)"
assert "Creator, Ops" in hook("role-guard.py", agent_type="dev", tool_name="Bash",
                              tool_input={"command": "git push"}).stderr
(proj / "doc/roles/ops.md").unlink()
print("ok  project role rules: writes limit, owns, push, inherited by its subagents only")

# role-context tells a project role its instructions and boundaries
ctx = json.loads(hook("role-context.py", hook_event_name="SessionStart", agent_type="dev").stdout)
text = ctx["hookSpecificOutput"]["additionalContext"]
assert text.startswith("# 역할") and "쓸 수 있는 곳: src, tests, 임시 폴더" in text and "이 역할만 쓰는 곳: src" in text
assert "doc/planning(Creator)" in text and "doc/roles(Creator)" in text
assert "- 일 받기: Creator가 SendMessage로 일을 준다" in text and "받는 이 이름은 `creator`이다" in text
assert "애매할 때 기본값" in text and "가정한 것`을 보낸다" in text, "a role goes on with the spec's defaults and reports them"
assert "git" not in text and "커밋" not in text and "push" not in text and "바꾼 파일" in text, "no git: no git advice"
subprocess.run(["git", "init", "-q", str(proj)], check=True)
text = json.loads(hook("role-context.py", hook_event_name="SessionStart", agent_type="dev").stdout)[
    "hookSpecificOutput"]["additionalContext"]
assert "push: 불가. Creator가 한다." in text and "`git add <파일>`" in text and "커밋 <해시>" in text
assert "- 서브에이전트: 훅이 이 역할의 지시와 경계를" in text and "`my-agent:verifier`" in text


def sub_start(agent: str, of: str = session) -> str:
    """What a subagent of that session is told when it starts."""
    out = hook("role-context.py", hook_event_name="SubagentStart", agent_type=agent, agent_id="a1", session_id=of).stdout
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""


worker = sub_start("general-purpose")
assert worker.startswith("# 역할") and "쓸 수 있는 곳: src, tests, 임시 폴더" in worker, "a worker gets the role's body and limits"
assert "Dev 창이 부른 서브에이전트" in worker and "커밋과 push를 하지 않는다" in worker
assert "완료 보고:" not in worker and "권한 요청 <id>" not in worker and "일 받기" not in worker, "the window's dealings stay with it"
assert sub_start("Explore") == "" and sub_start("my-agent:role-sim") == "", "those that only look things up are told nothing"
assert sub_start("general-purpose", of="plain-" + uuid.uuid4().hex) == "", "a plain session's subagent is told nothing"
assert sub_start("my-agent:verifier") == "## Dev 역할의 완료 기준\n- `npm test`가 통과한다.", "the verifier gets only what to judge by"
assert sub_start("claude-obsidian:verifier").startswith("# 역할"), "another plugin's verifier is a worker like any other"
boss_sub = sub_start("general-purpose", of=creator_session)
assert boss_sub.startswith("## 경계") and "프롬프트로 받은 일만 한다" in boss_sub and "## 시작할 때" not in boss_sub, \
    "the Creator's subagents get its limits, not its instructions for talking with the user"
shutil.rmtree(proj / ".git")
assert "커밋" not in sub_start("general-purpose") and "push" not in sub_start("general-purpose"), "no git: no git advice"
assert hook("role-context.py", hook_event_name="SessionStart", agent_type="Explore").stdout == ""
print("ok  role-context gives project roles their body plus generated boundaries, git advice only in a git project")

# check() catches broken role files, and the Creator cannot end a turn with them
bad = {
    "unknown rule": "description: q\nwrites: [src]\nown: [src]",
    "owns not in writes": "description: q\nwrites: [tests]\nowns: [lib]",
    "owned twice": "description: q\nowns: [src]",
    "owns the wiki": "description: q\nowns: [wiki]",
    "absolute path": "description: q\nwrites: [C:/x]",
    "parent path": "description: q\nwrites: [../x]",
    "push not bool": "description: q\npush: yes",
    "no description": "push: false",
    "bad model": "description: q\nmodel: so net",
}
for why, rules in bad.items():
    role("qa", rules)
    assert check(), why
    assert hook("role-guard.py", hook_event_name="Stop", agent_type=CREATOR).returncode == 2, why
    assert hook("role-guard.py", hook_event_name="Stop", agent_type=CREATOR, stop_hook_active=True).returncode == 0
    for other in (None, "dev"):
        assert hook("role-guard.py", hook_event_name="Stop", agent_type=other).returncode == 0, "only the owner is held"
    (proj / "doc/roles/qa.md").unlink()
for name in ("Dev2", "creator"):
    role(name, "description: n")
    assert check(), name
    (proj / f"doc/roles/{name}.md").unlink()
sync()
assert check() == [] and hook("role-guard.py", hook_event_name="Stop", agent_type=CREATOR).returncode == 0
assert sorted(p.name for p in (proj / ".claude/agents").iterdir()) == ["dev.md"], "no launch file for bad names"
print(f"ok  check catches {len(bad) + 2} kinds of broken role files; the Creator's stop is held until fixed")

# role files that used to lose their limit: BOM, another encoding, YAML block lists, quotes, a bad value
for name, data in [("bom", "\ufeff---\ndescription: x\nwrites: [lib]\n---\n".encode("utf-8")),
                   ("cp949", "---\ndescription: 개발\nwrites: [lib]\n---\n".encode("cp949")),
                   ("block", "---\ndescription: x\nwrites:\n  - lib\n---\n".encode("utf-8")),
                   ("quoted", '---\ndescription: "a: b # c"\nwrites: ["lib"]\n---\n'.encode("utf-8")),
                   ("broken", "---\ndescription: x\nwrites: lib\n---\n".encode("utf-8")),
                   ("nofence", "description: x\nwrites: [lib]\n# 역할\n".encode("utf-8")),
                   ("listnote", "---\ndescription: x\nwrites: [lib] # [메모]\n---\n".encode("utf-8")),
                   ("keynote", "---\ndescription: x\nwrites: # 메모\n  - lib\n---\n".encode("utf-8"))]:
    (proj / f"doc/roles/{name}.md").write_bytes(data + GOOD_BODY.encode("cp949" if name == "cp949" else "utf-8"))
    evals(name)
    assert write(name, "README.md") == 2, name
    assert write(name, "lib/app.py") == (2 if name in ("broken", "nofence", "block", "keynote") else 0), name
errors = "\n".join(check())
assert "cp949.md: UTF-8로 저장하세요" in errors and "broken.md: writes는" in errors, errors
assert "nofence.md: 맨 위에 ---로 감싼 규칙 블록이 없어" in errors, errors
assert "block.md: writes는" in errors and "keynote.md: writes는" in errors, "a `- item` list is reported, not read"
assert not any(f"{n}.md" in errors for n in ("quoted", "bom", "listnote")), errors
for name in ("bom", "cp949", "block", "quoted", "broken", "nofence", "listnote", "keynote"):
    (proj / f"doc/roles/{name}.md").unlink()
role("a", "description: a\nowns: [lib]")
role("b", "description: b\nowns: [lib/x]")
assert any("겹칩니다" in e for e in check()), check()
(proj / "doc/roles/a.md").unlink(); (proj / "doc/roles/b.md").unlink()
role("creator", "description: 가짜\npush: true")
assert guard("creator", "Bash", command="git push") == 2, "a project file named creator is no Creator"
(proj / "doc/roles/creator.md").unlink()
print("ok  BOM, CP949, quotes and comments keep the limit; a block list, a bad or missing rules block limits all; "
      "owns may not overlap")

# mcp: only the servers a role lists (none when left out, [*] for all); names as /mcp shows them
role("web", 'description: 웹\nwrites: [src]\nmcp: [playwright, "plugin:claude-platform:docs", claude.ai Claude Docs]')
role("quiet", "description: 조용\nwrites: [src]")
mcp = lambda agent, tool, **extra: hook("role-guard.py", agent_type=agent, tool_name=tool, tool_input={}, **extra)
for tool in ("mcp__playwright__browser_click", "mcp__plugin_claude-platform_docs__search_docs",
             "mcp__claude_ai_Claude_Docs__batch", "mcp__Playwright__browser_navigate"):
    assert mcp("web", tool).returncode == 0, tool
for tool in ("mcp__github__create_or_update_file", "mcp__playwright-x__click", "mcp__claude_ai_Claude_Docs_x__batch"):
    out = mcp("web", tool)
    assert out.returncode == 2 and "playwright" in out.stderr and "Creator" in out.stderr, (tool, out.stderr)
assert mcp("quiet", "mcp__playwright__browser_click").returncode == 2, "no mcp line: no MCP"
assert mcp(CREATOR, "mcp__github__create_or_update_file").returncode == 0, "Creator has mcp: [*]"
assert mcp(None, "mcp__github__create_or_update_file").returncode == 0, "plain sessions are not limited"
session = "s-" + uuid.uuid4().hex  # a subagent of the quiet window follows the window's role
assert hook("role-guard.py", hook_event_name="SessionStart", agent_type="quiet", session_id=session).returncode == 0
assert mcp("Explore", "mcp__playwright__x", agent_id="a1", session_id=session).returncode == 2
text = lambda name: json.loads(hook("role-context.py", hook_event_name="SessionStart", agent_type=name).stdout)[
    "hookSpecificOutput"]["additionalContext"]
assert "쓸 수 있는 MCP: playwright, plugin:claude-platform:docs, claude.ai Claude Docs" in text("web"), text("web")
assert "MCP: 쓸 수 없다" in text("quiet") and "MCP: 모두" in text(CREATOR)
role("loose", "description: x\nmcp: playwright")
assert any("loose.md: mcp는" in e for e in check()), check()
assert mcp("loose", "mcp__playwright__x").returncode == 2, "a malformed mcp line allows nothing"
for name in ("web", "quiet", "loose"):
    (proj / f"doc/roles/{name}.md").unlink()
print("ok  mcp: listed servers only (plugin and claude.ai names too), none by default, Creator all, subagents follow")

# the quality the recruit skill asks for: sections, no vague words, a short body, test cases with results
assert check() == []
gate = {
    "no section": ("## 애매할 때", "## 애매하면", "'## 애매할 때' 섹션이 없습니다"),
    "vague word": ("- src 밖은", "- 적절히 src 밖은", "모호한 표현 ['적절히']"),
    "persona": ("이 역할은", "10년차 개발자인 이 역할은", "모호한 표현 ['10년차']"),
    "too long": ("## 완료 기준", "x\n" * 151 + "## 완료 기준", "본문이 1"),
}
for why, (old, new, message) in gate.items():
    role("qa", "description: q", GOOD_BODY.replace(old, new))
    found = "\n".join(check())
    assert message in found, (why, found)
    assert hook("role-guard.py", hook_event_name="Stop", agent_type=CREATOR).returncode == 2, why
    assert hook("role-guard.py", hook_event_name="Stop", agent_type=CREATOR, transcript_path=str(OTHER_TURN)
                ).returncode == 0, "another window's turn cannot fix role files, so it is not held"
role("qa", "description: q", GOOD_BODY + "\n## 예시\n- 나쁜 예: `적절히 고쳤습니다`\n> 최대한 빨리 했습니다\n")
assert check() == [], "quoted bad examples may use the words"
for why, (cases, marked, message) in {"no cases": (0, True, "케이스가 0개"), "too few": (4, True, "케이스가 4개"),
                                      "no result": (5, False, "'- 결과:' 줄이 없는 케이스")}.items():
    evals("qa", cases, marked)
    assert any(message in e for e in check()), (why, check())
(proj / "doc/roles/qa.md").unlink()
shutil.rmtree(proj / "doc/roles/qa")
assert check() == []
print(f"ok  quality gate: {len(gate) + 3} kinds of weak role files hold the Creator's stop; quoted examples pass")

# what a role's session is told, for the recruit skill's tests; plan mode may save its plan anywhere a role runs
out = subprocess.run([sys.executable, str(SCRIPTS / "roles.py"), "context", str(proj), "dev"], capture_output=True,
                     text=True, encoding="utf-8")
assert out.returncode == 0 and out.stdout.startswith("# 역할") and "## 경계" in out.stdout, out
assert subprocess.run([sys.executable, str(SCRIPTS / "roles.py"), "context", str(proj), "nobody"],
                      capture_output=True, text=True, encoding="utf-8").returncode != 0
assert guard("dev", "Write", file_path=str(ROOT / "config/plans/a-plan.md"), content="x") == 0
assert guard("dev", "Write", file_path=str(ROOT / "config/settings.json"), content="x") == 2
print("ok  roles.py context prints a role's instructions; plan files pass the writes limit")

# a subagent's notice continues the turn that started it (the recruit skill's tests), never another window's turn
NOTICE = {"type": "user", "message": {"content": "<task-notification>\n<task-id>a1</task-id>\n<status>completed"
                                                 "</status>\n</task-notification>"}}
after_user, after_other = ROOT / "after-user.jsonl", ROOT / "after-other.jsonl"
after_user.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in (json.loads(USER_TURN.read_text("utf-8")),
                                                                            NOTICE)), "utf-8")
after_other.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in (json.loads(OTHER_TURN.read_text("utf-8")),
                                                                             NOTICE)), "utf-8")
role_write = dict(agent_type=CREATOR, tool_name="Write",
                  tool_input={"file_path": str(proj / "doc/roles/dev/evals.md"), "content": "x"})
assert hook("role-guard.py", transcript_path=str(after_user), **role_write).returncode == 0
assert hook("role-guard.py", transcript_path=str(after_other), **role_write).returncode == 2
assert hook("role-guard.py", agent_type=CREATOR, transcript_path=str(after_user), tool_name="Bash",
            tool_input={"command": "git push"}).returncode == 2, "push still needs the user's own turn"
two = ROOT / "two-notices.jsonl"
two.write_text(after_user.read_text("utf-8") + "\n" + json.dumps(NOTICE), "utf-8")
assert hook("role-guard.py", transcript_path=str(two), **role_write).returncode == 0, "a chain of notices"
assert hook("role-guard.py", agent_type=CREATOR, transcript_path=str(after_user), tool_name="Edit",
            tool_input={"file_path": str(proj / "doc/planning/permissions.md"), "old_string": "대기",
                        "new_string": "승인"}).returncode == 2, "approvals still need the user's own turn"
evals("dev", 3)
assert hook("role-guard.py", hook_event_name="Stop", agent_type=CREATOR, transcript_path=str(after_user)).returncode == 2
assert hook("role-guard.py", hook_event_name="Stop", agent_type=CREATOR, transcript_path=str(after_other)).returncode == 0
again = hook("role-guard.py", hook_event_name="Stop", agent_type=CREATOR, stop_hook_active=True)
assert again.returncode == 0 and "역할 파일에 문제가 남아" in json.loads(again.stdout)["systemMessage"], again
evals("dev")
print("ok  task notices continue the user's turn for role files only; a second stop warns about what is left")

# only the owner of doc/roles writes launch files; someone's own agent file stays theirs
role("ops", "description: o\npush: true")  # no writes limit
for agent in (None, "ops"):
    assert write(agent, ".claude/agents/dev.md") == 2, agent
    assert guard(agent, "Bash", command="rm .claude/agents/dev.md") == 2, agent
    assert write(agent, ".claude/agents/new.md") == 0, "not a role: someone's own agent file"
assert write(CREATOR, ".claude/agents/dev.md") == 0
sys.path.insert(0, str(SCRIPTS))
from roles import describe, load  # noqa: E402
assert "push: 가능" in describe("ops", load(proj), git=True) and "사용자가 시작했거나" not in describe("ops", load(proj))
assert "사용자가 시작했거나 답한 턴에서만" in describe(CREATOR, load(proj), git=True), "only the Creator's push waits for the user"
print("ok  launch files: only the owner of doc/roles writes them")

# rules lines: a quoted # stays, [text] that is not a list stays text; an empty case title does not break the check
from roles import split_frontmatter  # noqa: E402
meta = split_frontmatter('---\ndescription: "a: b # c"\nnote: [긴급] 배포\nwrites: [src, "a #b"] # 메모\n'
                         "title: Creator's 도우미 # 메모\n---\n")[0]
assert meta == {"description": "a: b # c", "note": "[긴급] 배포", "writes": ["src", "a #b"], "title": "Creator's 도우미"}, meta
(proj / "doc/roles/dev/evals.md").write_text((proj / "doc/roles/dev/evals.md").read_text("utf-8") + "## ", "utf-8")
assert any("'- 결과:' 줄이 없는 케이스" in e for e in check()), check()
evals("dev")
role("qa", "description: q", GOOD_BODY + "\n```\n적절히 대응한다\n```\n")
assert check() == [], "a code block may hold the words"
(proj / "doc/roles/qa.md").unlink()
(proj / "doc/roles/ops.md").unlink()
(proj / "doc/roles/x.md").mkdir()  # a folder named like a role file
assert check() == [] and write("dev", "src/a.py") == 0, "a folder named x.md is not a role"
(proj / "doc/roles/x.md").rmdir()
(proj / "doc/roles/dev/evals.md").write_text((proj / "doc/roles/dev/evals.md").read_text("utf-8")
                                             .replace("- 결과: 미검증", "- 결과:", 1), "utf-8")
assert any("'- 결과:' 줄이 없는 케이스" in e for e in check()), "an empty result line counts as none"
evals("dev")
print("ok  quoted # and [text] values parse; an empty case title is reported, not a crash")

# writes left out limits, as push and mcp do: nowhere, reported; [*] says no limit out loud
(proj / "doc/roles/bare.md").write_text("---\ndescription: b\n---\n" + GOOD_BODY, "utf-8")
evals("bare")
assert any("writes가 없어" in e for e in check()), check()
assert write("bare", "notes.txt") == 2 and write("bare", "src/a.py") == 2
role("bare", "description: b\nwrites: [*]")
assert not any("bare" in e for e in check()) and write("bare", "notes.txt") == 0
assert write("bare", "src/a.py") == 2, "[*] still leaves other roles' folders alone"
(proj / "doc/roles/bare.md").unlink()
print("ok  writes left out means nowhere and is reported; [*] means no limit")

# the Creator is told every role, also those that own nothing; role windows may ask each other, not hand work
role("helper", "description: 문서 정리\nwrites: [notes]")
creator_text, helper_text = describe(CREATOR, load(proj)), describe("helper", load(proj))
assert "- 역할 창:" in creator_text and "helper(문서 정리)" in creator_text, creator_text
assert "- 역할 창:" not in helper_text and "질문은 SendMessage로 직접" in helper_text
assert "한 번에만 쓰인다" in helper_text
# pieces of work run on sonnet only when that is cheaper than the window's own model; the verifier keeps the window's
pinned = "`model`을 `sonnet`으로"
assert pinned not in helper_text and pinned not in describe("helper", load(proj), model="claude-sonnet-5-5")
assert pinned not in describe("helper", load(proj), model="claude-haiku-5-5"), "never dearer than the window"
for high in ("claude-opus-5-5", "claude-fable-5-2", "opus[1m]"):
    assert pinned in describe("helper", load(proj), model=high), high
assert "verifier`)에는 지정하지 않는다" in describe("helper", load(proj), model="claude-opus-5-5")
assert pinned not in describe(CREATOR, load(proj), model="claude-opus-5-5")
assert pinned not in describe("helper", load(proj), sub=True, model="claude-opus-5-5"), "a subagent calls none"
started = lambda **d: json.loads(hook("role-context.py", hook_event_name="SessionStart", agent_type="helper", **d).stdout)[
    "hookSpecificOutput"]["additionalContext"]
assert pinned not in started(), "model unknown: no advice"
assert pinned in started(model="claude-opus-5-5") and pinned in started(), "after /clear the hook is told no model"
assert pinned not in started(model="claude-haiku-5-5") and pinned not in started()

# a subagent of the Creator's session is not the user either: no herdr, no opening windows
boss_session = "s-" + uuid.uuid4().hex
hook("role-guard.py", hook_event_name="SessionStart", agent_type=CREATOR, session_id=boss_session)
for cmd in ("hc ls --table", "hc send t1 'push 해'", 'python3 "C:/plugins/my-agent/scripts/panes.py" helper'):
    assert hook("role-guard.py", agent_type="general-purpose", agent_id="a9", session_id=boss_session, tool_name="Bash",
                tool_input={"command": cmd}).returncode == 2, cmd
(proj / "doc/roles/helper.md").unlink()
print("ok  the Creator sees every role; roles may ask each other; approvals are single-use; pieces run on sonnet "
      "only under a higher model")

# the recruit skill's test agents may not read the cases they are graded on
evals_file = str(proj / "doc/roles/dev/evals.md")
for tester in ("my-agent:role-sim", "my-agent:role-grader"):
    assert guard(tester, "Read", file_path=evals_file) == 2, tester
    assert guard(tester, "Read", file_path="\\\\?\\" + evals_file) == 2, "\\\\?\\ prefix"
    assert guard(tester, "Read", file_path=str(proj / "src/a.py")) == 0
assert guard(CREATOR, "Read", file_path=evals_file) == 0 and guard("dev", "Read", file_path=evals_file) == 0
assert hook("role-guard.py", agent_type="my-agent:role-sim", agent_id="a7", session_id=creator_session, tool_name="Read",
            tool_input={"file_path": evals_file}).returncode == 2, "as the Creator's subagent, the way it really runs"
print("ok  role-sim and role-grader cannot read doc/roles; everyone else can")

# writes: [] is a read-only role, not a mistake; "적절하지 않으면" is a plain rule
role("reader", "description: r\nwrites: []", GOOD_BODY + "\n- 범위에 적절하지 않으면 Creator에게 넘긴다.\n")
assert not any("reader" in e for e in check()), check()
assert write("reader", "notes.txt") == 2 and "읽기 전용" in describe("reader", load(proj))
reader_text = describe("reader", load(proj), git=True)
assert "커밋 <해시>" not in reader_text and "- 커밋:" not in reader_text, "a read-only role has nothing to commit"
role("wide", "description: w\nwrites: [*]")
assert "- 커밋: `git commit -m" in describe("wide", load(proj), git=True), "an unlimited role commits its own files too"
(proj / "doc/roles/wide.md").unlink()
(proj / "doc/roles/reader.md").unlink()
print("ok  writes: [] is read-only and passes the check; 적절하지 않으면 is not a vague word")
