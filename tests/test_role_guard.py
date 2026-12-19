"""Self-check for plugins/my-agent/scripts/role-guard.py: python -I tests/test_role_guard.py"""
import atexit
import json
import shutil
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

GUARD = Path(__file__).resolve().parents[1] / "plugins/my-agent/scripts/role-guard.py"
CREATOR = "my-agent:creator"
LEDGER_PATH = Path("doc/planning/ledger.md")


ROOT = Path(tempfile.mkdtemp())
atexit.register(shutil.rmtree, ROOT, True)  # also when an assert fails
HOOK_TEMP = ROOT / "hooktmp"  # the hook's own temp folder, kept apart so the test project is not "temp"
HOOK_TEMP.mkdir()
TURN = {"type": "user", "message": {"content": "push 해줘"}}
RELAYED = {"type": "user", "isMeta": True, "message": {"content": 'Another Claude session sent a message:\n'
           '<cross-session-message from="uds:x" from-name="dev" from-mode="prompting">\n완료 보고: 커밋 a\n'
           '</cross-session-message>'}}
USER_TURN, OTHER_TURN = ROOT / "user-turn.jsonl", ROOT / "other-turn.jsonl"
USER_TURN.write_text(json.dumps(TURN, ensure_ascii=False), "utf-8")
OTHER_TURN.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in (TURN, RELAYED)), "utf-8")


def run(project: Path, **data) -> int:
    data.setdefault("hook_event_name", "PreToolUse")
    data.setdefault("cwd", str(project))
    data.setdefault("session_id", "other-" + uuid.uuid4().hex)
    data.setdefault("transcript_path", str(USER_TURN))  # the user started this turn unless a case says otherwise
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(project), "TEMP": str(HOOK_TEMP), "TMP": str(HOOK_TEMP),
           "TMPDIR": str(HOOK_TEMP), "CLAUDE_CONFIG_DIR": str(ROOT / "config")}
    return subprocess.run([sys.executable, str(GUARD)], input=json.dumps(data), text=True, encoding="utf-8",
                          capture_output=True, env=env).returncode


def sh(cmd: str, tool: str = "Bash") -> dict:
    return dict(tool_name=tool, tool_input={"command": cmd})


with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
    proj = Path(tmp)
    (proj / "doc/wiki/wiki").mkdir(parents=True)
    note = str(proj / "doc/wiki/wiki/index.md")
    core = "python3 /x/scripts/claude-obsidian.py"

    writes = [
        dict(tool_name="Write", tool_input={"file_path": note, "content": "x"}),
        dict(tool_name="Edit", tool_input={"file_path": "doc/wiki/wiki/index.md", "old_string": "a", "new_string": "b"}),
        dict(tool_name="NotebookEdit", tool_input={"notebook_path": str(proj / "doc/wiki/n.ipynb"), "new_source": "x"}),
        sh("rm doc/wiki/wiki/hot.md"),
        sh("echo x > doc/wiki/wiki/hot.md"),
        sh("echo x >> 'doc/wiki/wiki/log.md'"),
        sh("sed -i 's/a/b/' doc/wiki/wiki/index.md"),
        sh("find doc/wiki -name '*.md' -delete"),
        sh("python3 -c \"open('doc/wiki/wiki/a.md','w').write('x')\""),
        sh("Remove-Item .\\doc\\wiki\\wiki\\hot.md", "PowerShell"),
        sh("Set-Content -Path doc\\wiki\\wiki\\hot.md -Value x", "PowerShell"),
        sh(f"{core} workflow apply bundle.json --approved-plan-sha256 abc"),
        sh("wsl -e python3 /mnt/c/x/claude-obsidian.py init /mnt/c/p/doc/wiki --apply"),
        sh(f"{core} transaction recover"),
        sh("bash /x/scripts/setup-vault.sh"),
        dict(tool_name="Write", tool_input={"file_path": str(proj / "doc/planning/2026-12-18-spec.md"), "content": "x"}),
        dict(tool_name="Edit", tool_input={"file_path": "doc/planning/ledger.md", "old_string": "a", "new_string": "b"}),
        sh("rm doc/planning/old.md"),
        sh("Move-Item doc\\planning\\a.md doc\\planning\\b.md", "PowerShell"),
    ]
    reads = [
        dict(tool_name="Read", tool_input={"file_path": note}),
        dict(tool_name="Glob", tool_input={"pattern": "doc/wiki/**/*.md"}),
        dict(tool_name="Grep", tool_input={"pattern": "x", "path": "doc/wiki"}),
        dict(tool_name="Skill", tool_input={"skill": "obsidian-wiki:wiki-query"}),
        dict(tool_name="Agent", tool_input={"subagent_type": "obsidian-wiki:wiki-lint", "prompt": "p"}),
        sh("cat doc/wiki/wiki/hot.md"),
        sh("ls doc/wiki && grep -r foo doc/wiki"),
        sh("cat doc/wiki/wiki/hot.md > /tmp/out.txt 2>/dev/null"),
        sh("Get-Content .\\doc\\wiki\\wiki\\hot.md", "PowerShell"),
        sh(f"{core} lint --vault doc/wiki"),
        sh(f"{core} workflow inspect bundle.json"),
        dict(tool_name="Read", tool_input={"file_path": str(proj / "doc/planning/ledger.md")}),
        sh("cat doc/planning/2026-12-18-spec.md"),
    ]
    elsewhere = [
        dict(tool_name="Write", tool_input={"file_path": str(proj / "README.md"), "content": "see doc/wiki"}),
        sh("rm build/tmp.txt"),
        sh("git add src/app.py"),
        dict(tool_name="Write", tool_input={"file_path": str(proj / "doc/notes.md"), "content": "x"}),  # doc/ itself is open
    ]
    for case in writes:
        assert run(proj, **case) == 2, f"plain session write must be blocked: {case}"
        assert run(proj, agent_type="my-agent:dev", **case) == 2, f"other role write must be blocked: {case}"
        assert run(proj, agent_type=CREATOR, **case) == 0, f"creator must pass: {case}"
    for case in reads + elsewhere:
        assert run(proj, **case) == 0, f"read or non-wiki call must pass: {case}"
        assert run(proj, agent_type="my-agent:dev", **case) == 0, f"other role read must pass: {case}"
    print(f"ok  {len(writes)} wiki/planning writes blocked outside Creator, {len(reads)} reads and {len(elsewhere)} other calls pass")

    # Creator writes only to its own folders, Claude memory and temp
    memory = ROOT / "config/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(proj)) / "memory/note.md"
    elsewhere_memory = ROOT / "config/projects/C--other-project/memory/note.md"
    assert run(proj, agent_type=CREATOR, tool_name="Write",
               tool_input={"file_path": str(elsewhere_memory), "content": "x"}) == 2, "only this project's memory"
    creator_ok = [
        dict(tool_name="Write", tool_input={"file_path": str(memory), "content": "x"}),
        dict(tool_name="Write", tool_input={"file_path": str(HOOK_TEMP / "scratch.txt"), "content": "x"}),
        sh("echo x > /tmp/a.txt"),
        sh("mkdir -p doc/planning/research"),
        sh(f"cp doc/wiki/wiki/hot.md {HOOK_TEMP.as_posix()}/hot.md"),
        sh("cat doc/wiki/wiki/hot.md 2>/dev/null"),
        sh("git status && git log --oneline -3"),
        sh("echo x > $TEMP/a.txt"),
        sh("echo x > ${TEMP}/b.txt"),
        sh("cp -r /c/x/. doc/planning"),
    ]
    for case in creator_ok + reads:
        assert run(proj, agent_type=CREATOR, **case) == 0, f"creator must pass: {case}"
    outside_repo = [c for c in elsewhere if "git add" not in json.dumps(c)]  # git outside a repo changes nothing
    for case in outside_repo + [sh("Set-Content src\\app.py x", "PowerShell"), sh("echo x > src/app.py")]:
        assert run(proj, agent_type=CREATOR, **case) == 2, f"creator write outside its folders must be blocked: {case}"
    assert run(proj, agent_type=CREATOR, transcript_path=str(OTHER_TURN), **sh("cp -r /c/x/. doc/planning")) == 2, \
        "copying over doc/planning replaces permissions.md: only in the user's turn"
    print(f"ok  Creator: {len(creator_ok)} allowed writes pass, writes to code and other files blocked")

    # deleting, moving or copying over a folder that holds a protected one writes it
    wipes = [sh("rm -rf doc"), sh("mv doc doc_old"), sh("rm -rf doc/*"), sh("rm -rf *"),
             sh("Remove-Item -Recurse -Force doc", "PowerShell"), sh("cp -r /c/x/. doc")]
    for case in wipes:
        for agent in (None, "my-agent:dev", CREATOR):  # doc also holds doc/roles
            assert run(proj, agent_type=agent, **case) == 2, (agent, case)
    print(f"ok  {len(wipes)} ways to wipe a folder holding protected ones are blocked for everyone")

    # a subagent of the Creator session keeps the parent's session_id; one from another session does not pass
    creator_session = "creator-" + uuid.uuid4().hex
    assert run(proj, hook_event_name="SessionStart", session_id=creator_session, agent_type=CREATOR) == 0
    sub = dict(tool_name="Write", tool_input={"file_path": note, "content": "x"}, agent_type="general-purpose", agent_id="a1")
    assert run(proj, session_id=creator_session, **sub) == 0
    assert run(proj, **sub) == 2
    code = dict(sub, tool_input={"file_path": str(proj / "src/app.py"), "content": "x"})
    assert run(proj, session_id=creator_session, **code) == 2, "Creator's subagents follow Creator's limits"
    print("ok  Creator's subagents write wiki but not code, other sessions' subagents blocked from wiki")

    # a pointer that cannot be read keeps doc/wiki protected instead of switching the rule off
    for broken in ('{"vault": 5}', "[1, 2]", "{not json", '{"vault": ""}'):
        (proj / ".claude-obsidian.json").write_text(broken, "utf-8")
        assert run(proj, tool_name="Write", tool_input={"file_path": note, "content": "x"}) == 2, broken
    assert run(proj, tool_name="Write", tool_input={"file_path": str(proj / ".claude-obsidian.json"), "content": "{}"}) == 2
    assert run(proj, agent_type=CREATOR, tool_name="Write",
               tool_input={"file_path": str(proj / ".claude-obsidian.json"), "content": "{}"}) == 0
    print("ok  unreadable vault pointer keeps doc/wiki protected; only Creator changes the pointer")

    # a custom pointer moves the protected folder
    (proj / ".claude-obsidian.json").write_text('{"schema": "claude-obsidian.workspace.v1", "vault": "notes"}')
    assert run(proj, tool_name="Write", tool_input={"file_path": str(proj / "notes/a.md"), "content": "x"}) == 2
    assert run(proj, tool_name="Write", tool_input={"file_path": note, "content": "x"}) == 0
    print("ok  protected folder follows .claude-obsidian.json")

    # Git Bash and WSL spellings of an absolute path are recognised too (Windows drive paths only)
    posix = proj.resolve().as_posix()
    for spelled in (f"/{posix[0].lower()}{posix[2:]}", f"/mnt/{posix[0].lower()}{posix[2:]}") if os.name == "nt" else ():
        assert run(proj, **sh(f"rm {spelled}/doc/planning/x.md")) == 2, spelled
    print("ok  /c/... and /mnt/c/... paths recognised" if os.name == "nt" else "skip  /c/... paths: not Windows")

    # only the Creator session pushes
    pushes = [sh("git push"), sh("git push origin main"), sh("git -C repo push"), sh("cd x && git push -u origin b"),
              sh('bash -c "git push"'), sh("/usr/bin/git push"), sh("git.exe push", "PowerShell"),
              sh("git --no-pager push --force-with-lease")]
    not_pushes = [sh('git commit -m "fix push button"'), sh("git log --grep push"), sh("git status"),
                  sh("echo push"), sh("git fetch && git status")]
    for case in pushes:
        assert run(proj, **case) == 2, f"plain session push must be blocked: {case}"
        assert run(proj, agent_type="my-agent:dev", **case) == 2, f"other role push must be blocked: {case}"
        assert run(proj, agent_type="Explore", agent_id="a2", **case) == 2, f"other session's subagent: {case}"
    for case in not_pushes:
        assert run(proj, agent_type="my-agent:dev", **case) == 0, f"not a push: {case}"
    print(f"ok  {len(pushes)} push forms blocked outside Creator, {len(not_pushes)} look-alikes pass")

# the Creator pushes only commits the ledger lists as 보고됨/배포됨
repo, remote = ROOT / "repo", ROOT / "remote.git"


def git(*args, cwd=repo) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


repo.mkdir()
git("init", "-q", "--bare", str(remote), cwd=ROOT)
git("init", "-q")
git("commit", "-q", "--allow-empty", "-m", "base")
git("remote", "add", "origin", str(remote))
git("push", "-q", "origin", "HEAD:main")
git("commit", "-q", "--allow-empty", "-m", "b")
b = git("rev-parse", "HEAD")
git("commit", "-q", "--allow-empty", "-m", "c")
c = git("rev-parse", "HEAD")
ledger = repo / "doc/planning/ledger.md"
ledger.parent.mkdir(parents=True)


def creator_push(cmd: str, **extra) -> int:
    return run(repo, agent_type=CREATOR, **sh(cmd), **extra)


assert creator_push("git push origin HEAD:main") == 2, "no ledger: blocked"
ledger.write_text(f"| 날짜 | 작업 | 담당 | 명세 | 상태 | 커밋 | 비고 |\n| 12-18 | b | dev | x | 보고됨 | {b[:7]} | |\n", "utf-8")
assert creator_push("git push origin HEAD:main") == 2, "c is not in the ledger"
assert creator_push(f"git push origin {b[:9]}:main") == 0, "pushing only b is fine"
with ledger.open("a", encoding="utf-8") as f:
    f.write(f"| 12-18 | c | dev | x | 위임 | {c[:8]} | |\n")
assert creator_push("git push") == 2, "c is only 위임, not 보고됨"
ledger.write_text(ledger.read_text("utf-8").replace("| 위임 |", "| 보고됨 |"), "utf-8")
assert creator_push("git push origin HEAD:main") == 0
assert creator_push(f"git -C . push -u origin {git('branch', '--show-current')}") == 0
assert creator_push("git push origin HEAD:main", transcript_path=str(OTHER_TURN)) == 2, \
    "a turn another window started is no approval to push"
assert creator_push("git push origin HEAD:main", transcript_path=str(ROOT / "missing.jsonl")) == 2
assert creator_push("git push origin no-such-branch") == 2, "a source git cannot resolve is not waved through"
assert creator_push("git push origin :old-branch") == 0, "deleting a remote branch sends no commits"
sub_session = "creator-" + uuid.uuid4().hex
run(repo, hook_event_name="SessionStart", session_id=sub_session, agent_type=CREATOR)
ledger.write_text(ledger.read_text("utf-8").replace(c[:8], "0000000"), "utf-8")
assert run(repo, session_id=sub_session, agent_type="general-purpose", agent_id="a3", **sh("git push")) == 2
git("push", "-q", "origin", "HEAD:main")
git("commit", "-q", "--allow-empty", "-m", "d")
d = git("rev-parse", "HEAD")
with ledger.open("a", encoding="utf-8") as f:
    f.write(f"| 12-18 | d | dev | x | 미보고됨 | {d[:7]} | |\n| 12-18 | e | dev | x | 보고됨 | | {d[:7]} 참고 |\n")
assert creator_push("git push origin HEAD:main") == 2, "the 상태 cell must be exactly 보고됨/배포됨, the hash in 커밋"
assert creator_push("git push -d origin old-branch") == 0 and creator_push("git push --delete origin x") == 0
git("reset", "-q", "--hard", "HEAD~1")
(repo / "doc/planning/spec.md").write_text("x", "utf-8")
git("add", "doc/planning/spec.md")
git("commit", "-q", "-m", "명세")
assert creator_push("git push origin HEAD:main") == 0, "a commit of only the Creator's own folders needs no row"
(repo / "doc/planning/2026-12-19-로그인.md").write_text("x", "utf-8")
git("add", "doc/planning/2026-12-19-로그인.md")
git("commit", "-q", "-m", "한글 명세")
assert creator_push("git push origin HEAD:main") == 0, "a Korean file name is still the Creator's own folder"
# throwing away local changes in the repo reaches the Creator's folders; switching branches does not
for cmd in ("git reset --hard", "git clean -fd", "git checkout -- .", "git stash", "git restore ."):
    assert run(repo, **sh(cmd)) == 2, cmd
for cmd in ("git checkout main", "git pull", "git stash list", "git clean -n", "git restore --staged ."):
    assert run(repo, **sh(cmd)) == 0, cmd
(repo / "src").mkdir()
(repo / "src/a.py").write_text("x", "utf-8")
git("add", "src/a.py")
git("commit", "-q", "-m", "코드")
assert creator_push("git push origin HEAD:main") == 2, "code needs a reported row"
assert creator_push("git push origin :") == 2, "`:` pushes every matching branch, the unreported commit with it"
assert run(repo, agent_type=CREATOR, **sh("git add src/a.py")) == 2, "Creator stages no code"
git("reset", "-q", "--hard", "HEAD~1")
typed = ROOT / "typed.jsonl"  # the user's own message may quote the tag; only a meta entry is another window
typed.write_text(json.dumps({"type": "user", "message": {"content": "<cross-session-message 얘기 말고 push 해"}},
                            ensure_ascii=False), "utf-8")
assert creator_push("git push origin HEAD:main", transcript_path=str(typed)) == 0
for kind, code in (("human", 0), ("peer", 2)):  # another window stays one even without the meta mark
    typed.write_text(json.dumps({"type": "user", "origin": {"kind": kind}, "message": {"content": "push 해"}},
                                ensure_ascii=False), "utf-8")
    assert creator_push("git push origin HEAD:main", transcript_path=str(typed)) == code, kind
print("ok  Creator push checks the ledger: unreported or only-delegated commits blocked, reported ones pass, "
      "own-folder commits and branch deletes pass")

# first session in a git project starts the ledger with a baseline; commits from before it never block a push
old, old_remote = ROOT / "old", ROOT / "old.git"
old.mkdir()
git("init", "-q", "--bare", str(old_remote), cwd=ROOT)
git("init", "-q", cwd=old)
for message in ("o1", "o2"):
    git("commit", "-q", "--allow-empty", "-m", message, cwd=old)
git("remote", "add", "origin", str(old_remote), cwd=old)
base = git("rev-parse", "--short=9", "HEAD", cwd=old)
run(old, hook_event_name="SessionStart", agent_type=CREATOR)
led = old / "doc/planning/ledger.md"
assert f"기준 커밋: {base}" in led.read_text("utf-8")
assert run(old, agent_type=CREATOR, **sh("git push origin HEAD:main")) == 0, "pre-install commits are not checked"
git("commit", "-q", "--allow-empty", "-m", "n1", cwd=old)
n1 = git("rev-parse", "HEAD", cwd=old)
assert run(old, agent_type=CREATOR, **sh("git push origin HEAD:main")) == 2, "a post-install commit is checked"
with led.open("a", encoding="utf-8") as f:
    f.write(f"| 12-18 | n1 | dev | x | 보고됨 | {n1[:7]} | |\n")
assert run(old, agent_type=CREATOR, **sh("git push origin HEAD:main")) == 0
kept = led.read_text("utf-8")
run(old, hook_event_name="SessionStart")
assert led.read_text("utf-8") == kept, "an existing ledger is never rewritten"
led.write_text(kept.replace(base, "deadbeef0"), "utf-8")
assert run(old, agent_type=CREATOR, **sh("git push origin HEAD:main")) == 2, "unknown baseline is dropped, not trusted"
print("ok  ledger starts with a baseline: pre-install commits pass, later ones are checked, ledger never rewritten")

# a project without git: the ledger starts without a baseline and the rules work the same
plain = ROOT / "plain"
(plain / "doc/roles").mkdir(parents=True)
(plain / "doc/roles/dev.md").write_text("---\ndescription: d\nwrites: [src]\n---\n", "utf-8")
assert subprocess.run(["git", "-C", str(plain), "rev-parse"], capture_output=True).returncode != 0, "test needs no repo"
run(plain, hook_event_name="SessionStart", agent_type=CREATOR)
started = (plain / LEDGER_PATH).read_text("utf-8")
assert "| 상태 | 커밋 |" in started and "기준 커밋" not in started, started
write = lambda agent, rel: run(plain, agent_type=agent, tool_name="Write",
                               tool_input={"file_path": str(plain / rel), "content": "x"})
assert write("dev", "src/a.py") == 0 and write("dev", "README.md") == 2 and write("dev", "doc/planning/x.md") == 2
assert write(CREATOR, "doc/planning/spec.md") == 0 and write(None, "doc/planning/spec.md") == 2
assert run(plain, agent_type="dev", **sh("echo x > README.md")) == 2
assert run(plain, agent_type="dev", **sh("git status; cd src && echo x > a.py")) == 0
assert run(plain, **sh("rm -rf doc")) == 2, "doc holds the Creator's folders"
# never in the home folder
had = (Path.home() / LEDGER_PATH).exists()
run(Path.home(), hook_event_name="SessionStart", agent_type=CREATOR)
assert (Path.home() / LEDGER_PATH).exists() == had
print("ok  without git: the ledger starts without a baseline, writes and owned folders are held the same; "
      "no ledger in the home folder")
