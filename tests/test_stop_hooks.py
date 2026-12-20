"""Self-check for role-context.py, wiki-reminder.py and context-warn.py: python -I tests/test_stop_hooks.py"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "plugins/my-agent/scripts"
CREATOR = "my-agent:creator"


def run(script: str, env: dict | None = None, **data) -> subprocess.CompletedProcess:
    env = {**{k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"}, **(env or {})}  # not in herdr unless said
    return subprocess.run([sys.executable, str(SCRIPTS / script)], input=json.dumps(data), text=True,
                          encoding="utf-8", capture_output=True, env=env)


def user(text: str) -> dict:
    return {"type": "user", "message": {"content": text}}


def relayed(text: str) -> dict:
    """Another window's message as Claude Code records it: a meta user entry."""
    return {"type": "user", "isMeta": True, "message": {"content": "Another Claude session sent a message:\n"
            f'<cross-session-message from="uds:x" from-name="dev" from-mode="prompting">\n{text}\n</cross-session-message>'}}


def tool(name: str, **inp) -> dict:
    uid = "t" + str(abs(hash((name, json.dumps(inp, sort_keys=True)))))
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": uid, "name": name, "input": inp}]}}


def ok(call: dict, error: bool = False) -> tuple:
    """The call followed by its result."""
    uid = call["message"]["content"][0]["id"]
    return call, {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": uid,
                                                           "is_error": error, "content": "x"}]}}


def said(tokens: int) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": "."}],
                                             "usage": {"input_tokens": 10, "cache_read_input_tokens": tokens}}}


with tempfile.TemporaryDirectory() as tmp:
    def transcript(*entries) -> str:
        path = os.path.join(tmp, "t.jsonl")
        flat = [x for e in entries for x in (e if isinstance(e, tuple) else (e,))]
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(json.dumps(e, ensure_ascii=False) for e in flat))
        return path

    # role-context: the Creator gets roles/creator.md, others get nothing
    out = run("role-context.py", agent_type=CREATOR).stdout
    assert "역할: Creator" in json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert run("role-context.py", agent_type=None).stdout == ""
    assert run("role-context.py", agent_type="my-agent:nobody").stdout == ""
    print("ok  role-context injects the Creator role, nothing for other sessions")

    # role-context on the first prompt: a role session with no name gets its role's name, the address others use
    def named(**data) -> str:
        return run("role-context.py", hook_event_name="UserPromptSubmit", **data).stdout

    assert json.loads(named(agent_type=CREATOR))["hookSpecificOutput"]["sessionTitle"] == "creator"
    assert named(agent_type=CREATOR, session_title="creator") == "", "once"
    assert named(agent_type=CREATOR, session_title="기획 창") == "", "a name the user gave stays"
    assert named(agent_type=None) == "" and named(agent_type="my-agent:nobody") == "", "only role sessions"
    print("ok  role-context names an unnamed role session on its first prompt")

    # wiki-reminder: asks once when a step finished without a wiki record
    spec = tool("Write", file_path="C:/p/doc/planning/2026-12-18-x.md", content="x")
    report = relayed("완료 보고: 커밋 abc1234")
    cases = [
        ((user("기획해줘"), spec), 2),                                           # spec written, not delegated
        ((user("기획해줘"), spec, tool("SendMessage", to="dev", message="doc/planning/2026-12-18-x.md 구현")), 0),
        ((user("기획해줘"), spec, tool("SendMessage", to="dev", message="권한 요청 abc 승인")), 2),  # no spec sent
        ((report,), 2),                                                          # report arrived
        ((user("go"), report), 2),                                               # report arrived mid-turn
        ((report, ok(tool("Skill", skill="obsidian-wiki:save"))), 0),            # recorded
        ((report, ok(tool("Skill", skill="obsidian-wiki:save"), error=True)), 2),  # the save failed
        ((report, tool("Skill", skill="obsidian-wiki:save")), 2),                # no result yet
        ((report, ok(tool("Bash", command="wsl -e python3 core.py workflow apply b --approved-plan-sha256 h"))), 0),
        ((user("질문"), tool("Read", file_path="a.md")), 0),                     # nothing finished
        ((report, user("다음 질문")), 0),                                         # old turn's report does not count
        ((relayed("명세의 docs가 doc 맞나요?"),), 0),
        ((user("go"), tool("Skill", skill="obsidian-wiki:save"), relayed("완료 보고: 커밋 b")), 2),  # a new report
        ((user("장부 정리"), tool("Edit", file_path="C:/p/doc/planning/ledger.md", old_string="a", new_string="b")), 0),
        ((), 0),                                                                 # no turn at all
    ]
    for entries, code in cases:
        got = run("wiki-reminder.py", agent_type=CREATOR, transcript_path=transcript(*entries)).returncode
        assert got == code, (entries, got)
    path = transcript(report)
    assert run("wiki-reminder.py", agent_type=CREATOR, transcript_path=path, stop_hook_active=True).returncode == 0
    assert run("wiki-reminder.py", agent_type="my-agent:dev", transcript_path=path).returncode == 0
    assert run("wiki-reminder.py", agent_type=CREATOR, transcript_path=os.path.join(tmp, "missing")).returncode == 0
    print(f"ok  wiki-reminder: {len(cases)} turn shapes, asks once, Creator only, missing transcript is silent")

    # context-warn: a message only on the turn that crosses a threshold
    def warn(*entries) -> str:
        return run("context-warn.py", transcript_path=transcript(*entries)).stdout

    assert "125k" in json.loads(warn(user("a"), said(100_000), user("b"), said(125_000)))["systemMessage"]
    assert warn(user("a"), said(125_000), user("b"), said(130_000)) == ""      # crossed earlier already
    assert warn(user("a"), said(50_000), user("b"), said(60_000)) == ""
    assert "165k" in warn(user("a"), said(150_000), user("b"), said(165_000))
    crossing = transcript(user("a"), said(100_000), user("b"), said(125_000))
    assert run("context-warn.py", transcript_path=crossing, stop_hook_active=True).stdout == "", "said once per turn"
    assert warn(said(125_000)) == "", "no turn start: nothing to compare"
    # a role window's turns all start with another window's message
    assert "125k" in warn(relayed("a"), said(100_000), relayed("b"), said(125_000)), "role windows are warned too"
    assert warn(relayed("a"), said(125_000), relayed("b"), said(130_000)) == ""
    print("ok  context-warn fires once per threshold, once per turn")

    # context-warn in a role window inside herdr: a turn that sent its completion report with a big context
    # clears the window once it is over
    sent = ok(tool("SendMessage", to="creator", message="완료 보고: 커밋 abc1234, 확인한 것: 테스트"))
    big = (relayed("a"), said(100_000), relayed("명세 구현"), sent, said(125_000))

    sys.path.insert(0, str(SCRIPTS))
    import panes
    spec = importlib.util.spec_from_file_location("context_warn", SCRIPTS / "context-warn.py")
    hookmod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hookmod)
    typed, states = [], ["working", "done"]
    panes.hc = lambda *a: typed.append(a) or {"status": {"state": states.pop(0) if len(states) > 1 else states[0]}}
    assert hookmod.clear("t9", transcript(*big), 2, wait=0) and typed[-1] == ("send", "t9", "/clear")
    # a message that lands between the check and the clear is typed into the cleared window again
    late_path, states[:] = transcript(*big), ["done"]

    def racing(*a):
        if a == ("send", "t9", "/clear"):
            open(late_path, "a", encoding="utf-8").write("\n" + json.dumps(relayed("이어서 이것도\n해 주세요"), ensure_ascii=False))
        typed.append(a)
        return {"status": {"state": "done"}}

    panes.hc = racing
    assert hookmod.clear("t9", late_path, 2, wait=0)
    assert typed[-2] == ("send", "t9", "/clear") and typed[-1][:2] == ("send", "t9"), typed[-2:]
    assert "함께 지워진" in typed[-1][2] and "이어서 이것도 해 주세요" in typed[-1][2] and "\n" not in typed[-1][2]
    panes.hc = lambda *a: typed.append(a) or {"status": {"state": states.pop(0) if len(states) > 1 else states[0]}}
    states[:] = ["working", "done"]
    assert "HC_TERMINAL_ID" not in os.environ, "a send with a sender arrives as a message, not a command"
    typed.clear()
    assert not hookmod.clear("t9", transcript(*big, relayed("이어서 이것도")), 2, wait=0), "a new message keeps its context"
    states[:] = ["working"]
    assert not hookmod.clear("t9", transcript(*big), 2, wait=0), "the turn never ended"
    assert typed and all(a[0] == "get" for a in typed), typed
    print("ok  clear waits for the turn to end, and leaves a window alone that got a new message")

    proj = Path(tmp) / "proj"
    (proj / "doc/roles").mkdir(parents=True)
    (proj / "doc/roles/dev.md").write_text("---\ndescription: 개발\nwrites: [src]\n---\n# 역할: Dev\n", "utf-8")
    fake, log = Path(tmp) / "bin", Path(tmp) / "hc.log"
    fake.mkdir()
    (fake / "fakehc.py").write_text(  # a stand-in for herdr's hc: it records who called it with what
        "import json, os, sys\n"
        f"open({str(log)!r}, 'a', encoding='utf-8').write(json.dumps([os.environ.get('HC_TERMINAL_ID'), *sys.argv[1:]]) + '\\n')\n"
        "print(json.dumps({'status': {'state': 'done'}}))\n", "utf-8")
    if os.name == "nt":
        (fake / "hc.cmd").write_text(f'@"{sys.executable}" -I "{fake / "fakehc.py"}" %*\n', "utf-8")
    else:
        (fake / "hc").write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{fake / "fakehc.py"}" "$@"\n', "utf-8")
        (fake / "hc").chmod(0o755)
    herdr = {"PATH": str(fake) + os.pathsep + os.environ["PATH"], "HC_TERMINAL_ID": "t9", "CLAUDE_PROJECT_DIR": str(proj)}

    def stop(*entries, env=herdr, agent="dev", **data) -> str:
        return run("context-warn.py", env=env, agent_type=agent, cwd=str(proj), transcript_path=transcript(*entries),
                   **data).stdout

    def last(message: str, error: bool = False) -> tuple:
        return (relayed("a"), said(100_000), relayed("b"), ok(tool("SendMessage", to="creator", message=message), error),
                said(125_000))

    kept = [
        stop(*big, background_tasks=[{"id": "a1", "type": "subagent", "status": "running"}]),  # its result is still to come
        stop(*last("질문: 명세의 docs가 doc 맞나요?")),                              # waiting for an answer
        stop(*last("완료 보고: 커밋 abc1234", error=True)),                         # the report did not go out
        stop(*big, agent=CREATOR),                                                  # the user's conversation stays
        stop(*big, env={"CLAUDE_PROJECT_DIR": str(proj)}),                          # not in herdr
        stop(relayed("a"), said(50_000), relayed("b"), sent, said(60_000)),         # small context
    ]
    assert all("이 창을 /clear" not in out for out in kept), kept
    assert all("스스로 /clear" in out for out in kept[:3]), "a role window is told it will clear itself"
    assert "알려 드릴게요" in kept[3] and "새로 띄우세요" in kept[4] and kept[5] == "", kept
    assert "이 창을 /clear" in json.loads(stop(*big))["systemMessage"]
    again = (relayed("a"), said(125_000), relayed("b"), sent, said(130_000))  # crossed earlier, reports only now
    assert "이 창을 /clear" in json.loads(stop(*again))["systemMessage"]
    assert stop(*again, stop_hook_active=True) == "", "decided once per turn"

    # the Creator's window is never cleared for it: it is told when clearing loses nothing
    save = tool("Skill", skill="obsidian-wiki:save")

    def creator(*turn, **data) -> str:
        return run("context-warn.py", agent_type=CREATOR, **data,
                   transcript_path=transcript(user("a"), said(125_000), user("정리해 줘"), *turn, said(130_000))).stdout

    assert "지금 /clear 해도 됩니다" in json.loads(creator(ok(save)))["systemMessage"]
    assert creator(ok(save, error=True)) == "" and creator(tool("Read", file_path="a.md")) == "", "only after a record"
    assert creator(ok(save), background_tasks=[{"id": "a1", "type": "subagent", "status": "running"}]) == ""
    assert run("context-warn.py", transcript_path=transcript(user("a"), said(125_000), user("b"), ok(save),
                                                               said(130_000))).stdout == "", "a session with no role"
    assert "지금 /clear" not in run("context-warn.py", agent_type=CREATOR, transcript_path=transcript(
        user("a"), said(50_000), user("b"), ok(save), said(60_000))).stdout, "small context"

    def sends() -> list:
        lines = [json.loads(x) for x in log.read_text("utf-8").splitlines()] if log.exists() else []
        return [x for x in lines if x[1] == "send"]

    deadline = time.time() + 30
    while len(sends()) < 2 and time.time() < deadline:
        time.sleep(0.5)
    time.sleep(1)  # a clear nobody asked for would show up here
    assert sends() == [[None, "send", "t9", "/clear", "--json"]] * 2, sends()
    print("ok  context-warn clears a role window in herdr after its report: not with a subagent running, not the Creator; "
          "the Creator is told when clearing is safe")
